"""Sumber frame, buffer bukti, YOLO human detection, dan pemeriksaan kamera.

Tidak ada motion detection antar-frame. Perekaman otomatis dapat dimulai oleh
endpoint PIR atau callback YOLO yang terkonfirmasi; keduanya independen.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from .config import Config

log = logging.getLogger(__name__)
FONT = cv2.FONT_HERSHEY_SIMPLEX


class SimulatedSource:
    """Gambar buatan untuk uji tanpa perangkat keras."""

    def __init__(self, width: int, fps: int):
        self.w = width
        self.h = int(width * 9 / 16) // 2 * 2
        self.interval = 1 / fps
        self.t = 0

    def read(self):
        time.sleep(self.interval)
        self.t += 1
        img = np.full((self.h, self.w, 3), (52, 44, 38), np.uint8)
        cv2.rectangle(img, (0, int(self.h * 0.62)), (self.w, self.h), (70, 62, 54), -1)
        x = int((self.w - 80) * (0.5 + 0.5 * np.sin(self.t / 25)))
        cv2.rectangle(img, (x, int(self.h * 0.35)), (x + 60, int(self.h * 0.8)), (60, 160, 230), -1)
        cv2.circle(img, (x + 30, int(self.h * 0.28)), 22, (80, 180, 240), -1)
        return True, img

    def release(self):
        pass


class CameraHub:
    def __init__(self, cfg: Config, detector=None,
                 on_camera_tamper=None, on_camera_restored=None):
        self.cfg = cfg
        self.detector = detector
        self.on_camera_tamper = on_camera_tamper
        self.on_camera_restored = on_camera_restored
        self.on_person_confirmed = None
        self.online = False
        self._cond = threading.Condition()
        self._frames: deque[tuple[float, bytes]] = deque()
        self._latest: tuple[float, bytes] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._keep = cfg.pre_roll_seconds + cfg.clip_seconds + 4

        # YOLO state: independently detects people and may start a recording.
        self.person_detected = False
        self.person_confidence = 0.0
        self._yolo_frame_counter = 0
        self._last_yolo_boxes = []
        self._last_yolo_inference = 0.0
        self._person_hits = 0
        self._person_absent_since: float | None = None
        self._person_event_active = False
        self._last_yolo_capture_at = 0.0

        # Camera obstruction monitor: checks image quality, not motion.
        self.camera_obstructed = False
        self._tamper_suspect_since: float | None = None
        self._tamper_clear_since: float | None = None
        self._last_tamper_check = 0.0

    @property
    def yolo_enabled(self) -> bool:
        return bool(self.detector and self.detector.enabled)

    @property
    def yolo_ready(self) -> bool:
        return bool(self.detector and self.detector.ready)

    @property
    def yolo_error(self) -> str | None:
        return self.detector.error if self.detector else None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="camera-hub", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()

    def latest(self):
        with self._cond:
            return self._latest

    def wait_frame(self, after_ts: float, timeout: float = 5.0):
        with self._cond:
            self._cond.wait_for(
                lambda: self._stop.is_set() or (self._latest and self._latest[0] > after_ts),
                timeout,
            )
            if self._latest and self._latest[0] > after_ts:
                return self._latest
            return None

    def collect(self, start: float, end: float, timeout: float):
        """Ambil frame pada rentang waktu; tunggu sampai akhir atau timeout."""
        with self._cond:
            self._cond.wait_for(
                lambda: self._stop.is_set() or (self._latest and self._latest[0] >= end),
                timeout,
            )
            return [(ts, jpg) for ts, jpg in self._frames if start <= ts <= end]

    def _open(self):
        src = self.cfg.camera_source
        if src.lower() == "simulation":
            return SimulatedSource(self.cfg.frame_width, self.cfg.target_fps)
        target = int(src) if src.isdigit() else src
        if isinstance(target, int) and os.name == "nt":
            cap = cv2.VideoCapture(target, cv2.CAP_DSHOW)
        else:
            cap = cv2.VideoCapture(target, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _run(self) -> None:
        interval = 1 / self.cfg.target_fps
        while not self._stop.is_set():
            cap = self._open()
            if cap is None:
                self.online = False
                log.warning("Kamera '%s' belum tersambung, coba lagi 3 detik.", self.cfg.camera_source)
                self._stop.wait(3)
                continue
            log.info("Kamera tersambung (%s).", self.cfg.camera_source)
            last, fails = 0.0, 0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    fails += 1
                    self.online = False
                    if fails > 20:
                        log.warning("Stream kamera terputus; mencoba menyambung ulang.")
                        break
                    time.sleep(0.1)
                    continue
                fails = 0
                now = time.time()
                if now - last < interval * 0.8:
                    continue
                last = now
                try:
                    self._process(frame, now)
                except Exception:
                    log.exception("Gagal memproses frame kamera")
            cap.release()
            self.online = False

    def _process(self, frame, now: float) -> None:
        frame = self._fit(frame)
        tamper_transition = self._check_camera_obstruction(frame, now)

        # YOLO classification and auto-capture are independent of the PIR toggle.
        yolo_event_confidence = self._detect_person(frame, now)

        self._stamp(frame, now)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok:
            return

        item = (now, buf.tobytes())
        with self._cond:
            self._latest = item
            self._frames.append(item)
            while self._frames and now - self._frames[0][0] > self._keep:
                self._frames.popleft()
            self.online = True
            self._cond.notify_all()

        if tamper_transition == "obstructed" and self.on_camera_tamper:
            self.on_camera_tamper()
        elif tamper_transition == "restored" and self.on_camera_restored:
            self.on_camera_restored()

        # Run recording callback outside the camera read loop.
        if yolo_event_confidence is not None and self.on_person_confirmed:
            threading.Thread(
                target=self.on_person_confirmed,
                args=(yolo_event_confidence,),
                name="yolo-recorder-trigger",
                daemon=True,
            ).start()

    def _detect_person(self, frame, now: float) -> float | None:
        """Run YOLO; return confidence only on a new confirmed-human event."""
        if not self.yolo_ready:
            self.person_detected = False
            self.person_confidence = 0.0
            self._last_yolo_boxes = []
            self._person_hits = 0
            self._person_event_active = False
            self._person_absent_since = None
            return None

        self._yolo_frame_counter += 1
        new_event_confidence = None
        if self._yolo_frame_counter % self.cfg.yolo_frame_skip == 0:
            detections = self.detector.predict(frame)
            self._last_yolo_boxes = detections
            self._last_yolo_inference = now
            self.person_detected = bool(detections)

            if detections:
                # A sufficiently long absence rearms detection for a new visitor.
                if (
                    self._person_absent_since is not None
                    and now - self._person_absent_since >= self.cfg.yolo_rearm_seconds
                ):
                    self._person_event_active = False
                    self._person_hits = 0
                self._person_absent_since = None
                self._person_hits += 1
                self.person_confidence = max(item.confidence for item in detections)

                if (
                    self.cfg.yolo_auto_capture
                    and self._person_hits >= self.cfg.yolo_confirm_hits
                    and not self._person_event_active
                    and now - self._last_yolo_capture_at >= self.cfg.yolo_cooldown
                ):
                    self._person_event_active = True
                    self._last_yolo_capture_at = now
                    new_event_confidence = self.person_confidence
                    log.info("YOLO mengonfirmasi manusia (confidence=%.3f).", self.person_confidence)
            else:
                self.person_confidence = 0.0
                self._person_hits = 0
                if self._person_absent_since is None:
                    self._person_absent_since = now
                elif self._person_event_active and now - self._person_absent_since >= self.cfg.yolo_rearm_seconds:
                    self._person_event_active = False

        overlay_ttl = max(0.75, (self.cfg.yolo_frame_skip + 1) / self.cfg.target_fps * 2)
        if now - self._last_yolo_inference > overlay_ttl:
            self._last_yolo_boxes = []
            self.person_detected = False
            self.person_confidence = 0.0
        if self._last_yolo_boxes and self.detector:
            self.detector.draw(frame, self._last_yolo_boxes)
        return new_event_confidence

    def _check_camera_obstruction(self, frame, now: float) -> str | None:
        """Detect persistently dark/flat/blurred frames; this is not motion detection."""
        if not self.cfg.camera_tamper_enabled:
            return None
        if now - self._last_tamper_check < self.cfg.camera_tamper_check_seconds:
            return None
        self._last_tamper_check = now

        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        mean = float(np.mean(gray))
        std = float(np.std(gray))
        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())

        dark_and_uniform = mean <= self.cfg.tamper_dark_mean and std <= self.cfg.tamper_dark_std
        very_blurry_and_uniform = (
            mean <= self.cfg.tamper_blur_mean_max
            and std <= self.cfg.tamper_blur_std_max
            and lap_var <= self.cfg.tamper_laplacian_max
        )
        suspect = dark_and_uniform or very_blurry_and_uniform

        if suspect:
            self._tamper_clear_since = None
            if self._tamper_suspect_since is None:
                self._tamper_suspect_since = now
            elif (
                not self.camera_obstructed
                and now - self._tamper_suspect_since >= self.cfg.camera_tamper_confirm_seconds
            ):
                self.camera_obstructed = True
                log.warning(
                    "Kamera diduga tertutup/terhalang (mean=%.1f, std=%.1f, lap_var=%.1f).",
                    mean, std, lap_var,
                )
                return "obstructed"
        else:
            self._tamper_suspect_since = None
            if self.camera_obstructed:
                if self._tamper_clear_since is None:
                    self._tamper_clear_since = now
                elif now - self._tamper_clear_since >= self.cfg.camera_tamper_recovery_seconds:
                    self.camera_obstructed = False
                    self._tamper_clear_since = None
                    log.info("Kamera kembali menampilkan gambar normal.")
                    return "restored"
        return None

    def _fit(self, frame):
        h, w = frame.shape[:2]
        if w == self.cfg.frame_width:
            return frame
        new_h = max(2, int(h * self.cfg.frame_width / w) // 2 * 2)
        return cv2.resize(frame, (self.cfg.frame_width, new_h), interpolation=cv2.INTER_AREA)

    def _stamp(self, frame, now: float) -> None:
        text = f"{self.cfg.camera_name}  {datetime.fromtimestamp(now, self.cfg.tz):%Y-%m-%d %H:%M:%S}"
        (tw, th), _ = cv2.getTextSize(text, FONT, 0.5, 1)
        h = frame.shape[0]
        cv2.rectangle(frame, (0, h - th - 14), (tw + 16, h), (0, 0, 0), -1)
        cv2.putText(frame, text, (8, h - 8), FONT, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
