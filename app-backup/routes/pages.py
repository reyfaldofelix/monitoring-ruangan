from flask import Blueprint, current_app, render_template

from ..security import login_required

bp = Blueprint("pages", __name__)


def _ctx():
    cfg = current_app.extensions["monitor"].cfg
    return {"camera_name": cfg.camera_name, "clip_seconds": cfg.clip_seconds}


@bp.get("/")
@login_required
def dashboard():
    return render_template("dashboard.html", **_ctx())


@bp.get("/riwayat")
@login_required
def history():
    return render_template("history.html", **_ctx())
