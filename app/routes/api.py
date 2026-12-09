"""API JSON, stream kamera lokal/relay, dan file bukti Supabase."""
from __future__ import annotations

import hmac
import json
import logging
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
log = logging.getLogger(__name__)


def _svc():
    return current_app.extensions["monitor"]


def _bad(message: str, code: int = 400):
    return jsonify(error=message), code


def _relay_token_valid(svc) -> bool:
    """Autentikasi koneksi server-ke-server dari Railway ke laptop."""
    expected = svc.cfg.camera_relay_token
    supplied = request.headers.get("X-Relay-Token", "")
    return bool(expected and hmac.compare_digest(supplied.encode(), expected.encode()))


def _sync_pir_setting(svc) -> None:
    """Sinkronkan toggle PIR dari Supabase dengan jeda agar polling alarm ringan."""
    now = time.monotonic()
    with svc.pir_sync_lock:
        if now - svc.pir_setting_sync_at < 5.0:
            return
        svc.pir_setting_sync_at = now

    try:
        saved = supa.get_setting("pir_enabled")
        if saved is not None:
            svc.pir_enabled = saved == "1"
    except Exception as exc:
        log.warning("Gagal menyinkronkan status PIR dari Supabase (%s).", type(exc).__name__)


def _remote_relay_status(svc) -> dict | None:
    """Railway memeriksa status kamera/YOLO di Flask laptop melalui tunnel."""
    if not svc.cfg.camera_relay_url:
        return None

    now = time.monotonic()
    with svc.relay_status_lock:
        if (
            svc.relay_status_cache is not None
            and now - svc.relay_status_checked_at < 2.0
        ):
            return svc.relay_status_cache

        result = None
        try:
            url = svc.cfg.camera_relay_url.rstrip("/") + "/api/relay/status"
            req = Request(url, headers={"X-Relay-Token": svc.cfg.camera_relay_token})
            with urlopen(req, timeout=4) as upstream:
                payload = upstream.read(16 * 1024)
            parsed = json.loads(payload.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Format status relay tidak valid.")
            result = parsed
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            log.warning("Status kamera dari laptop belum dapat diambil (%s).", type(exc).__name__)
            result = {"camera_online": False, "relay_error": "Laptop atau tunnel belum terjangkau."}

        svc.relay_status_cache = result
        svc.relay_status_checked_at = time.monotonic()
        return result


def _reserve_stream() -> bool:
    global _streams
    with _streams_lock:
        if _streams >= MAX_STREAMS:
            return False
        _streams += 1
        return True


def _release_stream() -> None:
    global _streams
    with _streams_lock:
        _streams = max(0, _streams - 1)


def _stream_from_hub(hub):
    if not hub.online:
        return _bad("Kamera lokal sedang offline.", 503)
    if not _reserve_stream():
        return _bad("Terlalu banyak tampilan langsung yang terbuka.", 503)

    def generate():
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
                    + str(len(jpg)).encode()
                    + b"\r\n\r\n"
                    + jpg
                    + b"\r\n"
                )
        finally:
            _release_stream()

    return Response(
        generate(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _proxy_remote_stream(svc):
    """Railway meneruskan MJPEG dari endpoint token-protected Flask laptop."""
    if not svc.cfg.camera_relay_token:
        return _bad("CAMERA_RELAY_TOKEN belum dikonfigurasi di Railway.", 503)
    if not _reserve_stream():
        return _bad("Terlalu banyak tampilan langsung yang terbuka.", 503)

    url = svc.cfg.camera_relay_url.rstrip("/") + "/api/relay/stream"
    req = Request(
        url,
        headers={
            "X-Relay-Token": svc.cfg.camera_relay_token,
            "Accept": "multipart/x-mixed-replace",
        },
    )
    try:
        upstream = urlopen(req, timeout=12)
    except HTTPError as exc:
        _release_stream()
        log.warning("Relay stream ditolak oleh laptop (HTTP %s).", exc.code)
        return _bad("Laptop menolak koneksi live camera. Periksa token relay.", 502)
    except (URLError, TimeoutError, OSError) as exc:
        _release_stream()
        log.warning("Tidak dapat membuka live stream dari laptop (%s).", type(exc).__name__)
        return _bad("Live camera tidak dapat dijangkau. Periksa Flask dan Cloudflare Tunnel.", 503)

    content_type = upstream.headers.get("Content-Type", "")
    if "multipart/x-mixed-replace" not in content_type.lower():
        upstream.close()
        _release_stream()
        return _bad("Respons dari laptop bukan stream MJPEG yang valid.", 502)

    def generate():
        try:
            while True:
                chunk = upstream.read1(16 * 1024)
                if not chunk:
                    return
                yield chunk
        except (OSError, TimeoutError):
            log.warning("Koneksi live stream ke laptop terputus.")
        finally:
            upstream.close()
            _release_stream()

    return Response(
        generate(),
        headers={
            "Content-Type": content_type,
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


def _proxy_remote_capture(svc):
    """Teruskan tombol Ambil Bukti dari dashboard Railway ke Flask laptop."""
    if not svc.cfg.camera_relay_token:
        return _bad("CAMERA_RELAY_TOKEN belum dikonfigurasi di Railway.", 503)

    url = svc.cfg.camera_relay_url.rstrip("/") + "/api/relay/capture"
    req = Request(
        url,
        data=b"",
        method="POST",
        headers={"X-Relay-Token": svc.cfg.camera_relay_token},
    )
    try:
        with urlopen(req, timeout=12) as upstream:
            payload = upstream.read(16 * 1024)
            return Response(
                payload,
                status=upstream.status,
                content_type=upstream.headers.get("Content-Type", "application/json"),
            )
    except HTTPError as exc:
        payload = exc.read(16 * 1024)
        return Response(
            payload or b'{"error":"Laptop menolak permintaan capture."}',
            status=exc.code,
            content_type=exc.headers.get("Content-Type", "application/json"),
        )
    except (URLError, TimeoutError, OSError) as exc:
        log.warning("Capture relay gagal (%s).", type(exc).__name__)
        return _bad("Laptop atau Cloudflare Tunnel belum terjangkau.", 503)


# ---- status -----------------------------------------------------------
@bp.get("/api/status")
@login_required
def status():
    svc = _svc()
    today = datetime.now(svc.cfg.tz).date().isoformat()
    remote = _remote_relay_status(svc)

    if svc.cfg.camera_relay_url:
        remote = remote or {}
        camera_online = bool(remote.get("camera_online", False))
        recording = bool(remote.get("recording", False))
        pir_enabled = bool(remote.get("pir_enabled", False))
        yolo_enabled = bool(remote.get("yolo_enabled", False))
        yolo_ready = bool(remote.get("yolo_ready", False))
        yolo_auto_capture = bool(remote.get("yolo_auto_capture", False))
        yolo_error = remote.get("yolo_error")
        yolo_person_detected = bool(remote.get("yolo_person_detected", False))
        yolo_confidence = float(remote.get("yolo_confidence", 0.0) or 0.0)
        camera_obstructed = bool(remote.get("camera_obstructed", False))
        telegram_configured = bool(remote.get("telegram_configured", False))
    else:
        camera_online = svc.hub.online
        recording = svc.recorder.busy
        pir_enabled = bool(svc.pir_enabled)
        yolo_enabled = svc.hub.yolo_enabled
        yolo_ready = svc.hub.yolo_ready
        yolo_auto_capture = svc.cfg.yolo_auto_capture
        yolo_error = svc.hub.yolo_error
        yolo_person_detected = svc.hub.person_detected
        yolo_confidence = svc.hub.person_confidence
        camera_obstructed = svc.hub.camera_obstructed
        telegram_configured = svc.notifier.configured

    return jsonify(
        camera_online=camera_online,
        motion_enabled=False,
        recording=recording,
        today_count=events.count(day=today),
        last_event_id=events.last_id(),
        pir_enabled=pir_enabled,
        yolo_enabled=yolo_enabled,
        yolo_ready=yolo_ready,
        yolo_auto_capture=yolo_auto_capture,
        yolo_error=yolo_error,
        yolo_person_detected=yolo_person_detected,
        yolo_confidence=round(yolo_confidence, 3),
        camera_obstructed=camera_obstructed,
        telegram_configured=telegram_configured,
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
    with svc.pir_sync_lock:
        svc.pir_setting_sync_at = time.monotonic()
    log_msg = "AKTIF" if svc.pir_enabled else "NONAKTIF"
    current_app.logger.info("Sensor PIR diubah menjadi %s melalui dashboard.", log_msg)
    return jsonify(pir_enabled=svc.pir_enabled)


def _device_key_valid(svc) -> bool:
    key = svc.cfg.trigger_api_key
    sent = request.headers.get("X-API-Key", "")
    return bool(key and hmac.compare_digest(sent.encode(), key.encode()))


def device_settings():
    """Endpoint polling ESP32-CAM; hanya mengirim status PIR setelah API key valid."""
    svc = _svc()
    if not _device_key_valid(svc):
        return _bad("API key tidak valid.", 401)
    _sync_pir_setting(svc)
    with svc.alarm_lock:
        alarm_seq = int(svc.alarm_state["sequence"])
        alarm_duration_ms = int(svc.alarm_state["duration_ms"])
    return jsonify(
        pir_enabled=bool(svc.pir_enabled),
        alarm_seq=alarm_seq,
        alarm_duration_ms=alarm_duration_ms,
    )


bp.add_url_rule("/api/device-settings", "device_settings", device_settings, methods=["GET"])


# ---- endpoint khusus relay (token wajib; tidak memakai sesi browser) ---
@bp.get("/api/relay/status")
def relay_status():
    svc = _svc()
    if not _relay_token_valid(svc):
        return _bad("Token relay tidak valid.", 401)
    _sync_pir_setting(svc)
    return jsonify(
        camera_online=svc.hub.online,
        recording=svc.recorder.busy,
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


@bp.get("/api/relay/stream")
def relay_stream():
    svc = _svc()
    if not _relay_token_valid(svc):
        return _bad("Token relay tidak valid.", 401)
    return _stream_from_hub(svc.hub)


@bp.post("/api/relay/capture")
def relay_capture():
    svc = _svc()
    if not _relay_token_valid(svc):
        return _bad("Token relay tidak valid.", 401)
    return _start("manual")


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
    svc = _svc()
    if svc.cfg.camera_relay_url:
        return _proxy_remote_capture(svc)
    return _start("manual")


@bp.post("/api/trigger")
def trigger():
    """Pemicu PIR: merekam segera jika toggle PIR dashboard sedang ON."""
    svc = _svc()
    if not _device_key_valid(svc):
        return _bad("API key tidak valid.", 401)

    _sync_pir_setting(svc)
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
    """Kompatibilitas sementara untuk klien lama; mengubah toggle PIR saja."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("enabled"), bool):
        return _bad("Field 'enabled' harus true atau false.")
    svc = _svc()
    svc.pir_enabled = data["enabled"]
    supa.set_setting("pir_enabled", "1" if svc.pir_enabled else "0")
    with svc.pir_sync_lock:
        svc.pir_setting_sync_at = time.monotonic()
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
    svc = _svc()
    if svc.cfg.camera_relay_url:
        return _proxy_remote_stream(svc)
    return _stream_from_hub(svc.hub)
