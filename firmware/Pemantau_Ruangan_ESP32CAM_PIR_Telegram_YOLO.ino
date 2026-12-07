/*
  =============================================================
  PEMANTAU RUANGAN - ESP32-CAM AI THINKER + HC-SR501 + RELAY
  =============================================================

  TUGAS ESP32-CAM:
  1. Menyediakan stream kamera MJPEG.
  2. Membaca PIR HC-SR501 pada GPIO13.
  3. Mengirim trigger PIR ke Flask jika toggle PIR di dashboard ON.
  4. Mengaktifkan relay GPIO15 selama RELAY_PULSE_MS saat PIR trigger.
  5. Mengambil status toggle PIR dari Flask setiap beberapa detik.

  YOLO TIDAK DIJALANKAN DI ESP32-CAM.
  YOLO berjalan di Flask/laptop dan dapat memulai rekaman secara mandiri.

  CAMERA:
    Ping   : http://IP_ESP32:81/ping
    Stream : http://IP_ESP32:81/stream

  FLASK:
    Trigger        : http://172.20.10.2:8000/api/trigger
    Device setting : http://172.20.10.2:8000/api/device-settings

  PIN:
    PIR OUT : GPIO13
    Relay IN: GPIO15

  BOARD: AI Thinker ESP32-CAM
  SERIAL: 115200 baud
  =============================================================
*/

#include "esp_camera.h"
#include "esp_http_server.h"
#include <WiFi.h>
#include <HTTPClient.h>
#include <string.h>
#include <stdio.h>

// =============================================================
// 1. WIFI DAN FLASK - KONFIGURASI JARINGAN DIPERTAHANKAN
// =============================================================

const char* WIFI_SSID = "arza fawazi";
const char* WIFI_PASSWORD = "ISI_PASSWORD_WIFI_KAMU";

const char* FLASK_BASE_URL = "http://172.20.10.2:8000";
const char* TRIGGER_URL = "http://172.20.10.2:8000/api/trigger";
const char* DEVICE_SETTINGS_URL = "http://172.20.10.2:8000/api/device-settings";

// Harus sama persis dengan TRIGGER_API_KEY pada .env.
// Gunakan API key baru, karena key lama sudah pernah dibagikan.
const char* API_KEY = "ISI_API_KEY_BARU_YANG_SAMA_DENGAN_ENV";

// =============================================================
// 2. PIN PIR DAN RELAY
// =============================================================

#define PIR_PIN 13
#define RELAY_PIN 15

// Sebagian besar modul relay 1-channel 5V aktif LOW.
// Ubah ke false jika modul relay kamu aktif HIGH.
static const bool RELAY_ACTIVE_LOW = true;
static const unsigned long RELAY_PULSE_MS = 1000UL;

static const unsigned long PIR_WARMUP_MS = 30000UL;
static const unsigned long PIR_RETRY_MS = 5000UL;
static const unsigned long PIR_EDGE_GUARD_MS = 1200UL;
static const unsigned long SETTINGS_POLL_MS = 4000UL;
static const unsigned long SETTINGS_STALE_MS = 15000UL;

unsigned long pirReadyAt = 0;
unsigned long lastPirPostAt = 0;
unsigned long lastPirEdgeAt = 0;
unsigned long lastSettingsPollAt = 0;
unsigned long lastSettingsSuccessAt = 0;
unsigned long lastWiFiCheckAt = 0;
unsigned long relayOffAt = 0;

int previousPirState = LOW;
bool pirArmed = false;
bool pirEnabledRemote = false;  // Fail-safe: OFF sampai Flask mengonfirmasi.
bool pendingPirTrigger = false;
bool relayIsOn = false;

// =============================================================
// 3. PIN KAMERA AI THINKER ESP32-CAM
// =============================================================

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

// =============================================================
// 4. HTTP CAMERA SERVER
// =============================================================

httpd_handle_t streamHttpd = nullptr;

static const char* STREAM_CONTENT_TYPE =
  "multipart/x-mixed-replace;boundary=frame";

static const char* STREAM_BOUNDARY =
  "\r\n--frame\r\n";

static const char* STREAM_PART =
  "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

// =============================================================
// 5. RELAY CONTROL
// =============================================================

void setRelay(bool active) {
  const uint8_t onLevel = RELAY_ACTIVE_LOW ? LOW : HIGH;
  const uint8_t offLevel = RELAY_ACTIVE_LOW ? HIGH : LOW;
  digitalWrite(RELAY_PIN, active ? onLevel : offLevel);
  relayIsOn = active;
}

void triggerRelayPulse() {
  setRelay(true);
  relayOffAt = millis() + RELAY_PULSE_MS;
  Serial.println("[RELAY] Aktif: pulsa relay karena trigger PIR");
}

void serviceRelay() {
  if (relayIsOn && static_cast<long>(millis() - relayOffAt) >= 0) {
    setRelay(false);
    Serial.println("[RELAY] Nonaktif");
  }
}

// =============================================================
// 6. PING HANDLER
// =============================================================

static esp_err_t pingHandler(httpd_req_t* req) {
  const char* response = "ESP32-CAM HTTP OK";
  httpd_resp_set_type(req, "text/plain");
  return httpd_resp_send(req, response, HTTPD_RESP_USE_STRLEN);
}

// =============================================================
// 7. MJPEG STREAM HANDLER
// =============================================================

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

    const size_t headerLen = snprintf(
      header,
      sizeof(header),
      STREAM_PART,
      static_cast<unsigned int>(fb->len)
    );

    res = httpd_resp_send_chunk(req, STREAM_BOUNDARY, strlen(STREAM_BOUNDARY));
    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(req, header, headerLen);
    }
    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(
        req,
        reinterpret_cast<const char*>(fb->buf),
        fb->len
      );
    }

    if (firstFrame) {
      if (res == ESP_OK) {
        Serial.printf("[CAM] Frame pertama terkirim: %u bytes\n",
                      static_cast<unsigned int>(fb->len));
      } else {
        Serial.printf("[CAM] Frame pertama gagal dikirim: %d\n", res);
      }
      firstFrame = false;
    }

    esp_camera_fb_return(fb);

    if (res != ESP_OK) {
      Serial.printf("[CAM] Stream terputus: %d\n", res);
      break;
    }
    delay(10);
  }
  return res;
}

// =============================================================
// 8. START CAMERA STREAM SERVER
// =============================================================

void startCameraStream() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 81;
  config.ctrl_port = 32769;
  config.max_uri_handlers = 2;
  config.stack_size = 8192;
  config.lru_purge_enable = true;

  httpd_uri_t pingUri = {};
  pingUri.uri = "/ping";
  pingUri.method = HTTP_GET;
  pingUri.handler = pingHandler;

  httpd_uri_t streamUri = {};
  streamUri.uri = "/stream";
  streamUri.method = HTTP_GET;
  streamUri.handler = streamHandler;

  esp_err_t result = httpd_start(&streamHttpd, &config);
  if (result != ESP_OK) {
    Serial.printf("[CAM] Gagal memulai HTTP server: %d\n", result);
    return;
  }

  const esp_err_t pingResult = httpd_register_uri_handler(streamHttpd, &pingUri);
  const esp_err_t streamResult = httpd_register_uri_handler(streamHttpd, &streamUri);

  Serial.printf("[CAM] Registrasi ping: %d\n", pingResult);
  Serial.printf("[CAM] Registrasi stream: %d\n", streamResult);
  Serial.println("[CAM] HTTP Server port 81 aktif");
}

// =============================================================
// 9. CAMERA INITIALIZATION
// =============================================================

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
    config.frame_size = FRAMESIZE_QVGA;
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
  if (err != ESP_OK) {
    Serial.printf("[CAM] Kamera gagal: 0x%x\n", err);
    return false;
  }

  Serial.println("[CAM] Kamera siap");
  return true;
}

// =============================================================
// 10. WIFI
// =============================================================

bool connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("[WiFi] Menghubungkan");
  const unsigned long startAt = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startAt < 30000UL) {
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

// =============================================================
// 11. POLLING TOGGLE PIR DARI DASHBOARD FLASK
// =============================================================

bool syncPirSetting() {
  if (WiFi.status() != WL_CONNECTED) return false;

  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(2500);
  http.setTimeout(2500);

  if (!http.begin(client, DEVICE_SETTINGS_URL)) {
    Serial.println("[PIR] Gagal membuka endpoint pengaturan perangkat");
    return false;
  }

  http.addHeader("X-API-Key", API_KEY);
  const int code = http.GET();
  String body;
  if (code > 0) body = http.getString();
  http.end();

  if (code != 200) {
    Serial.printf("[PIR] Gagal mengambil status toggle: HTTP %d\n", code);
    return false;
  }

  const int keyPos = body.indexOf("\"pir_enabled\"");
  if (keyPos < 0) {
    Serial.println("[PIR] Respons Flask tidak memiliki pir_enabled");
    return false;
  }

  const int colonPos = body.indexOf(':', keyPos);
  if (colonPos < 0) return false;

  String value = body.substring(colonPos + 1);
  value.trim();
  const bool newEnabled = value.startsWith("true");

  lastSettingsSuccessAt = millis();

  if (newEnabled != pirEnabledRemote) {
    pirEnabledRemote = newEnabled;
    previousPirState = digitalRead(PIR_PIN);
    pendingPirTrigger = false;

    if (!pirEnabledRemote) {
      setRelay(false);
      Serial.println("[PIR] SENSOR DINONAKTIFKAN dari dashboard");
    } else {
      Serial.println("[PIR] SENSOR DIAKTIFKAN dari dashboard");
    }
  }

  return true;
}

// =============================================================
// 12. PIR TRIGGER KE FLASK
// =============================================================

bool sendPirTrigger() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[PIR] Wi-Fi terputus; trigger tetap antre");
    return false;
  }

  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(4000);
  http.setTimeout(5000);

  if (!http.begin(client, TRIGGER_URL)) {
    Serial.println("[PIR] Gagal membuka URL Flask");
    return false;
  }

  http.addHeader("X-API-Key", API_KEY);
  const int code = http.POST("");

  Serial.printf("[PIR] HTTP Response: %d\n", code);
  if (code > 0) {
    const String body = http.getString();
    if (body.length()) Serial.println(body);
  }
  http.end();

  if (code == 202) {
    Serial.println("[PIR] Trigger diterima Flask");
    return true;
  }

  Serial.println("[PIR] Trigger belum diterima; akan dicoba ulang");
  return false;
}

// =============================================================
// 13. SETUP
// =============================================================

void setup() {
  Serial.begin(115200);
  delay(1000);

  Serial.println();
  Serial.println("====================================================");
  Serial.println(" PEMANTAU RUANGAN - PIR + RELAY + YOLO (FLASK)");
  Serial.println(" YOLO BERJALAN DI LAPTOP, BUKAN DI ESP32-CAM");
  Serial.println("====================================================");

  // Set latch relay ke OFF sebelum output diaktifkan.
  const uint8_t relayOffLevel = RELAY_ACTIVE_LOW ? HIGH : LOW;
  digitalWrite(RELAY_PIN, relayOffLevel);
  pinMode(RELAY_PIN, OUTPUT);
  setRelay(false);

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

  Serial.println("[PIR] Pemanasan sensor 30 detik");
  Serial.println("[PIR] Status awal OFF sampai Flask memberikan status toggle");
  Serial.println("[RELAY] GPIO15 siap; relay pulse 1000 ms per trigger PIR");
}

// =============================================================
// 14. LOOP UTAMA
// =============================================================

void loop() {
  const unsigned long now = millis();

  serviceRelay();

  // Wi-Fi reconnect.
  if (WiFi.status() != WL_CONNECTED && now - lastWiFiCheckAt >= 5000UL) {
    lastWiFiCheckAt = now;
    Serial.println("[WiFi] Mencoba reconnect...");
    WiFi.reconnect();
  }

  // Sinkronkan toggle PIR dari dashboard setiap 4 detik.
  if (WiFi.status() == WL_CONNECTED &&
      (lastSettingsPollAt == 0 || now - lastSettingsPollAt >= SETTINGS_POLL_MS)) {
    lastSettingsPollAt = now;
    syncPirSetting();
  }

  // Fail-safe: jika Flask tidak dapat dihubungi selama 15 detik, nonaktifkan PIR lokal.
  if (pirEnabledRemote && lastSettingsSuccessAt > 0 &&
      now - lastSettingsSuccessAt > SETTINGS_STALE_MS) {
    pirEnabledRemote = false;
    pendingPirTrigger = false;
    previousPirState = digitalRead(PIR_PIN);
    setRelay(false);
    Serial.println("[PIR] Fail-safe OFF: status Flask tidak diperbarui");
  }

  const int pirState = digitalRead(PIR_PIN);

  // Pemanasan sensor PIR setelah boot.
  if (!pirArmed) {
    previousPirState = pirState;
    if (static_cast<long>(now - pirReadyAt) >= 0) {
      pirArmed = true;
      previousPirState = digitalRead(PIR_PIN);
      Serial.println("[PIR] Sensor siap");
    }
    delay(30);
    return;
  }

  // Toggle OFF mematikan pemrosesan trigger PIR saja. Stream kamera dan YOLO Flask tetap berjalan.
  if (!pirEnabledRemote) {
    previousPirState = pirState;
    pendingPirTrigger = false;
    delay(30);
    return;
  }

  // Deteksi rising edge PIR: LOW -> HIGH.
  const bool risingEdge = (pirState == HIGH && previousPirState == LOW);
  previousPirState = pirState;

  if (risingEdge && now - lastPirEdgeAt >= PIR_EDGE_GUARD_MS) {
    lastPirEdgeAt = now;
    pendingPirTrigger = true;
    Serial.println("[PIR] AKTIVITAS GERAKAN TERDETEKSI");
    triggerRelayPulse();
  }

  // Kirim trigger pertama segera, kemudian retry jika Flask belum menerima.
  if (pendingPirTrigger &&
      (lastPirPostAt == 0 || now - lastPirPostAt >= PIR_RETRY_MS)) {
    lastPirPostAt = now;
    if (sendPirTrigger()) {
      pendingPirTrigger = false;
    }
  }

  delay(30);
}
