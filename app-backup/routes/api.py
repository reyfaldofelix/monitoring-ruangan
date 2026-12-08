"""API JSON, stream langsung, dan file bukti."""
from __future__ import annotations

import hmac
import threading
import time
from datetime import date, datetime

from flask import Blueprint, Response, current_app, jsonify, redirect, request

from .. import events, supa
from ..recorder import CameraOffline, RecorderBusy
from ..security import login_required

bp = Blueprint("api", __name__)

MAX_STREAMS = 6
_streams = 0
_streams_lock = threading.Lock()


def _svc():
    return current_app.extensions["monitor"]


def _bad(message: str, code: int = 400):
    return jsonify(error=message), code


# ---- status -----------------------------------------------------------
@bp.get("/api/status")
@login_required
def status():
    svc = _svc()
    today = datetime.now(svc.cfg.tz).date().isoformat()
    return jsonify(
        camera_online=svc.hub.online,
        motion_enabled=False,
        recording=svc.recorder.busy,
        today_count=events.count(day=today),
        last_event_id=events.last_id(),
        pir_enabled=bool(svc.pir_enabled),
        yolo_enabled=svc.hub.yolo_enabled,
        yolo_ready=svc.hub.yolo_ready,
        yolo_auto_capture=svc.cfg.yolo_auto_capture,
        yolo_error=svc.hub.yolo_error,
        yolo_person_detected=svc.hub.person_detected,
        yolo_confidence=round(svc.hub.person_confidence, 3),
        camera_obstructed=svc.hub.camera_obstructed,
        telegram_configured=svc.notifier.configured,
    )


# ---- pengaturan PIR untuk dashboard dan perangkat --------------------
@bp.post("/api/settings/pir")
@login_required
def set_pir():
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    svc = _svc()
    svc.pir_enabled = data["enabled"]
    supa.set_setting("pir_enabled", "1" if svc.pir_enabled else "0")
    log_msg = "AKTIF" if svc.pir_enabled else "NONAKTIF"
    current_app.logger.info("Sensor PIR diubah menjadi %s melalui dashboard.", log_msg)
    return jsonify(pir_enabled=svc.pir_enabled)


def _device_key_valid(svc) -> bool:
    key = svc.cfg.trigger_api_key
    sent = request.headers.get("X-API-Key", "")
    return bool(key and hmac.compare_digest(sent.encode(), key.encode()))


@bp.get("/api/device-settings")
def device_settings():
    """Endpoint polling ESP32-CAM; hanya mengirim status PIR setelah API key valid."""
    svc = _svc()
    if not _device_key_valid(svc):
        return _bad("API key tidak valid.", 401)
    return jsonify(pir_enabled=bool(svc.pir_enabled))


# ---- membuat bukti ----------------------------------------------------
def _start(source: str):
    try:
        event_id = _svc().recorder.start(source)
    except CameraOffline as exc:
        return _bad(str(exc), 503)
    except RecorderBusy as exc:
        return _bad(str(exc), 409)
    return jsonify(id=event_id), 202


@bp.post("/api/capture")
@login_required
def capture():
    return _start("manual")


@bp.post("/api/trigger")
def trigger():
    """Pemicu PIR: merekam segera jika toggle PIR dashboard sedang ON."""
    svc = _svc()
    if not _device_key_valid(svc):
        return _bad("API key tidak valid.", 401)

    if not svc.pir_enabled:
        return jsonify(accepted=False, reason="pir_disabled"), 202

    now_mono = time.monotonic()
    with svc.pir_lock:
        if now_mono - svc.last_pir_trigger < svc.cfg.pir_trigger_cooldown:
            return jsonify(accepted=True, suppressed=True, reason="pir_cooldown"), 202

        try:
            event_id = svc.recorder.start("pir")
            recording_started = True
        except CameraOffline as exc:
            return _bad(str(exc), 503)
        except RecorderBusy:
            # Satu klip aktif sudah merekam frame yang sama; jangan membuat writer paralel.
            event_id = None
            recording_started = False

        svc.last_pir_trigger = now_mono
        svc.notifier.notify_pir_activity(
            event_id=event_id,
            when=datetime.now(svc.cfg.tz),
            person_detected=svc.hub.person_detected,
            recording_started=recording_started,
        )

    return jsonify(
        accepted=True,
        id=event_id,
        recording_started=recording_started,
        person_detected=svc.hub.person_detected,
    ), 202


@bp.post("/api/settings/security")
@login_required
def set_security_legacy():
    """Kompatibilitas sementara untuk klien lama; mengubah toggle PIR saja."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    svc = _svc()
    svc.pir_enabled = data["enabled"]
    supa.set_setting("pir_enabled", "1" if svc.pir_enabled else "0")
    return jsonify(pir_enabled=svc.pir_enabled, security_enabled=svc.pir_enabled)


@bp.post("/api/settings/motion")
@login_required
def set_motion():
    return _bad(
        "Deteksi gerakan berbasis perubahan gambar kamera sudah dinonaktifkan. "
        "Gunakan HC-SR501 (PIR) sebagai pemicu aktivitas.",
        410,
    )


# ---- riwayat ----------------------------------------------------------
@bp.get("/api/events")
@login_required
def list_events():
    day = request.args.get("day") or None
    source = request.args.get("source") or None
    if day:
        try:
            date.fromisoformat(day)
        except ValueError:
            return _bad("Format tanggal harus YYYY-MM-DD.")
    if source and source not in events.SOURCES:
        return _bad("Sumber tidak dikenal.")
    try:
        limit = min(50, max(1, int(request.args.get("limit", 20))))
        before_id = int(request.args["before_id"]) if request.args.get("before_id") else None
    except ValueError:
        return _bad("limit dan before_id harus angka.")

    tz = _svc().cfg.tz
    rows = events.list_events(day, source, before_id, limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    return jsonify(
        events=[events.to_dict(r, tz) for r in rows],
        total=events.count(day, source),
        next_before_id=rows[-1]["id"] if more and rows else None,
    )


@bp.get("/api/events/<int:event_id>")
@login_required
def get_event(event_id: int):
    row = events.get(event_id)
    return jsonify(events.to_dict(row, _svc().cfg.tz)) if row else _bad("Bukti tidak ditemukan.", 404)


@bp.delete("/api/events/<int:event_id>")
@login_required
def delete_event(event_id: int):
    row = events.get(event_id)
    if not row:
        return _bad("Bukti tidak ditemukan.", 404)
    if row["status"] == "recording":
        return _bad("Bukti masih direkam.", 409)
    events.delete(row)
    return jsonify(deleted=event_id)


# ---- file & stream ----------------------------------------------------
@bp.get("/media/<path:relpath>")
@login_required
def media(relpath: str):
    """Cek login dulu, lalu arahkan ke tautan Supabase Storage yang berlaku 1 jam."""
    if any(part in ("", ".", "..") for part in relpath.split("/")):
        return _bad("Bukti tidak ditemukan.", 404)
    download = request.args.get("download") == "1"
    try:
        signed = supa.bucket().create_signed_url(relpath, 3600, {"download": True} if download else None)
        url = signed.get("signedURL")
    except Exception:
        url = None
    if not url:
        return _bad("Bukti tidak ditemukan.", 404)
    resp = redirect(url, code=302)
    resp.headers["Cache-Control"] = "private, max-age=600"
    return resp


@bp.get("/stream")
@login_required
def stream():
    global _streams
    hub = _svc().hub
    with _streams_lock:
        if _streams >= MAX_STREAMS:
            return _bad("Terlalu banyak tampilan langsung yang terbuka.", 503)
        _streams += 1

    def generate():
        global _streams
        last, idle = 0.0, 0
        try:
            while True:
                item = hub.wait_frame(last, timeout=5)
                if item is None:
                    idle += 1
                    if not hub.online or idle >= 3:
                        return
                    continue
                idle = 0
                last, jpg = item
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n"
                )
        finally:
            with _streams_lock:
                _streams -= 1

    return Response(
        generate(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
