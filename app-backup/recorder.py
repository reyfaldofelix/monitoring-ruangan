"""Membuat bukti: 1 foto + video pendek, lalu mencatatnya ke database."""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import imageio_ffmpeg
import numpy as np

from . import events, supa
from .camera import CameraHub
from .config import Config

log = logging.getLogger(__name__)


class CameraOffline(Exception):
    pass


class RecorderBusy(Exception):
    pass


def encode_clip(jpegs: list[bytes], fps: float, path) -> None:
    """Gabungkan frame JPEG menjadi MP4 H.264 yang bisa diputar di HP maupun laptop."""
    first = cv2.imdecode(np.frombuffer(jpegs[0], np.uint8), cv2.IMREAD_COLOR)
    h, w = first.shape[:2]
    tmp = f"{path}.tmp.mp4"
    writer = imageio_ffmpeg.write_frames(
        tmp, (w, h), fps=fps, codec="libx264",
        pix_fmt_in="bgr24", pix_fmt_out="yuv420p", macro_block_size=2,
        output_params=["-preset", "veryfast", "-crf", "27", "-movflags", "+faststart"],
    )
    writer.send(None)
    try:
        for jpg in jpegs:
            frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            if frame.shape[:2] != (h, w):
                frame = cv2.resize(frame, (w, h))
            writer.send(frame.tobytes())
    finally:
        writer.close()
    os.replace(tmp, path)


class Recorder:
    def __init__(self, cfg: Config, hub: CameraHub):
        self.cfg = cfg
        self.hub = hub
        self._lock = threading.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def start(self, source: str) -> int:
        latest = self.hub.latest()
        if not self.hub.online or latest is None:
            raise CameraOffline("Kamera belum tersambung.")
        if not self._lock.acquire(blocking=False):
            raise RecorderBusy("Sedang merekam bukti lain.")
        try:
            t0 = time.time()
            created = datetime.fromtimestamp(t0, self.cfg.tz)
            event_id = events.create(created, source)
            threading.Thread(
                target=self._work, args=(event_id, t0, created, latest[1]),
                name=f"rekam-{event_id}", daemon=True,
            ).start()
            return event_id
        except Exception:
            self._lock.release()
            raise

    def _work(self, event_id: int, t0: float, created: datetime, snapshot: bytes) -> None:
        try:
            start = t0 - self.cfg.pre_roll_seconds
            end = start + self.cfg.clip_seconds
            frames = self.hub.collect(start, end, timeout=self.cfg.clip_seconds + 5)
            if len(frames) < 2:
                raise RuntimeError("Frame kamera tidak cukup untuk membuat video.")
            span = frames[-1][0] - frames[0][0]
            fps = min(30.0, max(2.0, (len(frames) - 1) / span)) if span > 0 else self.cfg.target_fps

            # Nama file di dalam bucket Supabase Storage: YYYY/MM/DD/bukti_..._idN.jpg|mp4
            rel_dir = created.strftime("%Y/%m/%d")
            stem = f"bukti_{created:%Y%m%d_%H%M%S}_id{event_id}"
            jpg_key, mp4_key = f"{rel_dir}/{stem}.jpg", f"{rel_dir}/{stem}.mp4"

            with tempfile.TemporaryDirectory() as tmp:
                mp4_tmp = Path(tmp) / f"{stem}.mp4"
                encode_clip([jpg for _, jpg in frames], fps, mp4_tmp)
                bucket = supa.bucket()
                bucket.upload(jpg_key, snapshot, {"content-type": "image/jpeg", "upsert": "true"})
                bucket.upload(mp4_key, mp4_tmp.read_bytes(), {"content-type": "video/mp4", "upsert": "true"})
            events.finish(event_id, jpg_key, mp4_key, span)
        except Exception as exc:
            log.exception("Gagal membuat bukti #%s", event_id)
            try:
                events.fail(event_id, str(exc))
            except Exception:
                log.exception("Gagal mencatat kegagalan bukti #%s", event_id)
        finally:
            self._lock.release()
            self.cleanup()

    def cleanup(self) -> None:
        """Hapus bukti yang lebih tua dari RETENTION_DAYS."""
        try:
            cutoff = (datetime.now(self.cfg.tz).date() - timedelta(days=self.cfg.retention_days)).isoformat()
            for row in events.older_than(cutoff):
                events.delete(row)
        except Exception:
            log.exception("Pembersihan bukti lama gagal")
