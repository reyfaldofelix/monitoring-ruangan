"""Jalankan server:  python run.py"""
import socket
import sys

from waitress import serve

from app import create_app
from app.config import ConfigError, load_config


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # tidak mengirim data, hanya memilih antarmuka
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main() -> None:
    try:
        cfg = load_config()
    except ConfigError as exc:
        sys.exit(f"[Konfigurasi] {exc}")
    app = create_app(cfg)
    print("\nPemantau Ruangan berjalan.")
    print(f"  Laptop ini : http://localhost:{cfg.port}")
    print(f"  HP / laptop lain (satu Wi-Fi) : http://{lan_ip()}:{cfg.port}\n")
    serve(app, host=cfg.host, port=cfg.port, threads=12, ident="pemantau")


if __name__ == "__main__":
    main()
