from flask import Blueprint, current_app, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash
import hmac

from ..security import csrf_token, safe_next

bp = Blueprint("auth", __name__)


def _svc():
    return current_app.extensions["monitor"]


@bp.route("/login", methods=["GET", "POST"])
def login():
    svc = _svc()
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if svc.throttle.blocked(ip):
            error = "Terlalu banyak percobaan gagal. Coba lagi dalam 5 menit."
        else:
            user_ok = hmac.compare_digest(
                request.form.get("username", "").encode(), svc.cfg.admin_username.encode()
            )
            pass_ok = check_password_hash(svc.admin_hash, request.form.get("password", ""))
            if user_ok and pass_ok:
                svc.throttle.reset(ip)
                session.clear()
                session["user"] = svc.cfg.admin_username
                session.permanent = True
                csrf_token()
                return redirect(safe_next(request.args.get("next")))
            svc.throttle.fail(ip)
            error = "Nama pengguna atau kata sandi salah."
    elif session.get("user"):
        return redirect(url_for("pages.dashboard"))
    return render_template("login.html", error=error), (401 if error else 200)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
