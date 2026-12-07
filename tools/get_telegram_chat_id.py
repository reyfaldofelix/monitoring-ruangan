"""Ambil chat_id Telegram setelah pengguna mengirim /start ke bot."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

if not TOKEN:
    raise SystemExit("TELEGRAM_BOT_TOKEN belum diisi di file .env.")

url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
request = urllib.request.Request(url, headers={"User-Agent": "PemantauRuangan/1.0"})
try:
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
    raise SystemExit(f"Gagal membaca update Telegram: {type(exc).__name__}") from exc

if not payload.get("ok"):
    raise SystemExit("Telegram Bot API menolak permintaan. Periksa token bot yang baru.")

chats = {}
for update in payload.get("result", []):
    message = update.get("message") or update.get("edited_message") or update.get("channel_post") or {}
    chat = message.get("chat") or {}
    if chat.get("id") is not None:
        chats[str(chat["id"])] = {
            "type": chat.get("type", ""),
            "title": chat.get("title") or chat.get("username") or chat.get("first_name") or "chat",
        }

if not chats:
    print("Belum ada chat yang ditemukan.")
    print("Buka Telegram, masuk ke bot milikmu, tekan Start atau kirim /start, lalu jalankan script ini lagi.")
    sys.exit(0)

print("Chat ditemukan. Pilih chat pribadi/grup yang ingin menerima notifikasi:")
for chat_id, details in chats.items():
    print(f"chat_id={chat_id} | type={details['type']} | name={details['title']}")
print("Salin chat_id pilihan ke TELEGRAM_CHAT_ID pada .env.")
