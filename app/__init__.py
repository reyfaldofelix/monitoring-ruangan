"""Pemantau Ruangan — Flask, ESP32-CAM, PIR, YOLO, Telegram, dan Supabase."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

from flask import Flask, abort, request
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash

from . import events, supa
from .camera import CameraHub
from .config import Config, load_config
from .notifications import TelegramNotifier
from .recorder import CameraOffline, Recorder, RecorderBusy
from .routes import api, auth, pages
from .security import LoginThrottle, apply_headers, build_csp, csrf_token, csrf_valid
from .yolo_detector import PersonDetector

log = logging.getLogger(__name__)


def create_app(cfg: Config | None = None) -> Flask:
    cfg = cfg or load_config()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cfg.cookie_secure,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=64 * 1024,
        CSP=build_csp(cfg.supabase_url),
    )
    if cfg.trust_proxy:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    supa.init(cfg)
    supa.check()
    events.fail_stale()

    notifier = TelegramNotifier(cfg)
    detector = PersonDetector(cfg)
    hub = CameraHub(
        cfg,
        detector=detector,
        on_camera_tamper=lambda: notifier.notify_camera_tamper(datetime.now(cfg.tz)),
        on_camera_restored=lambda: notifier.notify_camera_restored(datetime.now(cfg.tz)),
    )
    recorder = Recorder(cfg, hub)

    # Alarm buzzer dipicu langsung oleh konfirmasi YOLO, independen dari PIR.
    # Sequence bertambah sekali untuk setiap event manusia baru yang dikonfirmasi.
    alarm_lock = threading.Lock()
    alarm_state = {
        "sequence": 0,
        "duration_ms": 3000,
    }

    # PIR is independently armed from the dashboard. Use the old security setting
    # only as a one-time migration fallback for existing installations.
    saved_pir = supa.get_setting("pir_enabled")
    if saved_pir is None:
        legacy_security = supa.get_setting("security_enabled")
        pir_enabled = (legacy_security == "1") if legacy_security is not None else cfg.pir_default_enabled
    else:
        pir_enabled = saved_pir == "1"

    def on_person_confirmed(confidence: float) -> None:
        """YOLO mengonfirmasi event manusia; alarm tidak bergantung pada PIR."""
        if not cfg.yolo_auto_capture:
            return

        with alarm_lock:
            alarm_state["sequence"] += 1
            alarm_sequence = alarm_state["sequence"]

        log.info(
            "[BUZZER] YOLO mengonfirmasi manusia; perintah alarm #%s dikirim ke ESP32-CAM.",
            alarm_sequence,
        )

        event_id = None
        recording_started = False
        try:
            event_id = recorder.start("yolo")
            recording_started = True
            log.info("YOLO mengonfirmasi manusia (confidence=%.3f); bukti #%s dimulai.", confidence, event_id)
        except CameraOffline:
            log.warning("YOLO mendeteksi manusia, tetapi kamera tidak siap untuk merekam.")
        except RecorderBusy:
            # If a PIR/manual clip is already in progress, that clip already contains
            # the current camera frames. Avoid creating overlapping writer jobs.
            log.info("YOLO mengonfirmasi manusia saat Recorder sedang sibuk; kejadian tercakup dalam rekaman aktif.")
        notifier.notify_yolo_activity(
            event_id=event_id,
            when=datetime.now(cfg.tz),
            confidence=confidence,
            recording_started=recording_started,
        )

    hub.on_person_confirmed = on_person_confirmed

    app.extensions["monitor"] = SimpleNamespace(
        cfg=cfg,
        hub=hub,
        recorder=recorder,
        notifier=notifier,
        pir_enabled=pir_enabled,
        pir_lock=threading.Lock(),
        last_pir_trigger=0.0,
        alarm_lock=alarm_lock,
        alarm_state=alarm_state,
        pir_sync_lock=threading.Lock(),
        pir_setting_sync_at=0.0,
        relay_status_lock=threading.Lock(),
        relay_status_checked_at=0.0,
        relay_status_cache=None,
        throttle=LoginThrottle(),
        admin_hash=generate_password_hash(cfg.admin_password),
    )

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def protect_writes():
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.endpoint not in {"api.trigger", "api.relay_capture"}:
            if not csrf_valid():
                abort(403)

    app.after_request(apply_headers)

    @app.errorhandler(403)
    def forbidden(_e):
        return ({"error": "Permintaan ditolak (token keamanan tidak cocok)."}, 403)

    for bp in (auth.bp, pages.bp, api.bp):
        app.register_blueprint(bp)

    recorder.cleanup()
    if cfg.camera_relay_url:
        # Pada Railway, kamera dan YOLO tetap berjalan di laptop lokal.
        # Jangan jalankan CameraHub simulasi di server dashboard cloud.
        log.info("Mode relay kamera aktif; CameraHub lokal tidak dijalankan pada server dashboard.")
    else:
        hub.start()
    log.info("Status awal Sensor PIR: %s", "AKTIF" if pir_enabled else "NONAKTIF")
    return app
