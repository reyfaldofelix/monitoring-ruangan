"""Koneksi ke Supabase (Database + Storage). Hanya dipakai di sisi server."""
from __future__ import annotations

import logging
import threading

from supabase import Client, create_client

from .config import Config

log = logging.getLogger(__name__)
_lock = threading.Lock()
_client: Client | None = None
_bucket_name = "evidence"


def init(cfg: Config) -> None:
    """Buat satu klien yang dipakai bersama oleh seluruh aplikasi."""
    global _client, _bucket_name
    with _lock:
        _client = create_client(cfg.supabase_url, cfg.supabase_key)
        _bucket_name = cfg.supabase_bucket


def client() -> Client:
    if _client is None:
        raise RuntimeError("Supabase belum diinisialisasi (panggil supa.init(cfg)).")
    return _client


def table(name: str):
    return client().table(name)


def bucket():
    return client().storage.from_(_bucket_name)


def check() -> None:
    """Uji koneksi saat server mulai, supaya salah setting langsung ketahuan."""
    try:
        table("events").select("id").limit(1).execute()
    except Exception as exc:
        raise RuntimeError(
            "Tabel 'events' tidak bisa dibaca dari Supabase. Pastikan SQL di langkah 2 "
            f"sudah dijalankan (termasuk perintah GRANT), serta URL dan secret key benar. Detail: {exc}"
        ) from exc
    storage = client().storage
    try:
        storage.get_bucket(_bucket_name)
    except Exception:
        # Bucket belum ada: buat otomatis (private) agar tidak perlu lewat dashboard.
        try:
            storage.create_bucket(_bucket_name, options={"public": False})
            log.info("Bucket '%s' dibuat otomatis (private).", _bucket_name)
        except Exception as exc:
            raise RuntimeError(
                f"Bucket '{_bucket_name}' tidak ada dan gagal dibuat otomatis. "
                f"Buat manual di Storage (jenis Files, Private). Detail: {exc}"
            ) from exc


# ---- pengaturan sederhana (tabel settings) -------------------------------
def get_setting(key: str, default: str | None = None) -> str | None:
    rows = table("settings").select("value").eq("key", key).limit(1).execute().data
    return rows[0]["value"] if rows else default


def set_setting(key: str, value: str) -> None:
    table("settings").upsert({"key": key, "value": value}).execute()