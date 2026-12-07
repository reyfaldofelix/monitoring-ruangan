"""Tes cepat pemuatan best.pt dan inferensi pada satu gambar test dataset."""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "models" / "best.pt"
TEST_IMAGES = ROOT / "dataset" / "merged_dataset" / "test" / "images"
OUTPUT_DIR = ROOT / "data"


def main() -> int:
    parser = argparse.ArgumentParser(description="Tes model custom YOLO Pemantau Ruangan")
    parser.add_argument("--image", type=Path, help="Opsional: gunakan gambar lain")
    parser.add_argument("--conf", type=float, default=0.45, help="Confidence minimum")
    args = parser.parse_args()

    if not MODEL_PATH.is_file():
        raise SystemExit(f"Model tidak ditemukan: {MODEL_PATH}")

    image_path = args.image.resolve() if args.image else next(
        (p for p in sorted(TEST_IMAGES.iterdir()) if p.suffix.lower() in {".jpg", ".jpeg", ".png"}),
        None,
    )
    if image_path is None or not image_path.is_file():
        raise SystemExit(f"Gambar uji tidak ditemukan di: {TEST_IMAGES}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Model : {MODEL_PATH}")
    print(f"Gambar: {image_path}")

    model = YOLO(str(MODEL_PATH), task="detect")
    print(f"Kelas : {model.names}")
    results = model.predict(
        source=str(image_path),
        imgsz=640,
        conf=max(0.01, min(1.0, args.conf)),
        classes=[0],
        device="cpu",
        verbose=False,
    )

    result = results[0]
    count = 0 if result.boxes is None else len(result.boxes)
    output_path = OUTPUT_DIR / "yolo_test_preview.jpg"
    annotated = result.plot()
    if not cv2.imwrite(str(output_path), annotated):
        raise SystemExit(f"Gagal menyimpan hasil: {output_path}")

    print(f"Jumlah objek kelas 0: {count}")
    print(f"Hasil visual         : {output_path}")
    print("Tes pemuatan dan inferensi model selesai.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
