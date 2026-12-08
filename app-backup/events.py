"""Akses tabel events (Supabase Postgres) dan bentuk data untuk API."""
from __future__ import annotations

from datetime import datetime, tzinfo

from . import supa
from .utils import SOURCE_LABELS, day_label, short_date

SOURCES = tuple(SOURCE_LABELS)
TABLE = "events"


def create(created: datetime, source: str) -> int:
    res = supa.table(TABLE).insert({
        "created_at": created.isoformat(timespec="seconds"),
        "day": created.date().isoformat(),
        "source": source,
    }).execute()
    return res.data[0]["id"]


def finish(event_id: int, image_path: str, video_path: str, duration: float) -> None:
    supa.table(TABLE).update({
        "status": "done",
        "image_path": image_path,
        "video_path": video_path,
        "duration": round(duration, 1),
    }).eq("id", event_id).execute()


def fail(event_id: int, note: str) -> None:
    supa.table(TABLE).update({"status": "failed", "note": note[:200]}).eq("id", event_id).execute()


def fail_stale() -> None:
    """Rekaman yang terputus karena server mati tidak boleh menggantung selamanya."""
    supa.table(TABLE).update(
        {"status": "failed", "note": "Server berhenti saat merekam"}
    ).eq("status", "recording").execute()


def get(event_id: int):
    rows = supa.table(TABLE).select("*").eq("id", event_id).limit(1).execute().data
    return rows[0] if rows else None


def _filtered(query, day=None, source=None, before_id=None):
    if day:
        query = query.eq("day", day)
    if source:
        query = query.eq("source", source)
    if before_id:
        query = query.lt("id", before_id)
    return query


def list_events(day=None, source=None, before_id=None, limit=20):
    query = _filtered(supa.table(TABLE).select("*"), day, source, before_id)
    return query.order("id", desc=True).limit(limit).execute().data


def count(day=None, source=None) -> int:
    query = _filtered(supa.table(TABLE).select("id", count="exact", head=True), day, source)
    return query.execute().count or 0


def last_id() -> int:
    rows = supa.table(TABLE).select("id").order("id", desc=True).limit(1).execute().data
    return rows[0]["id"] if rows else 0


def older_than(cutoff_day: str):
    return supa.table(TABLE).select("*").lt("day", cutoff_day).execute().data


def delete(row) -> None:
    """Hapus file bukti dari Storage, lalu barisnya dari database."""
    paths = [row[col] for col in ("image_path", "video_path") if row.get(col)]
    if paths:
        supa.bucket().remove(paths)
    supa.table(TABLE).delete().eq("id", row["id"]).execute()


def to_dict(row, tz: tzinfo) -> dict:
    # Postgres mengembalikan waktu dalam UTC; ubah ke zona waktu lokal (TIMEZONE di .env).
    created = datetime.fromisoformat(row["created_at"]).astimezone(tz)
    done = row["status"] == "done"

    def media(rel):
        return f"/media/{rel}" if (done and rel) else None

    return {
        "id": row["id"],
        "status": row["status"],
        "source": row["source"],
        "source_label": SOURCE_LABELS[row["source"]],
        "day": row["day"],
        "day_label": day_label(row["day"]),
        "time": created.strftime("%H:%M:%S"),
        "when": f"{short_date(row['day'])}, {created:%H:%M:%S}",
        "duration": row["duration"],
        "note": row["note"],
        "image_url": media(row["image_path"]),
        "video_url": media(row["video_path"]),
    }
