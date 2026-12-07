# Pemantau Ruangan — PIR + Relay + YOLO + Telegram + Supabase

Paket ini memperbarui project Flask Pemantau Ruangan dengan dua pemicu rekaman otomatis yang independen:

1. **HC-SR501 (PIR)** mendeteksi aktivitas gerakan. Saat toggle Sensor PIR di dashboard ON, ESP32-CAM mengirim trigger ke Flask dan Flask langsung memulai rekaman dengan sumber `pir`.
2. **YOLO11n custom (`models/best.pt`)** menganalisis frame kamera secara independen. Jika manusia terkonfirmasi, Flask memulai rekaman dengan sumber `yolo`, tanpa bergantung pada status toggle PIR.

ESP32-CAM hanya menyediakan stream kamera, membaca sinyal PIR, mengendalikan relay, dan mengirim trigger. Inferensi YOLO berlangsung di laptop/server Flask. Tidak ada motion detection berdasarkan perbedaan frame kamera.

## Perilaku sistem

| Kondisi | Tindakan |
|---|---|
| Toggle PIR ON dan HC-SR501 mendeteksi gerakan | Relay GPIO15 aktif sebentar; ESP32 mengirim trigger; Flask merekam sumber `pir` |
| Toggle PIR OFF | ESP32 berhenti memproses/mengirim pemicu PIR; YOLO tetap berjalan |
| YOLO mengonfirmasi manusia | Flask merekam sumber `yolo`, walaupun PIR OFF |
| PIR aktif tetapi YOLO tidak menemukan manusia | Rekaman PIR tetap dibuat; YOLO tidak membatalkannya |
| PIR dan YOLO terpicu saat satu klip sedang berlangsung | Klip aktif sudah memuat frame saat itu; writer kedua tidak dibuat secara paralel |
| Kamera diduga tertutup/terhalang | Telegram mengirim peringatan terpisah |
| Operator mengambil bukti manual | Flask merekam sumber `manual` |

**Catatan:** HC-SR501 mendeteksi gerakan/aktivitas inframerah, bukan mengidentifikasi manusia. Karena itu, gerakan nonmanusia dapat tetap memicu rekaman PIR. YOLO hanya menambah rekaman ketika model mengonfirmasi manusia.

## Isi project

```text
pemantau/
├── app/
│   ├── camera.py                 # capture stream, YOLO, camera obstruction
│   ├── config.py                 # konfigurasi environment
│   ├── notifications.py          # notifikasi Telegram asynchronous
│   ├── recorder.py               # foto + MP4 ke Supabase
│   ├── yolo_detector.py          # model custom best.pt
│   ├── routes/                   # API, login, dashboard, riwayat
│   ├── templates/                # tampilan web
│   └── static/                   # CSS dan JavaScript
├── models/best.pt                # bobot YOLO custom
├── dataset/merged_dataset/       # train, valid, test dan data.yaml
├── training_results/             # hasil training Colab
├── firmware/                    # sketch ESP32-CAM lengkap
├── tools/                        # tes model dan helper Telegram
├── .env.example
├── requirements.txt
└── run.py
```

Dataset yang disertakan memiliki 966 gambar train, 276 validasi, dan 140 test beserta labelnya. Model `best.pt` berasal dari arsip training YOLO yang diberikan.

## 1. Wiring perangkat

| Modul | Pin modul | ESP32-CAM AI Thinker |
|---|---|---|
| HC-SR501 | VCC | 5V |
| HC-SR501 | GND | GND |
| HC-SR501 | OUT | GPIO13 |
| Relay 1-channel | VCC | 5V (sesuai spesifikasi modul) |
| Relay 1-channel | GND | GND bersama |
| Relay 1-channel | IN | GPIO15 |

ESP32-CAM, PIR, dan relay harus memiliki ground bersama. Jangan memberi 5V ke pin GPIO. Pastikan modul relay menerima logika input 3.3V atau gunakan driver yang sesuai.

### Perilaku relay

Firmware memberi **pulsa relay 1 detik setiap kali PIR mendeteksi rising edge**, selama toggle PIR dashboard ON. Default sketch menggunakan `RELAY_ACTIVE_LOW = true`, karena banyak modul relay aktif-LOW. Jika indikator relay bekerja terbalik, ubah nilainya menjadi `false`.

GPIO15 merupakan pin strapping pada ESP32. Karena itu, pastikan rangkaian input relay tidak memaksa level pin yang mengganggu proses boot. Lakukan uji awal tanpa beban yang disambungkan ke kontak relay. Jika board gagal boot atau masuk mode boot yang tidak diinginkan, modul relay/input GPIO15 perlu diisolasi saat reset atau dipindahkan ke GPIO lain yang sesuai.

## 2. Pasang paket pada Windows

Folder project tujuan contoh:

`C:\Users\Admin\Downloads\pemantau_supabase\pemantau`

1. Hentikan Flask dengan `Ctrl+C`.
2. Backup folder project lama.
3. Ekstrak isi ZIP langsung ke folder project (jangan membuat folder project bersarang). Pilih Replace untuk file source yang sama.
4. **Jangan menimpa atau menghapus** `.env`, `.venv`, dan `data/secret.key` lokal. ZIP tidak menyertakan file-file rahasia tersebut.
5. Pastikan folder `models/best.pt` dan `dataset/merged_dataset/` tersedia.

Aktifkan virtual environment dan pasang requirements:

```powershell
cd "C:\Users\Admin\Downloads\pemantau_supabase\pemantau"
.\.venv\Scripts\Activate.ps1
python -m pip uninstall -y opencv-python opencv-python-headless opencv-contrib-python opencv-contrib-python-headless
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Requirements menggunakan `opencv-python-headless==4.11.0.86` sebagai satu-satunya paket yang menyediakan namespace `cv2`. Jangan memasang `opencv-python` dan `opencv-python-headless` bersamaan pada virtual environment yang sama.

## 3. Konfigurasi `.env`

Buat `.env` dari `.env.example` jika belum ada. Untuk project yang sudah berjalan, pertahankan kredensial Supabase, login, dan konfigurasi kamera yang valid. Tambahkan/ubah variabel berikut:

```env
# Stream ESP32-CAM: ganti dengan IP yang muncul di Serial Monitor
CAMERA_SOURCE=http://IP_ESP32_CAM:81/stream

# PIR OFF saat instalasi pertama; aktifkan lewat dashboard
PIR_DEFAULT_ENABLED=false
PIR_TRIGGER_COOLDOWN=8
TRIGGER_API_KEY=API_KEY_ACAK_BARU_MINIMAL_32_KARAKTER

# YOLO berjalan dan dapat merekam manusia secara mandiri
YOLO_ENABLED=true
YOLO_AUTO_CAPTURE=true
YOLO_MODEL_PATH=models/best.pt
YOLO_CONFIDENCE=0.45
YOLO_IOU=0.50
YOLO_IMGSZ=640
YOLO_DEVICE=cpu
YOLO_CLASS_ID=0
YOLO_FRAME_SKIP=2
YOLO_CONFIRM_HITS=2
YOLO_COOLDOWN=30
YOLO_REARM_SECONDS=5

# Telegram - isi dengan token baru dan chat ID milik operator
TELEGRAM_BOT_TOKEN=TOKEN_BOT_BARU
TELEGRAM_CHAT_ID=CHAT_ID_TELEGRAM
LOCAL_DASHBOARD_URL=http://IP_LAPTOP:8000/

# Matikan motion detection berbasis gambar
MOTION_DEFAULT=false

# Camera obstruction check
CAMERA_TAMPER_ENABLED=true
CAMERA_TAMPER_CHECK_SECONDS=1
CAMERA_TAMPER_CONFIRM_SECONDS=8
CAMERA_TAMPER_RECOVERY_SECONDS=3
TAMPER_DARK_MEAN=20
TAMPER_DARK_STD=7
TAMPER_BLUR_MEAN_MAX=55
TAMPER_BLUR_STD_MAX=8
TAMPER_LAPLACIAN_MAX=2.5
```

`YOLO_AUTO_CAPTURE=true` diperlukan agar deteksi manusia membuat bukti otomatis. `PIR_DEFAULT_ENABLED=false` adalah status awal jika belum ada nilai `pir_enabled` tersimpan di tabel `settings`. Setelah pertama kali toggle di dashboard, status disimpan ke Supabase dan dipakai saat restart berikutnya.

`LOCAL_DASHBOARD_URL` adalah alamat lokal laptop. Tautan `172.x.x.x` hanya dapat dibuka perangkat dalam jaringan lokal yang sama; Telegram tidak membuat alamat privat menjadi publik.

## 4. Buat API key baru

Buat key di PowerShell:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Isi hasilnya pada `TRIGGER_API_KEY` di `.env`, dan gunakan nilai yang sama pada `API_KEY` di firmware Arduino. API key digunakan untuk autentikasi endpoint trigger dan polling status PIR.

## 5. Telegram

Simpan token bot hanya di `.env` sebagai `TELEGRAM_BOT_TOKEN` dan chat ID di `TELEGRAM_CHAT_ID`. Arduino tidak memerlukan token Telegram.

Token Telegram yang pernah dibagikan di percakapan harus dicabut/regenerasi melalui BotFather sebelum digunakan. Jangan masukkan token Telegram ke sketch, Git, atau JavaScript.

## 6. Upload firmware Arduino

Gunakan file:

`firmware/Pemantau_Ruangan_ESP32CAM_PIR_RELAY_YOLO.ino`

Ubah dua nilai rahasia berikut sebelum upload:

```cpp
const char* WIFI_PASSWORD = "ISI_PASSWORD_WIFI_KAMU";
const char* API_KEY = "ISI_API_KEY_BARU_YANG_SAMA_DENGAN_ENV";
```

Konfigurasi jaringan yang dipakai firmware:

- SSID: `arza fawazi`
- Flask: `http://172.20.10.2:8000`
- Kamera HTTP server: port `81`
- PIR: GPIO13
- Relay: GPIO15

Pilih board **AI Thinker ESP32-CAM** dan Serial Monitor **115200 baud**. Setelah boot, tunggu pemanasan PIR 30 detik. Firmware memulai dengan PIR OFF sampai berhasil membaca status dari endpoint Flask.

Firmware polling `GET /api/device-settings` tiap 4 detik dengan header `X-API-Key`. Jika toggle PIR OFF dari dashboard, board menerima status tersebut dan berhenti memproses trigger PIR. Jika status server tidak dapat diperbarui selama 15 detik, firmware fail-safe menonaktifkan PIR lokal. Stream kamera tidak ikut dimatikan; YOLO Flask tetap bekerja.

## 7. Jalankan dan uji

Tes model pada gambar dataset:

```powershell
python tools\test_yolo_model.py
```

Jalankan Flask:

```powershell
python run.py
```

Buka dashboard menggunakan IP laptop yang benar, misalnya `http://172.20.10.2:8000/`. Login, lalu lakukan uji berikut:

1. Pastikan status kamera online dan YOLO siap.
2. Pastikan toggle **Sensor PIR** OFF pada awal pengujian. Dalam keadaan OFF, YOLO tetap dapat mendeteksi manusia dan merekam jika `YOLO_AUTO_CAPTURE=true`.
3. Aktifkan toggle **Sensor PIR**. Tunggu sampai Serial Monitor menampilkan `[PIR] SENSOR DIAKTIFKAN dari dashboard`.
4. Picu PIR. Firmware mengaktifkan relay selama 1 detik dan mengirim `POST /api/trigger`. Flask membuat event sumber `pir`, foto, dan video.
5. Arahkan kamera pada manusia. Setelah dua inferensi positif berturut-turut, YOLO membuat event sumber `yolo` dan merekam. Ini tidak bergantung pada toggle PIR.
6. Nonaktifkan toggle PIR. ESP32 menerima status OFF dalam interval polling berikutnya; YOLO tetap berjalan.
7. Periksa Riwayat dan Supabase Storage untuk event `pir`, `yolo`, atau `manual`.

### Batasan perekaman bersamaan

Recorder menggunakan satu proses penulisan klip pada satu waktu untuk menjaga penggunaan CPU/RAM. Jika PIR dan YOLO terpicu saat klip aktif, frame saat itu sudah tercakup dalam klip yang berjalan; aplikasi tidak membuat dua proses penulisan MP4 paralel. Pemicu PIR memiliki cooldown, sedangkan YOLO memakai konfirmasi, cooldown, dan rearm setelah manusia tidak terlihat.

### Kamera tertutup/terhalang

Pemeriksaan ini menggunakan statistik kecerahan, keseragaman, dan blur pada frame. Itu merupakan indikasi, bukan kepastian seseorang menutup lensa. Ruangan gelap atau bidang polos dapat menghasilkan peringatan palsu; kalibrasikan ambang sesuai lokasi pemasangan.

## 8. Endpoint utama

| Endpoint | Penggunaan |
|---|---|
| `GET /api/status` | Status dashboard setelah login |
| `POST /api/settings/pir` | Toggle PIR dari dashboard (CSRF/login) |
| `GET /api/device-settings` | ESP32 polling `pir_enabled` dengan X-API-Key |
| `POST /api/trigger` | ESP32 mengirim event PIR dengan X-API-Key |
| `POST /api/capture` | Perekaman manual setelah login |
| `GET /stream` | Stream web setelah login |

## Catatan keamanan

Jangan masukkan `.env`, `data/secret.key`, `.venv`, atau kredensial ke Git/ZIP publik. Jika Supabase Secret Key, token Telegram, password admin, atau API key pernah dibagikan, rotasi nilainya dan perbarui hanya pada `.env` lokal serta sketch Arduino yang digunakan.
