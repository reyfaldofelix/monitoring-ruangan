
from pathlib import Path
import cv2
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[1]

MODEL_PATH = ROOT / "models" / "best.pt"
IMAGE_PATH = ROOT / "data" / "yolo_camera_test.jpg"
OUTPUT_PATH = ROOT / "data" / "yolo_camera_debug.jpg"

if not MODEL_PATH.exists():
    raise FileNotFoundError(f"Model tidak ditemukan: {MODEL_PATH}")

if not IMAGE_PATH.exists():
    raise FileNotFoundError(f"Gambar tidak ditemukan: {IMAGE_PATH}")

image = cv2.imread(str(IMAGE_PATH))

if image is None:
    raise RuntimeError("Gambar kamera gagal dibaca.")

print("=" * 45)
print("YOLO CAMERA DIAGNOSTIC")
print("=" * 45)

print("Ukuran gambar:", image.shape)
print("Memuat model YOLO...")

model = YOLO(str(MODEL_PATH))

print("Nama kelas:", model.names)
print()

best_result = None

for confidence in [0.05, 0.10, 0.20, 0.30, 0.45]:

    results = model.predict(
        source=image,
        imgsz=640,
        conf=confidence,
        iou=0.50,
        classes=[0],
        device="cpu",
        verbose=False
    )

    result = results[0]
    boxes = result.boxes

    count = 0 if boxes is None else len(boxes)

    print(f"Confidence {confidence:.2f}: {count} deteksi")

    if count > 0:
        for box in boxes:
            score = float(box.conf[0])
            print(f"  Manusia terdeteksi: {score:.4f}")

    if confidence == 0.05:
        best_result = result

if best_result is not None:
    annotated = best_result.plot()

    cv2.imwrite(
        str(OUTPUT_PATH),
        annotated
    )

    print()
    print("Gambar debug:", OUTPUT_PATH)

print("=" * 45)
print("PENGUJIAN SELESAI")
print("=" * 45)
