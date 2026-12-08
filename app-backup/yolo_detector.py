"""YOLO detector untuk satu kelas manusia dari model custom hasil training."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .config import Config

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersonBox:
    x1: int
    y1: int
    x2: int
    y2: int
    confidence: float


class PersonDetector:
    """Memuat best.pt sekali dan menjalankan inferensi pada frame BGR OpenCV."""

    def __init__(self, cfg: Config):
        self.enabled = cfg.yolo_enabled
        self.ready = False
        self.error: str | None = None
        self.model = None
        self.model_path = Path(cfg.yolo_model_path)
        self.class_id = cfg.yolo_class_id
        self.class_name = "Person"
        self.confidence = cfg.yolo_confidence
        self.iou = cfg.yolo_iou
        self.imgsz = cfg.yolo_imgsz
        self.device = cfg.yolo_device
        self._lock = threading.Lock()

        if not self.enabled:
            log.info("YOLO dinonaktifkan melalui YOLO_ENABLED=false.")
            return

        if not self.model_path.is_file():
            self.error = f"File model YOLO tidak ditemukan: {self.model_path}"
            log.error(self.error)
            return

        try:
            from ultralytics import YOLO

            self.model = YOLO(str(self.model_path), task="detect")
            names = self.model.names
            class_names = names if isinstance(names, dict) else dict(enumerate(names))
            if self.class_id not in class_names:
                raise ValueError(
                    f"YOLO_CLASS_ID={self.class_id} tidak tersedia. "
                    f"Kelas model: {class_names}"
                )

            # Model dataset memiliki nama class panjang; UI memakai label yang ringkas.
            self.class_name = str(class_names[self.class_id])
            self.ready = True
            log.info(
                "YOLO siap: model=%s, class_id=%s (%s), imgsz=%s, device=%s",
                self.model_path.name,
                self.class_id,
                self.class_name,
                self.imgsz,
                self.device,
            )
        except Exception as exc:
            self.model = None
            self.error = f"Gagal memuat model YOLO: {exc}"
            log.exception(self.error)

    def predict(self, frame: np.ndarray) -> list[PersonBox]:
        if not self.ready or self.model is None:
            return []

        try:
            device = None if self.device.lower() == "auto" else self.device
            with self._lock:
                results = self.model.predict(
                    source=frame,
                    imgsz=self.imgsz,
                    conf=self.confidence,
                    iou=self.iou,
                    classes=[self.class_id],
                    device=device,
                    max_det=20,
                    verbose=False,
                )

            if not results or results[0].boxes is None:
                return []

            boxes = results[0].boxes
            coords = boxes.xyxy.detach().cpu().numpy()
            scores = boxes.conf.detach().cpu().numpy()
            class_ids = boxes.cls.detach().cpu().numpy().astype(int)

            found: list[PersonBox] = []
            for xyxy, score, class_id in zip(coords, scores, class_ids):
                if int(class_id) != self.class_id:
                    continue
                x1, y1, x2, y2 = (int(round(float(v))) for v in xyxy)
                found.append(PersonBox(x1, y1, x2, y2, float(score)))
            return found
        except Exception as exc:
            self.ready = False
            self.error = f"Inferensi YOLO gagal: {exc}"
            log.exception(self.error)
            return []

    @staticmethod
    def draw(frame: np.ndarray, detections: list[PersonBox]) -> np.ndarray:
        """Gambar bounding box dan confidence pada salinan frame kamera."""
        height, width = frame.shape[:2]
        font = cv2.FONT_HERSHEY_SIMPLEX

        for det in detections:
            x1 = max(0, min(width - 1, det.x1))
            y1 = max(0, min(height - 1, det.y1))
            x2 = max(0, min(width - 1, det.x2))
            y2 = max(0, min(height - 1, det.y2))
            if x2 <= x1 or y2 <= y1:
                continue

            label = f"MANUSIA {det.confidence:.0%}"
            scale, thickness = 0.55, 2
            (tw, th), baseline = cv2.getTextSize(label, font, scale, thickness)
            label_top = max(0, y1 - th - baseline - 8)
            label_bottom = min(height - 1, label_top + th + baseline + 8)
            label_right = min(width - 1, x1 + tw + 10)

            cv2.rectangle(frame, (x1, y1), (x2, y2), (40, 220, 120), 2)
            cv2.rectangle(frame, (x1, label_top), (label_right, label_bottom), (25, 135, 75), -1)
            cv2.putText(
                frame,
                label,
                (x1 + 5, min(height - 2, label_top + th + 2)),
                font,
                scale,
                (255, 255, 255),
                thickness,
                cv2.LINE_AA,
            )
        return frame
