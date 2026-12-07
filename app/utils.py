"""Pemformatan tanggal/waktu berbahasa Indonesia."""
from __future__ import annotations

from datetime import date

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]
SOURCE_LABELS = {
    "manual": "Diambil manual",
    "motion": "Gerakan terdeteksi (lama)",
    "pir": "Aktivitas gerakan (PIR)",
    "yolo": "Manusia terdeteksi (YOLO)",
}


def day_label(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{HARI[d.weekday()]}, {d.day} {BULAN[d.month - 1]} {d.year}"


def short_date(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.day} {BULAN[d.month - 1][:3]} {d.year}"
