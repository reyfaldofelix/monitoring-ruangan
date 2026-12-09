/*
  ==========================================================
  PEMANTAU RUANGAN
  ESP32-CAM AI THINKER + HC-SR501 + RELAY + FLASK / YOLO
  ==========================================================

  ESP32-CAM:
    - Menyediakan MJPEG stream.
    - Membaca sensor PIR pada GPIO13.
    - Mengendalikan relay GPIO15 untuk buzzer setelah YOLO mengonfirmasi manusia.
    - Mengirim trigger PIR ke Flask secara terpisah.
    - Membaca toggle PIR dari Flask; toggle ini tidak mengatur alarm YOLO.

  Laptop / Flask:
    - Menjalankan YOLO pada stream kamera.
    - YOLO dapat memicu perekaman dan alarm manusia secara independen dari PIR.
    - Flask mengirim alarm_seq YOLO dan status toggle PIR melalui /api/device-settings.

  Stream : http://IP_ESP32:81/stream
  Ping   : http://IP_ESP32:81/ping
  Flask  : http://172.20.10.2:8000
  Trigger: http://172.20.10.2:8000/api/trigger
  Settings: http://172.20.10.2:8000/api/device-settings

  PIR OUT: GPIO13
  RELAY IN: GPIO15 (kontrol alarm buzzer setelah konfirmasi YOLO)

  RANGKAIAN KONTAK RELAY (SESUAI KABEL PENGGUNA):
    - Relay DC+ -> +5V
    - Relay DC- -> GND
    - Relay IN  -> GPIO15 ESP32-CAM
    - Relay COM -> +5V
    - Relay NO  -> Buzzer (+)
    - Buzzer (-)-> GND
    - Relay NC  -> tidak digunakan

  ALUR BUZZER:
    - YOLO di Flask berjalan independen dari PIR.
    - Setiap konfirmasi manusia baru dari YOLO menaikkan alarm_seq.
    - ESP32-CAM membaca alarm_seq dan membunyikan buzzer 3 detik.
    - Toggle PIR hanya mengatur sensor PIR, bukan alarm YOLO.

  BOARD: AI Thinker ESP32-CAM
  SERIAL: 115200 baud
  ==========================================================
*/

#include "esp_camera.h"
#include "esp_http_server.h"
#include <WiFi.h>
#include <HTTPClient.h>
#include <string.h>
#include <stdio.h>
#include <limits.h>

// ==========================================================
// 1. WIFI DAN FLASK
// ==========================================================

const char* WIFI_SSID = "iPhone";
const char* WIFI_PASSWORD = "nisacantik";

const char* TRIGGER_URL =
  "http://172.20.10.7:8000/api/trigger";

const char* DEVICE_SETTINGS_URL =
  "http://172.20.10.7:8000/api/device-settings";

// Isi dengan nilai TRIGGER_API_KEY yang sama di file .env.
// Gunakan API key baru karena key sebelumnya sudah pernah terekspos.
const char* API_KEY = "P5Snl5twRelGW53BkNuCaW8YM2uAQOTJlPmdWPGt9ng";

// ==========================================================
// 2. PIN PIR DAN RELAY
// ==========================================================

#define PIR_PIN 13
#define RELAY_PIN 15

// Modul relay 1-channel 5V yang umum dipakai biasanya aktif LOW.
// Untuk modul aktif LOW: true. Jika saat tes relay tidak berpindah, cek tipe modul.
static const bool RELAY_ACTIVE_LOW = true;
static const unsigned long RELAY_DEFAULT_PULSE_MS = 3000UL;
static const unsigned long RELAY_MIN_PULSE_MS = 300UL;
static const unsigned long RELAY_MAX_PULSE_MS = 3000UL;
static const unsigned long PIR_WARMUP_MS = 30000UL;
static const unsigned long PIR_RETRY_MS = 5000UL;
static const unsigned long PIR_EDGE_GUARD_MS = 1200UL;

// Polling tiap 1 detik agar alarm YOLO cepat diterima ESP32-CAM.
static const unsigned long SETTINGS_POLL_MS = 1000UL;
// PIR otomatis OFF jika Flask tidak berhasil dihubungi selama 90 detik.
static const unsigned long SETTINGS_STALE_MS = 90000UL;
// Batasi log kegagalan agar Serial Monitor tidak dibanjiri pesan.
static const unsigned long SETTINGS_ERROR_LOG_MS = 15000UL;

unsigned long pirReadyAt = 0;
unsigned long lastPirPostAt = 0;
unsigned long lastPirEdgeAt = 0;
unsigned long lastSettingsPollAt = 0;
unsigned long lastSettingsSuccessAt = 0;
unsigned long lastSettingsErrorLogAt = 0;
unsigned long lastWiFiCheckAt = 0;
unsigned long relayOffAt = 0;
unsigned long lastAlarmSequence = 0;
bool hasAlarmSequence = false;

int previousPirState = LOW;
int lastLoggedPirState = -1;

bool pirArmed = false;
bool pirEnabledRemote = false;     // Fail-safe: OFF sampai Flask memberi status valid.
bool hasValidPirSetting = false;
bool pendingPirTrigger = false;
bool relayIsOn = false;

unsigned int settingsFailureCount = 0;

// ==========================================================
// 3. PIN KAMERA AI THINKER ESP32-CAM
// ==========================================================

#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5

#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// ==========================================================
// 4. HTTP CAMERA SERVER
// ==========================================================

httpd_handle_t streamHttpd = nullptr;

static const char* STREAM_CONTENT_TYPE =
  "multipart/x-mixed-replace;boundary=frame";

static const char* STREAM_BOUNDARY =
  "\r\n--frame\r\n";

static const char* STREAM_PART =
  "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

// ==========================================================
// 5. RELAY CONTROL (NON-BLOCKING)
// ==========================================================

void setRelay(bool active) {
  const uint8_t onLevel = RELAY_ACTIVE_LOW ? LOW : HIGH;
  const uint8_t offLevel = RELAY_ACTIVE_LOW ? HIGH : LOW;

  digitalWrite(RELAY_PIN, active ? onLevel : offLevel);
  relayIsOn = active;
}

void forceRelayOff() {
  setRelay(false);
  relayOffAt = 0;
}

// Fungsi ini dipanggil setiap alarm_seq baru dari konfirmasi YOLO.
// Sengaja tidak memeriksa status PIR: YOLO dan buzzer berdiri sendiri.
void triggerRelayPulse(unsigned long durationMs) {
  // Jika buzzer sedang ON, biarkan pulsa yang sedang berjalan selesai.
  if (relayIsOn) {
    Serial.println("[BUZZER] Relay masih ON; alarm baru tidak memperpanjang pulsa");
    return;
  }

  if (durationMs < RELAY_MIN_PULSE_MS) durationMs = RELAY_MIN_PULSE_MS;
  if (durationMs > RELAY_MAX_PULSE_MS) durationMs = RELAY_MAX_PULSE_MS;

  setRelay(true);
  relayOffAt = millis() + durationMs;
  Serial.printf("[BUZZER] YOLO mendeteksi manusia; relay ON selama %lu ms\n", durationMs);
}

void serviceRelay() {
  if (relayIsOn && static_cast<long>(millis() - relayOffAt) >= 0) {
    forceRelayOff();
    Serial.println("[BUZZER] Waktu alarm selesai; relay OFF");
  }
}

// ==========================================================
// 6. PING HANDLER
// ==========================================================

static esp_err_t pingHandler(httpd_req_t* req) {
  const char* response = "ESP32-CAM HTTP OK";
  httpd_resp_set_type(req, "text/plain");
  return httpd_resp_send(req, response, HTTPD_RESP_USE_STRLEN);
}

// ==========================================================
// 7. MJPEG STREAM HANDLER
// ==========================================================

static esp_err_t streamHandler(httpd_req_t* req) {
  Serial.println("[CAM] Client membuka stream");

  esp_err_t res = httpd_resp_set_type(req, STREAM_CONTENT_TYPE);
  if (res != ESP_OK) {
    Serial.printf("[CAM] Gagal mengatur Content-Type: %d\n", res);
    return res;
  }

  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  httpd_resp_set_hdr(req, "Pragma", "no-cache");

  char header[64];
  bool firstFrame = true;

  while (true) {
    camera_fb_t* fb = esp_camera_fb_get();

    if (fb == nullptr) {
      Serial.println("[CAM] Gagal mengambil frame");
      return ESP_FAIL;
    }

    const size_t frameLength = fb->len;
    const size_t headerLength = snprintf(
      header,
      sizeof(header),
      STREAM_PART,
      static_cast<unsigned int>(frameLength)
    );

    res = httpd_resp_send_chunk(
      req,
      STREAM_BOUNDARY,
      strlen(STREAM_BOUNDARY)
    );

    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(req, header, headerLength);
    }

    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(
        req,
        reinterpret_cast<const char*>(fb->buf),
        frameLength
      );
    }

    esp_camera_fb_return(fb);

    if (firstFrame) {
      if (res == ESP_OK) {
        Serial.printf(
          "[CAM] Frame pertama terkirim: %u bytes\n",
          static_cast<unsigned int>(frameLength)
        );
      } else {
        Serial.printf("[CAM] Frame pertama gagal dikirim: %d\n", res);
      }
      firstFrame = false;
    }

    if (res != ESP_OK) {
      Serial.printf("[CAM] Stream terputus: %d\n", res);
      break;
    }

    delay(10);
  }

  return res;
}

// ==========================================================
// 8. START CAMERA STREAM SERVER
// ==========================================================

void startCameraStream() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 81;
  config.ctrl_port = 32769;
  config.max_uri_handlers = 2;
  config.stack_size = 12288;
  config.lru_purge_enable = true;

  httpd_uri_t pingUri = {};
  pingUri.uri = "/ping";
  pingUri.method = HTTP_GET;
  pingUri.handler = pingHandler;

  httpd_uri_t streamUri = {};
  streamUri.uri = "/stream";
  streamUri.method = HTTP_GET;
  streamUri.handler = streamHandler;

  const esp_err_t result = httpd_start(&streamHttpd, &config);
  if (result != ESP_OK) {
    Serial.printf("[CAM] Gagal memulai HTTP server: %d\n", result);
    return;
  }

  const esp_err_t pingResult =
    httpd_register_uri_handler(streamHttpd, &pingUri);
  const esp_err_t streamResult =
    httpd_register_uri_handler(streamHttpd, &streamUri);

  Serial.printf("[CAM] Registrasi ping: %d\n", pingResult);
  Serial.printf("[CAM] Registrasi stream: %d\n", streamResult);
  Serial.println("[CAM] HTTP Server port 81 aktif");
}

// ==========================================================
// 9. CAMERA INITIALIZATION
// ==========================================================

bool startCamera() {
  camera_config_t config = {};

  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;

  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;

  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;

  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;

  if (psramFound()) {
    Serial.println("[CAM] PSRAM ditemukan");
    config.frame_size = FRAMESIZE_VGA;
    config.jpeg_quality = 12;
    config.fb_count = 2;
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.grab_mode = CAMERA_GRAB_LATEST;
  } else {
    Serial.println("[CAM] PSRAM tidak ditemukan");
    config.frame_size = FRAMESIZE_QVGA;
    config.jpeg_quality = 15;
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  }

  Serial.println("[CAM] Memulai kamera...");
  const esp_err_t err = esp_camera_init(&config);
  sensor_t *s = esp_camera_sensor_get();

if (s != NULL) {
    s->set_vflip(s, 1);
    s->set_hmirror(s, 1);
}
  if (err != ESP_OK) {
    Serial.printf("[CAM] Kamera gagal: 0x%x\n", err);
    return false;
  }

  Serial.println("[CAM] Kamera siap");
  return true;
}

// ==========================================================
// 10. WIFI
// ==========================================================

bool connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("[WiFi] Menghubungkan");
  const unsigned long startAt = millis();

  while (WiFi.status() != WL_CONNECTED &&
         millis() - startAt < 30000UL) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[WiFi] Gagal terhubung");
    return false;
  }

  Serial.println("[WiFi] Berhasil terhubung");
  Serial.print("[WiFi] IP ESP32-CAM: ");
  Serial.println(WiFi.localIP());
  Serial.print("[WiFi] Gateway: ");
  Serial.println(WiFi.gatewayIP());
  Serial.print("[WiFi] RSSI: ");
  Serial.print(WiFi.RSSI());
  Serial.println(" dBm");
  Serial.print("[WiFi] MAC Address: ");
  Serial.println(WiFi.macAddress());

  Serial.print("[CAM] Ping: http://");
  Serial.print(WiFi.localIP());
  Serial.println(":81/ping");
  Serial.print("[CAM] Stream: http://");
  Serial.print(WiFi.localIP());
  Serial.println(":81/stream");

  return true;
}

// ==========================================================
// 11. PARSE STATUS PIR DARI JSON FLASK
// ==========================================================

bool parsePirEnabled(const String& body, bool& enabled) {
  const int keyPosition = body.indexOf("\"pir_enabled\"");
  if (keyPosition < 0) return false;

  const int colonPosition = body.indexOf(':', keyPosition);
  if (colonPosition < 0) return false;

  int valuePosition = colonPosition + 1;
  while (valuePosition < static_cast<int>(body.length()) &&
         (body[valuePosition] == ' ' ||
          body[valuePosition] == '\t' ||
          body[valuePosition] == '\r' ||
          body[valuePosition] == '\n')) {
    valuePosition++;
  }

  if (body.startsWith("true", valuePosition)) {
    enabled = true;
    return true;
  }

  if (body.startsWith("false", valuePosition)) {
    enabled = false;
    return true;
  }

  return false;
}

bool parseJsonUnsigned(const String& body, const char* key, unsigned long& value) {
  const String quotedKey = String("\"") + key + "\"";
  const int keyPosition = body.indexOf(quotedKey);
  if (keyPosition < 0) return false;

  const int colonPosition = body.indexOf(':', keyPosition);
  if (colonPosition < 0) return false;

  int position = colonPosition + 1;
  while (position < static_cast<int>(body.length())) {
    const char c = body[position];
    if (c != ' ' && c != '\t' && c != '\r' && c != '\n') break;
    position++;
  }

  if (position >= static_cast<int>(body.length()) ||
      body[position] < '0' || body[position] > '9') return false;

  unsigned long parsed = 0;
  while (position < static_cast<int>(body.length())) {
    const char c = body[position];
    if (c < '0' || c > '9') break;
    const unsigned long digit = static_cast<unsigned long>(c - '0');
    if (parsed > (ULONG_MAX - digit) / 10UL) return false;
    parsed = parsed * 10UL + digit;
    position++;
  }

  value = parsed;
  return true;
}

// ==========================================================
// 12. POLLING TOGGLE PIR DARI DASHBOARD FLASK
// ==========================================================

bool syncPirSetting() {
  if (WiFi.status() != WL_CONNECTED) {
    return false;
  }

  WiFiClient client;
  client.setTimeout(8000);
  client.setNoDelay(true);

  HTTPClient http;
  http.setConnectTimeout(8000);
  http.setTimeout(10000);
  http.setReuse(false);

  if (!http.begin(client, DEVICE_SETTINGS_URL)) {
    settingsFailureCount++;
    const unsigned long now = millis();
    if (lastSettingsErrorLogAt == 0 ||
        now - lastSettingsErrorLogAt >= SETTINGS_ERROR_LOG_MS) {
      lastSettingsErrorLogAt = now;
      Serial.println("[PIR] Gagal membuka endpoint device-settings Flask");
    }
    return false;
  }

  http.addHeader("X-API-Key", API_KEY);
  http.addHeader("Connection", "close");

  const int code = http.GET();
  String body;
  String errorText;

  if (code > 0) {
    body = http.getString();
  } else {
    errorText = http.errorToString(code);
  }

  http.end();

  if (code != 200) {
    settingsFailureCount++;
    const unsigned long now = millis();
    if (lastSettingsErrorLogAt == 0 ||
        now - lastSettingsErrorLogAt >= SETTINGS_ERROR_LOG_MS) {
      lastSettingsErrorLogAt = now;
      Serial.printf("[PIR] Gagal mengambil status toggle: HTTP %d", code);
      if (errorText.length() > 0) {
        Serial.printf(" (%s)", errorText.c_str());
      }
      Serial.println();
      if (body.length() > 0) {
        Serial.print("[PIR] Respons Flask: ");
        Serial.println(body);
      }
    }
    return false;
  }

  bool newEnabled = false;
  unsigned long newAlarmSequence = 0;
  unsigned long alarmDurationMs = RELAY_DEFAULT_PULSE_MS;

  if (!parsePirEnabled(body, newEnabled) ||
      !parseJsonUnsigned(body, "alarm_seq", newAlarmSequence)) {
    settingsFailureCount++;
    const unsigned long now = millis();
    if (lastSettingsErrorLogAt == 0 ||
        now - lastSettingsErrorLogAt >= SETTINGS_ERROR_LOG_MS) {
      lastSettingsErrorLogAt = now;
      Serial.println("[DEVICE] Respons Flask tidak memiliki pir_enabled/alarm_seq yang valid");
      Serial.print("[DEVICE] Body: ");
      Serial.println(body);
    }
    return false;
  }

  if (!parseJsonUnsigned(body, "alarm_duration_ms", alarmDurationMs)) {
    alarmDurationMs = RELAY_DEFAULT_PULSE_MS;
  }

  lastSettingsSuccessAt = millis();
  settingsFailureCount = 0;
  lastSettingsErrorLogAt = 0;

  const bool firstValidSetting = !hasValidPirSetting;
  const bool changed = (newEnabled != pirEnabledRemote);

  hasValidPirSetting = true;
  pirEnabledRemote = newEnabled;

  if (firstValidSetting || changed) {
    // Ambil keadaan PIR terkini agar saat toggle ON tidak dianggap edge palsu.
    previousPirState = digitalRead(PIR_PIN);
    pendingPirTrigger = false;

    if (pirEnabledRemote) {
      Serial.println("[PIR] Status dashboard diterima: ON");
    } else {
      // PIR OFF hanya menghentikan trigger dari sensor PIR.
      // Jangan matikan atau mengubah status alarm YOLO.
      Serial.println("[PIR] Status dashboard diterima: OFF; alarm YOLO tetap aktif");
    }
  }

  // Sinkronisasi awal hanya mencatat sequence agar alarm lama tidak berbunyi
  // saat board baru dinyalakan. Sequence baru selalu diproses, tanpa syarat PIR.
  if (!hasAlarmSequence) {
    lastAlarmSequence = newAlarmSequence;
    hasAlarmSequence = true;
    Serial.printf("[BUZZER] Sinkronisasi awal alarm_seq=%lu\n", lastAlarmSequence);
  } else if (newAlarmSequence > lastAlarmSequence) {
    Serial.printf(
      "[BUZZER] Perintah YOLO baru diterima: alarm_seq %lu -> %lu\n",
      lastAlarmSequence,
      newAlarmSequence
    );
    lastAlarmSequence = newAlarmSequence;
    triggerRelayPulse(alarmDurationMs);
  } else if (newAlarmSequence < lastAlarmSequence) {
    // Server Flask restart sehingga penghitung kembali ke nol. Jangan bunyikan alarm lama.
    lastAlarmSequence = newAlarmSequence;
    Serial.println("[BUZZER] Sequence Flask di-reset; sinkronisasi ulang tanpa bunyi");
  }

  return true;
}

// ==========================================================
// 13. PIR TRIGGER KE FLASK
// ==========================================================

bool sendPirTrigger() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[PIR] Wi-Fi terputus; trigger tetap antre");
    return false;
  }

  WiFiClient client;
  client.setTimeout(8000);
  client.setNoDelay(true);

  HTTPClient http;
  http.setConnectTimeout(8000);
  http.setTimeout(10000);
  http.setReuse(false);

  if (!http.begin(client, TRIGGER_URL)) {
    Serial.println("[PIR] Gagal membuka URL Flask");
    return false;
  }

  http.addHeader("X-API-Key", API_KEY);
  http.addHeader("Connection", "close");

  // Endpoint Flask menerima POST body kosong.
  const int code = http.POST("");
  String body;
  if (code > 0) {
    body = http.getString();
  }
  http.end();

  Serial.printf("[PIR] HTTP Response: %d\n", code);
  if (body.length() > 0) {
    Serial.print("[PIR] Respons Flask: ");
    Serial.println(body);
  }

  // Terima seluruh respons 2xx sebagai sukses, termasuk 200 atau 202.
  if (code >= 200 && code < 300) {
    Serial.println("[PIR] Trigger diterima Flask; kamera/Recorder diproses server");
    return true;
  }

  if (code < 0) {
    Serial.printf("[PIR] Detail koneksi: %s\n", http.errorToString(code).c_str());
  }

  Serial.println("[PIR] Trigger belum diterima; akan dicoba ulang");
  return false;
}

// ==========================================================
// 14. SETUP
// ==========================================================

void setup() {
  Serial.begin(115200);
  delay(1000);

  Serial.println();
  Serial.println("====================================================");
  Serial.println(" PEMANTAU RUANGAN - PIR + BUZZER RELAY + YOLO (FLASK)");
  Serial.println(" YOLO BERJALAN DI LAPTOP, BUKAN DI ESP32-CAM");
  Serial.println("====================================================");

  // Set level OFF sebelum mengubah pin relay menjadi OUTPUT.
  const uint8_t relayOffLevel = RELAY_ACTIVE_LOW ? HIGH : LOW;
  digitalWrite(RELAY_PIN, relayOffLevel);
  pinMode(RELAY_PIN, OUTPUT);
  setRelay(false);
  relayOffAt = 0;

  pinMode(PIR_PIN, INPUT);

  while (!connectWiFi()) {
    Serial.println("[WiFi] Mencoba kembali dalam 5 detik...");
    delay(5000);
  }

  if (!startCamera()) {
    Serial.println("[FATAL] Kamera gagal diinisialisasi");
    while (true) delay(1000);
  }

  startCameraStream();

  previousPirState = digitalRead(PIR_PIN);
  pirReadyAt = millis() + PIR_WARMUP_MS;
  lastSettingsPollAt = 0;
  lastSettingsSuccessAt = 0;
  hasValidPirSetting = false;
  pirEnabledRemote = false;

  Serial.println("[PIR] Pemanasan sensor 30 detik");
  Serial.println("[PIR] Menunggu status toggle dari Flask; kondisi awal OFF");
  Serial.println("[RELAY] GPIO15 siap; kondisi awal buzzer OFF");
  Serial.println("[BUZZER] Alarm YOLO independen dari status PIR");
  Serial.println("[SYSTEM] Deteksi manusia YOLO dapat membunyikan buzzer walaupun PIR OFF");
}

// ==========================================================
// 15. LOOP UTAMA
// ==========================================================

void loop() {
  const unsigned long now = millis();

  // Relay pulse berjalan non-blocking.
  serviceRelay();

  // Wi-Fi reconnect.
  if (WiFi.status() != WL_CONNECTED &&
      now - lastWiFiCheckAt >= 5000UL) {
    lastWiFiCheckAt = now;
    Serial.println("[WiFi] Koneksi terputus; mencoba reconnect...");
    WiFi.reconnect();
  }

  // Poll toggle PIR dari dashboard.
  if (WiFi.status() == WL_CONNECTED &&
      (lastSettingsPollAt == 0 ||
       now - lastSettingsPollAt >= SETTINGS_POLL_MS)) {
    lastSettingsPollAt = now;
    syncPirSetting();
  }

  // Fail-safe: hanya OFF jika benar-benar tidak ada respons Flask
  // selama lebih dari 90 detik.
  const unsigned long settingsNow = millis();

  if (pirEnabledRemote &&
    lastSettingsSuccessAt > 0 &&
    settingsNow - lastSettingsSuccessAt > SETTINGS_STALE_MS) {

    pirEnabledRemote = false;
    pendingPirTrigger = false;
    previousPirState = digitalRead(PIR_PIN);

    // Fail-safe ini hanya untuk pemicu PIR. Pulsa buzzer yang sudah aktif
    // tetap dimatikan oleh serviceRelay() sesuai durasinya sendiri.
    Serial.println("[PIR] Fail-safe OFF: status Flask tidak diperbarui selama 90 detik");
  }

  const int pirState = digitalRead(PIR_PIN);

  // Pemanasan PIR 30 detik.
  if (!pirArmed) {
    previousPirState = pirState;

    if (static_cast<long>(now - pirReadyAt) >= 0) {
      pirArmed = true;
      previousPirState = digitalRead(PIR_PIN);
      lastLoggedPirState = -1;
      Serial.println("[PIR] Sensor siap");
    }

    delay(30);
    return;
  }

  // Log perubahan level GPIO untuk diagnosis sensor.
  if (pirState != lastLoggedPirState) {
    lastLoggedPirState = pirState;
    Serial.printf("[PIR] GPIO13 = %s\n", pirState == HIGH ? "HIGH" : "LOW");
  }

  // Toggle PIR OFF hanya menonaktifkan pemicu PIR.
  // Kamera stream dan inferensi YOLO di Flask tidak dihentikan.
  if (!pirEnabledRemote) {
    previousPirState = pirState;
    pendingPirTrigger = false;
    delay(30);
    return;
  }

  // Deteksi rising edge PIR (LOW -> HIGH).
  const bool risingEdge = (pirState == HIGH && previousPirState == LOW);
  previousPirState = pirState;

  if (risingEdge && now - lastPirEdgeAt >= PIR_EDGE_GUARD_MS) {
    lastPirEdgeAt = now;
    pendingPirTrigger = true;

    Serial.println("[PIR] AKTIVITAS GERAKAN TERDETEKSI");
    Serial.println("[PIR] Trigger dikirim ke Flask; menunggu konfirmasi manusia dari YOLO untuk buzzer");
  }

  // Kirim trigger ke Flask; ulangi jika koneksi gagal.
  if (pendingPirTrigger &&
      (lastPirPostAt == 0 ||
       now - lastPirPostAt >= PIR_RETRY_MS)) {
    lastPirPostAt = now;

    if (sendPirTrigger()) {
      pendingPirTrigger = false;
    }
  }

  delay(30);
}
