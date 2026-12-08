"""Autentikasi sesi, CSRF, pembatasan percobaan login, dan header keamanan."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from functools import wraps
from urllib.parse import urlparse

from flask import current_app, jsonify, redirect, request, session, url_for

API_LIKE = ("/api/", "/media/", "/stream")


def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_valid() -> bool:
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    return bool(sent) and hmac.compare_digest(sent, session.get("csrf", ""))


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if request.path.startswith(API_LIKE):
                return jsonify(error="Sesi berakhir. Silakan masuk lagi."), 401
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


def safe_next(target: str | None) -> str:
    """Hanya izinkan pengalihan ke path lokal (cegah open redirect)."""
    if target and target.startswith("/") and not target.startswith("//") and not urlparse(target).netloc:
        return target
    return "/"


class LoginThrottle:
    """Batasi percobaan login gagal per alamat IP (in-memory)."""

    def __init__(self, limit: int = 5, window: int = 300):
        self.limit, self.window = limit, window
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, ip: str) -> list[float]:
        cutoff = time.time() - self.window
        self._fails[ip] = [t for t in self._fails.get(ip, []) if t > cutoff]
        return self._fails[ip]

    def blocked(self, ip: str) -> bool:
        with self._lock:
            return len(self._recent(ip)) >= self.limit

    def fail(self, ip: str) -> None:
        with self._lock:
            self._recent(ip).append(time.time())

    def reset(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


def build_csp(supabase_url: str) -> str:
    """Foto/video disajikan dari Supabase Storage, jadi alamatnya harus diizinkan."""
    u = urlparse(supabase_url)
    origin = f"{u.scheme}://{u.netloc}"
    return (
        f"default-src 'self'; img-src 'self' data: {origin}; media-src 'self' {origin}; "
        "style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'"
    )


def apply_headers(response):
    response.headers.setdefault("Content-Security-Policy", current_app.config["CSP"])
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if response.mimetype in ("text/html", "application/json"):
        response.headers["Cache-Control"] = "no-store"
    return response
