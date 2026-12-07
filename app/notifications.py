"""Pengiriman notifikasi Telegram secara asynchronous tanpa membocorkan bot token."""
from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.error
import urllib.request
from datetime import datetime

from .config import Config

log = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, cfg: Config):
        self.token = cfg.telegram_bot_token
        self.chat_id = cfg.telegram_chat_id
        self.dashboard_url = cfg.local_dashboard_url.rstrip("/") + "/"
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=100)
        self._worker: threading.Thread | None = None
        self.configured = bool(self.token and self.chat_id)

        if self.configured:
            self._worker = threading.Thread(
                target=self._run, name="telegram-notifier", daemon=True
            )
            self._worker.start()
            log.info("Notifikasi Telegram dikonfigurasi.")
        else:
            log.warning(
                "Telegram belum dikonfigurasi. Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di .env."
            )

    def notify_pir_activity(
        self,
        event_id: int | None,
        when: datetime,
        person_detected: bool,
        recording_started: bool = True,
    ) -> None:
        if recording_started:
            record_line = f"Bukti rekaman: #{event_id}" if event_id else "Bukti rekaman sedang diproses."
        else:
            record_line = "Aktivitas tambahan terdeteksi saat perekaman lain sedang berlangsung."
        yolo_line = (
            "YOLO: manusia terdeteksi pada frame kamera."
            if person_detected
            else "YOLO: belum mengonfirmasi manusia pada saat notifikasi; aktivitas PIR tetap dicatat."
        )
        self.enqueue(
            "🚨 AKTIVITAS GERAKAN TERDETEKSI\n"
            "Sumber: Sensor PIR (HC-SR501)\n"
            f"Waktu: {when:%d-%m-%Y %H:%M:%S}\n"
            f"{record_line}\n"
            f"{yolo_line}\n\n"
            "Buka website Pemantau Ruangan:\n"
            f"{self.dashboard_url}"
        )

    def notify_yolo_activity(
        self,
        event_id: int | None,
        when: datetime,
        confidence: float,
        recording_started: bool,
    ) -> None:
        if recording_started and event_id is not None:
            record_line = f"Bukti rekaman: #{event_id}"
        elif recording_started:
            record_line = "Bukti rekaman sedang diproses."
        else:
            record_line = "Recorder sedang merekam kejadian lain; frame manusia tercakup pada rekaman aktif."
        self.enqueue(
            "MANUSIA TERDETEKSI OLEH YOLO\n"
            f"Waktu: {when:%d-%m-%Y %H:%M:%S}\n"
            f"Confidence: {confidence:.1%}\n"
            f"{record_line}\n\n"
            "Buka website Pemantau Ruangan:\n"
            f"{self.dashboard_url}"
        )

    def notify_camera_tamper(self, when: datetime) -> None:
        self.enqueue(
            "⚠️ PERINGATAN KAMERA DIDUGA TERTUTUP / TERHALANG\n"
            f"Waktu: {when:%d-%m-%Y %H:%M:%S}\n"
            "Sistem mendeteksi gambar kamera sangat gelap atau tidak memiliki detail visual. "
            "Periksa posisi lensa dan kondisi pencahayaan.\n\n"
            "Buka website Pemantau Ruangan:\n"
            f"{self.dashboard_url}"
        )

    def notify_camera_restored(self, when: datetime) -> None:
        self.enqueue(
            "✅ GAMBAR KAMERA KEMBALI NORMAL\n"
            f"Waktu: {when:%d-%m-%Y %H:%M:%S}\n\n"
            "Buka website Pemantau Ruangan:\n"
            f"{self.dashboard_url}"
        )

    def enqueue(self, message: str) -> None:
        if not self.configured:
            log.info("Notifikasi tidak dikirim karena Telegram belum dikonfigurasi.")
            return
        try:
            self._queue.put_nowait(message)
        except queue.Full:
            log.error("Antrean notifikasi Telegram penuh; notifikasi terbaru dilewati.")

    def _run(self) -> None:
        while True:
            message = self._queue.get()
            if message is None:
                return
            payload = json.dumps({
                "chat_id": self.chat_id,
                "text": message,
                "disable_web_page_preview": False,
            }).encode("utf-8")
            endpoint = f"https://api.telegram.org/bot{self.token}/sendMessage"
            sent = False
            for attempt in range(2):
                request = urllib.request.Request(
                    endpoint,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(request, timeout=10) as response:
                        result = json.loads(response.read().decode("utf-8"))
                    if result.get("ok"):
                        log.info("Notifikasi Telegram berhasil dikirim.")
                        sent = True
                        break
                    log.error("Telegram API menolak notifikasi (ok=false).")
                    break
                except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                    if attempt == 1:
                        log.warning("Notifikasi Telegram gagal dikirim: %s", type(exc).__name__)
            if not sent:
                log.debug("Satu notifikasi Telegram tidak terkirim.")
            self._queue.task_done()
