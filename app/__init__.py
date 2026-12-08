"""Pemantau Ruangan — Flask, ESP32-CAM, PIR, YOLO, Telegram, dan Supabase."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

from flask import Flask, abort, request
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash

from . import events, supa
from .camera import CameraHub
from .config import Config, load_config
from .notifications import TelegramNotifier
from .recorder import Recorder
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

    # Pengaturan PIR baru dipisahkan dari klasifikasi YOLO.
    # Jika belum pernah disimpan, migrasikan nilai security_enabled versi lama.
    saved_pir = supa.get_setting("pir_enabled")
    if saved_pir is None:
        legacy_security = supa.get_setting("security_enabled")
        pir_enabled = legacy_security == "1" if legacy_security is not None else False
        supa.set_setting("pir_enabled", "1" if pir_enabled else "0")
    else:
        pir_enabled = saved_pir == "1"

    # Atribut ini dipertahankan agar endpoint/klien versi lama tetap kompatibel.
    hub.security_enabled = pir_enabled

    app.extensions["monitor"] = SimpleNamespace(
        cfg=cfg,
        hub=hub,
        recorder=recorder,
        notifier=notifier,
        pir_enabled=pir_enabled,
        pir_lock=threading.Lock(),
        last_pir_trigger=0.0,
        throttle=LoginThrottle(),
        admin_hash=generate_password_hash(cfg.admin_password),
    )

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def protect_writes():
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            # Jalur relay tidak memakai cookie browser; setiap endpoint relay
            # memverifikasi Authorization: Bearer <CAMERA_RELAY_TOKEN>.
            if request.path.startswith("/api/relay/"):
                return
            if request.endpoint != "api.trigger" and not csrf_valid():
                abort(403)

    app.after_request(apply_headers)

    @app.errorhandler(403)
    def forbidden(_e):
        return ({"error": "Permintaan ditolak (token keamanan tidak cocok)."}, 403)

    for bp in (auth.bp, pages.bp, api.bp):
        app.register_blueprint(bp)

    recorder.cleanup()
    hub.start()
    log.info("Status awal Sensor PIR: %s", "AKTIF" if pir_enabled else "NONAKTIF")
    return app
