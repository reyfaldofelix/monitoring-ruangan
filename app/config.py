"""Konfigurasi aplikasi. Semua nilai dibaca dari environment / file .env."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Konfigurasi tidak valid atau belum lengkap."""


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _num(name: str, default, cast=int):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return cast(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Nilai {name} harus berupa angka, bukan '{raw}'.") from exc


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "ya", "on"}


def _origin(url: str) -> str:
    """Ambil hanya https://xxxx.supabase.co, buang path tambahan seperti /rest/v1."""
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else url


@dataclass(frozen=True)
class Config:
    camera_source: str
    camera_name: str
    frame_width: int
    target_fps: int
    clip_seconds: int
    pre_roll_seconds: float
    motion_default: bool
    motion_threshold: float
    motion_cooldown: int
    retention_days: int
    timezone: str
    host: str
    port: int
    admin_username: str
    admin_password: str
    secret_key: str
    trigger_api_key: str
    camera_relay_url: str
    camera_relay_token: str
    supabase_url: str
    supabase_key: str
    supabase_bucket: str
    data_dir: Path
    cookie_secure: bool
    trust_proxy: bool
    yolo_enabled: bool
    yolo_auto_capture: bool
    yolo_model_path: Path
    yolo_confidence: float
    yolo_iou: float
    yolo_imgsz: int
    yolo_device: str
    yolo_class_id: int
    yolo_frame_skip: int
    yolo_confirm_hits: int
    yolo_cooldown: int
    yolo_rearm_seconds: float
    pir_default_enabled: bool
    pir_trigger_cooldown: float
    telegram_bot_token: str
    telegram_chat_id: str
    local_dashboard_url: str
    camera_tamper_enabled: bool
    camera_tamper_check_seconds: float
    camera_tamper_confirm_seconds: float
    camera_tamper_recovery_seconds: float
    tamper_dark_mean: float
    tamper_dark_std: float
    tamper_blur_mean_max: float
    tamper_blur_std_max: float
    tamper_laplacian_max: float

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _load_secret_key(data_dir: Path) -> str:
    key = _str("SECRET_KEY")
    if key:
        return key
    path = data_dir / "secret.key"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def load_config(**overrides) -> Config:
    load_dotenv(BASE_DIR / ".env")
    data_dir = Path(_str("DATA_DIR", str(BASE_DIR / "data"))).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    width = _num("FRAME_WIDTH", 640)
    model_raw = _str("YOLO_MODEL_PATH", "models/best.pt")
    model_path = Path(model_raw)
    if not model_path.is_absolute():
        model_path = BASE_DIR / model_path
    # Kompatibilitas dengan nama model pada paket integrasi sebelumnya.
    if not model_path.is_file() and model_path.name == "human_best.pt":
        bundled_best = BASE_DIR / "models" / "best.pt"
        if bundled_best.is_file():
            model_path = bundled_best

    cfg = Config(
        camera_source=_str("CAMERA_SOURCE", "simulation"),
        camera_name=_str("CAMERA_NAME", "Kamera Ruangan"),
        frame_width=max(320, width - width % 2),
        target_fps=max(2, min(25, _num("TARGET_FPS", 10))),
        clip_seconds=max(2, min(30, _num("CLIP_SECONDS", 5))),
        pre_roll_seconds=max(0.0, _num("PRE_ROLL_SECONDS", 1.0, float)),
        motion_default=_bool("MOTION_DEFAULT", False),
        motion_threshold=_num("MOTION_THRESHOLD", 0.03, float),
        motion_cooldown=_num("MOTION_COOLDOWN", 30),
        retention_days=max(1, _num("RETENTION_DAYS", 30)),
        timezone=_str("TIMEZONE", "Asia/Jakarta"),
        host=_str("HOST", "0.0.0.0"),
        port=_num("PORT", 8000),
        admin_username=_str("ADMIN_USERNAME", "admin"),
        admin_password=os.environ.get("ADMIN_PASSWORD", ""),
        secret_key=_load_secret_key(data_dir),
        trigger_api_key=_str("TRIGGER_API_KEY"),
        camera_relay_url=_str("CAMERA_RELAY_URL").rstrip("/"),
        camera_relay_token=_str("CAMERA_RELAY_TOKEN"),
        supabase_url=_origin(_str("SUPABASE_URL")),
        supabase_key=_str("SUPABASE_SECRET_KEY"),
        supabase_bucket=_str("SUPABASE_BUCKET", "evidence"),
        data_dir=data_dir,
        cookie_secure=_bool("COOKIE_SECURE", False),
        trust_proxy=_bool("TRUST_PROXY", False),
        yolo_enabled=_bool("YOLO_ENABLED", True),
        yolo_auto_capture=_bool("YOLO_AUTO_CAPTURE", True),
        yolo_model_path=model_path.resolve(),
        yolo_confidence=min(1.0, max(0.01, _num("YOLO_CONFIDENCE", 0.45, float))),
        yolo_iou=min(1.0, max(0.01, _num("YOLO_IOU", 0.50, float))),
        yolo_imgsz=max(320, _num("YOLO_IMGSZ", 640)),
        yolo_device=_str("YOLO_DEVICE", "cpu") or "cpu",
        yolo_class_id=max(0, _num("YOLO_CLASS_ID", 0)),
        yolo_frame_skip=max(1, _num("YOLO_FRAME_SKIP", 2)),
        yolo_confirm_hits=max(1, _num("YOLO_CONFIRM_HITS", 2)),
        yolo_cooldown=max(1, _num("YOLO_COOLDOWN", 30)),
        yolo_rearm_seconds=max(1.0, _num("YOLO_REARM_SECONDS", 5.0, float)),
        pir_default_enabled=_bool("PIR_DEFAULT_ENABLED", False),
        pir_trigger_cooldown=max(1.0, _num("PIR_TRIGGER_COOLDOWN", 8.0, float)),
        telegram_bot_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_str("TELEGRAM_CHAT_ID"),
        local_dashboard_url=_str("LOCAL_DASHBOARD_URL", f"http://127.0.0.1:{_num('PORT', 8000)}"),
        camera_tamper_enabled=_bool("CAMERA_TAMPER_ENABLED", True),
        camera_tamper_check_seconds=max(0.5, _num("CAMERA_TAMPER_CHECK_SECONDS", 1.0, float)),
        camera_tamper_confirm_seconds=max(2.0, _num("CAMERA_TAMPER_CONFIRM_SECONDS", 8.0, float)),
        camera_tamper_recovery_seconds=max(1.0, _num("CAMERA_TAMPER_RECOVERY_SECONDS", 3.0, float)),
        tamper_dark_mean=max(1.0, _num("TAMPER_DARK_MEAN", 20.0, float)),
        tamper_dark_std=max(1.0, _num("TAMPER_DARK_STD", 7.0, float)),
        tamper_blur_mean_max=max(1.0, _num("TAMPER_BLUR_MEAN_MAX", 55.0, float)),
        tamper_blur_std_max=max(1.0, _num("TAMPER_BLUR_STD_MAX", 8.0, float)),
        tamper_laplacian_max=max(0.1, _num("TAMPER_LAPLACIAN_MAX", 2.5, float)),
    )
    if overrides:
        cfg = replace(cfg, **overrides)

    if len(cfg.admin_password) < 8:
        raise ConfigError(
            "ADMIN_PASSWORD belum diisi atau kurang dari 8 karakter. "
            "Salin .env.example menjadi .env lalu isi ADMIN_PASSWORD."
        )
    if cfg.trigger_api_key and len(cfg.trigger_api_key) < 16:
        raise ConfigError("TRIGGER_API_KEY minimal 16 karakter.")
    if cfg.camera_relay_token and len(cfg.camera_relay_token) < 32:
        raise ConfigError("CAMERA_RELAY_TOKEN minimal 32 karakter.")
    if cfg.camera_relay_url:
        relay = urlparse(cfg.camera_relay_url)
        if relay.scheme not in {"https", "http"} or not relay.netloc:
            raise ConfigError("CAMERA_RELAY_URL harus berupa alamat http:// atau https:// yang valid.")
        if len(cfg.camera_relay_token) < 32:
            raise ConfigError("CAMERA_RELAY_URL memerlukan CAMERA_RELAY_TOKEN minimal 32 karakter.")
    if not cfg.supabase_url.startswith("https://") or not cfg.supabase_key:
        raise ConfigError(
            "SUPABASE_URL (diawali https://) dan SUPABASE_SECRET_KEY belum diisi di .env."
        )
    return cfg