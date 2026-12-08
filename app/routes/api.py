"""API JSON, stream kamera lokal/relay, dan file bukti."""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
from datetime import date, datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Blueprint, Response, current_app, jsonify, redirect, request

from .. import events, supa
from ..recorder import CameraOffline, RecorderBusy
from ..security import login_required

bp = Blueprint("api", __name__)

MAX_STREAMS = 6
_streams = 0
_streams_lock = threading.Lock()
_relay_status_lock = threading.Lock()
_relay_status_checked_at = 0.0
_relay_status_cache: dict | None = None
log = logging.getLogger(__name__)


def _svc():
    return current_app.extensions["monitor"]


def _bad(message: str, code: int = 400):
    return jsonify(error=message), code


def _relay_token_valid() -> bool:
    """Validasi token server-ke-server; token tidak pernah dimasukkan ke URL/browser."""
    expected = os.environ.get("CAMERA_RELAY_TOKEN", "").strip()
    authorization = request.headers.get("Authorization", "")
    prefix = "Bearer "
    supplied = authorization[len(prefix):].strip() if authorization.startswith(prefix) else ""
    return bool(expected and supplied) and hmac.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8")
    )


def _hub_stream_response(hub) -> Response:
    """Buat respons MJPEG dari frame CameraHub dengan batas jumlah penonton."""
    global _streams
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
                    + str(len(jpg)).encode("ascii")
                    + b"\r\n\r\n"
                    + jpg
                    + b"\r\n"
                )
        finally:
            with _streams_lock:
                _streams = max(0, _streams - 1)

    return Response(
        generate(),
        content_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _call_remote_relay(
    path: str,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float = 5.0,
):
    """Railway memanggil Flask lokal melalui Quick Tunnel dengan token rahasia."""
    relay_url = os.environ.get("CAMERA_RELAY_URL", "").strip().rstrip("/")
    token = os.environ.get("CAMERA_RELAY_TOKEN", "").strip()
    if not relay_url or not token:
        return {"error": "CAMERA_RELAY_URL atau CAMERA_RELAY_TOKEN belum diatur."}, 503

    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Cache-Control": "no-cache",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(f"{relay_url}{path}", data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as upstream:
            raw = upstream.read(8192)
            result = json.loads(raw.decode("utf-8")) if raw else {}
            return result, upstream.status
    except HTTPError as exc:
        try:
            raw = exc.read(8192)
            result = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, OSError):
            result = {"error": "Permintaan relay ditolak."}
        return result, exc.code
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        log.warning("Relay kamera lokal tidak dapat diakses (%s): %s", path, type(exc).__name__)
        return {"error": "Laptop, Flask lokal, atau tunnel kamera tidak terhubung."}, 503


def _local_status(svc) -> dict:
    return {
        "online": bool(svc.hub.online),
        "recording": bool(svc.recorder.busy),
        "pir_enabled": bool(svc.pir_enabled),
        "yolo_enabled": bool(svc.hub.yolo_enabled),
        "yolo_ready": bool(svc.hub.yolo_ready),
        "yolo_error": svc.hub.yolo_error,
        "yolo_person_detected": bool(svc.hub.person_detected),
        "yolo_confidence": round(float(svc.hub.person_confidence), 3),
        "camera_obstructed": bool(svc.hub.camera_obstructed),
        "telegram_configured": bool(svc.notifier.configured),
    }


def _remote_relay_status(svc) -> dict:
    """Ambil status kamera dan PIR dari laptop, bukan kamera simulasi Railway."""
    global _relay_status_checked_at, _relay_status_cache
    relay_url = os.environ.get("CAMERA_RELAY_URL", "").strip()
    relay_token = os.environ.get("CAMERA_RELAY_TOKEN", "").strip()
    if not relay_url:
        return _local_status(svc)
    if not relay_token:
        return {"online": False, "recording": False, "pir_enabled": False}

    now = time.monotonic()
    with _relay_status_lock:
        if _relay_status_cache is not None and now - _relay_status_checked_at < 4.0:
            return dict(_relay_status_cache)

    payload, code = _call_remote_relay("/api/relay/status", timeout=4.0)
    state = payload if code == 200 and isinstance(payload, dict) else {
        "online": False,
        "recording": False,
        "pir_enabled": False,
    }

    with _relay_status_lock:
        _relay_status_checked_at = time.monotonic()
        _relay_status_cache = dict(state)
    return state


# ---- status -----------------------------------------------------------
@bp.get("/api/status")
@login_required
def status():
    svc = _svc()
    today = datetime.now(svc.cfg.tz).date().isoformat()
    relay = _remote_relay_status(svc)
    pir_enabled = bool(relay.get("pir_enabled", svc.pir_enabled))
    return jsonify(
        camera_online=bool(relay.get("online")),
        recording=bool(relay.get("recording")),
        today_count=events.count(day=today),
        last_event_id=events.last_id(),
        pir_enabled=pir_enabled,
        # Alias untuk browser/project versi sebelumnya.
        security_enabled=pir_enabled,
        security_mode=pir_enabled,
        motion_enabled=False,
        yolo_enabled=bool(relay.get("yolo_enabled", False)),
        yolo_ready=bool(relay.get("yolo_ready", False)),
        yolo_error=relay.get("yolo_error"),
        yolo_person_detected=bool(relay.get("yolo_person_detected", False)),
        yolo_confidence=float(relay.get("yolo_confidence", 0.0)),
        camera_obstructed=bool(relay.get("camera_obstructed", False)),
        telegram_configured=bool(relay.get("telegram_configured", False)),
    )


# ---- pengaturan PIR ---------------------------------------------------
def _set_local_pir(enabled: bool) -> None:
    svc = _svc()
    svc.pir_enabled = enabled
    svc.hub.security_enabled = enabled  # alias kompatibilitas; YOLO tidak bergantung pada ini.
    supa.set_setting("pir_enabled", "1" if enabled else "0")
    supa.set_setting("security_enabled", "1" if enabled else "0")


@bp.post("/api/settings/pir")
@login_required
def set_pir():
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    if os.environ.get("CAMERA_RELAY_URL", "").strip():
        payload, code = _call_remote_relay(
            "/api/relay/settings/pir", method="POST", payload=data
        )
        return jsonify(payload), code

    _set_local_pir(data["enabled"])
    current_app.logger.info(
        "Sensor PIR diubah menjadi %s melalui dashboard.",
        "AKTIF" if data["enabled"] else "NONAKTIF",
    )
    return jsonify(pir_enabled=data["enabled"])


def _device_key_valid(svc) -> bool:
    key = svc.cfg.trigger_api_key
    sent = request.headers.get("X-API-Key", "")
    return bool(key and hmac.compare_digest(sent.encode("utf-8"), key.encode("utf-8")))


@bp.get("/api/device-settings")
def device_settings():
    """Endpoint polling ESP32-CAM; hanya mengirim status PIR dengan API key valid."""
    svc = _svc()
    if not _device_key_valid(svc):
        return _bad("API key tidak valid.", 401)
    return jsonify(pir_enabled=bool(svc.pir_enabled))


# ---- pembuatan bukti --------------------------------------------------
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
    if os.environ.get("CAMERA_RELAY_URL", "").strip():
        payload, code = _call_remote_relay("/api/relay/capture", method="POST", payload={})
        return jsonify(payload), code
    if os.environ.get("CAMERA_SOURCE", "").strip().lower() == "simulation":
        return _bad("Kamera nyata belum terhubung ke server lokal.", 503)
    return _start("manual")


@bp.post("/api/trigger")
def trigger():
    """Pemicu PIR dari ESP32-CAM. Rekam hanya ketika toggle PIR aktif."""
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
    """Alias kompatibilitas: mode lama sekarang mengubah status toggle PIR."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    if os.environ.get("CAMERA_RELAY_URL", "").strip():
        payload, code = _call_remote_relay(
            "/api/relay/settings/pir", method="POST", payload=data
        )
        return jsonify(payload), code
    _set_local_pir(data["enabled"])
    return jsonify(security_enabled=data["enabled"], pir_enabled=data["enabled"])


@bp.post("/api/settings/motion")
@login_required
def set_motion():
    return _bad(
        "Deteksi gerakan berbasis perubahan gambar kamera dinonaktifkan. "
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
        events=[events.to_dict(row, tz) for row in rows],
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


# ---- akses media dan stream ------------------------------------------
@bp.get("/media/<path:relpath>")
@login_required
def media(relpath: str):
    """Login dulu, lalu arahkan ke URL Supabase Storage yang berlaku satu jam."""
    if any(part in ("", ".", "..") for part in relpath.split("/")):
        return _bad("Bukti tidak ditemukan.", 404)
    download = request.args.get("download") == "1"
    try:
        signed = supa.bucket().create_signed_url(
            relpath, 3600, {"download": True} if download else None
        )
        url = signed.get("signedURL") or signed.get("signedUrl")
    except Exception:
        url = None
    if not url:
        return _bad("Bukti tidak ditemukan.", 404)
    response = redirect(url, code=302)
    response.headers["Cache-Control"] = "private, max-age=600"
    return response


@bp.get("/stream")
@login_required
def stream():
    """Alias stream lokal untuk halaman/klien versi sebelumnya."""
    return _hub_stream_response(_svc().hub)


# ---- endpoint internal relay (Bearer token) --------------------------
@bp.get("/api/relay/status")
def relay_status():
    if not _relay_token_valid():
        return _bad("Token relay tidak valid.", 401)
    return jsonify(_local_status(_svc()))


@bp.post("/api/relay/settings/pir")
def relay_set_pir():
    if not _relay_token_valid():
        return _bad("Token relay tidak valid.", 401)
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    _set_local_pir(data["enabled"])
    return jsonify(pir_enabled=data["enabled"])


@bp.post("/api/relay/capture")
def relay_capture():
    if not _relay_token_valid():
        return _bad("Token relay tidak valid.", 401)
    return _start("manual")


@bp.get("/api/relay/stream")
def relay_stream():
    if not _relay_token_valid():
        return _bad("Token relay tidak valid.", 401)
    if not _svc().hub.online:
        return _bad("Kamera lokal belum tersambung.", 503)
    return _hub_stream_response(_svc().hub)


@bp.get("/api/camera/live")
@login_required
def camera_live():
    """Browser membaca stream dari Railway; Railway meneruskannya lewat tunnel."""
    relay_url = os.environ.get("CAMERA_RELAY_URL", "").strip().rstrip("/")
    token = os.environ.get("CAMERA_RELAY_TOKEN", "").strip()

    # Di laptop: stream langsung dari CameraHub lokal.
    if not relay_url:
        return _hub_stream_response(_svc().hub)
    if not token:
        return _bad("CAMERA_RELAY_TOKEN belum diatur pada Railway.", 503)

    upstream_request = Request(
        f"{relay_url}/api/relay/stream",
        headers={"Authorization": f"Bearer {token}", "Cache-Control": "no-cache"},
    )
    try:
        upstream = urlopen(upstream_request, timeout=15)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        current_app.logger.warning(
            "Stream kamera lokal tidak dapat dijangkau melalui tunnel: %s", type(exc).__name__
        )
        return _bad("Kamera lokal tidak dapat dijangkau. Pastikan Flask dan tunnel aktif.", 503)

    content_type = upstream.headers.get(
        "Content-Type", "multipart/x-mixed-replace; boundary=frame"
    )
    app_logger = current_app.logger

    def relay_frames():
        try:
            while True:
                chunk = upstream.read1(8192)
                if not chunk:
                    break
                yield chunk
        except (OSError, ValueError) as exc:
            app_logger.info("Koneksi stream relay terputus: %s", type(exc).__name__)
        finally:
            upstream.close()

    return Response(
        relay_frames(),
        content_type=content_type,
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
