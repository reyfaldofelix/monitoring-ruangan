(() => {
  'use strict';
  const { api, eventItem, onDelete } = window.App;
  const $ = (id) => document.getElementById(id);
  const live = $('live'), pill = $('live-pill'), note = $('offline-note');
  const btn = $('capture-btn'), hint = $('hint');
  const pirToggle = $('pir-toggle');
  const yoloStatus = $('yolo-status');
  const cameraHealth = $('camera-health');
  const telegramStatus = $('telegram-status');
  const clip = Number(btn.closest('.dash').dataset.clip) || 5;

  let online = null, recording = false, lastEventId = -1, timer = null, retry = null;

  function connectStream() {
    clearTimeout(retry);
    live.src = `/stream?t=${Date.now()}`;
  }
  live.addEventListener('error', () => {
    clearTimeout(retry);
    retry = setTimeout(connectStream, 3000);
  });

  function setPill(state, text) {
    pill.dataset.state = state;
    pill.textContent = text;
  }

  async function loadLatest() {
    const data = await api('/api/events?limit=5');
    const list = $('latest');
    list.replaceChildren(...data.events.map((ev) => eventItem(ev, { showDate: true })));
    $('latest-empty').hidden = data.events.length > 0;
  }

  function renderYolo(s) {
    if (!s.yolo_enabled || !s.yolo_ready) {
      yoloStatus.textContent = `YOLO belum siap: ${s.yolo_error || 'periksa model dan dependensi'}. Perekaman YOLO belum tersedia.`;
      yoloStatus.dataset.state = 'error';
      return;
    }

    if (s.yolo_person_detected) {
      yoloStatus.textContent = `YOLO: MANUSIA TERDETEKSI · Confidence ${(s.yolo_confidence * 100).toFixed(1)}% · ${s.yolo_auto_capture ? 'perekaman otomatis aktif.' : 'klasifikasi saja.'}`;
      yoloStatus.dataset.state = 'active';
    } else {
      yoloStatus.textContent = s.yolo_auto_capture
        ? 'YOLO siap · menunggu manusia. Deteksi manusia dapat memulai rekaman tanpa bergantung pada PIR.'
        : 'YOLO siap · mode klasifikasi saja; ubah YOLO_AUTO_CAPTURE=true untuk perekaman otomatis.';
      yoloStatus.dataset.state = 'muted';
    }
  }

  function render(s) {
    if (s.camera_online !== online) {
      if (s.camera_online) connectStream();
      online = s.camera_online;
    }
    setPill(online ? 'live' : 'offline', online ? 'Langsung' : 'Terputus');
    note.hidden = online;
    $('today-count').textContent = s.today_count;

    pirToggle.checked = Boolean(s.pir_enabled);
    pirToggle.disabled = false;
    renderYolo(s);

    cameraHealth.textContent = s.camera_obstructed
      ? 'PERINGATAN: gambar kamera diduga tertutup/terhalang. Periksa lensa dan pencahayaan.'
      : (s.camera_online ? 'Kondisi kamera: gambar diterima.' : 'Kondisi kamera: kamera offline.');
    cameraHealth.dataset.state = s.camera_obstructed ? 'error' : (s.camera_online ? 'ok' : 'muted');

    telegramStatus.textContent = s.telegram_configured
      ? 'Notifikasi Telegram: terkonfigurasi.'
      : 'Notifikasi Telegram belum dikonfigurasi. Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di .env.';
    telegramStatus.dataset.state = s.telegram_configured ? 'ok' : 'muted';

    const wasRecording = recording;
    recording = s.recording;
    btn.disabled = recording || !online;
    btn.textContent = recording ? `Sedang merekam ${clip} detik...` : 'Ambil bukti sekarang';
    if (recording) hint.textContent = 'Kamera sedang menyimpan bukti dari pemicu PIR, YOLO, atau manual.';
    else if (wasRecording) hint.textContent = 'Proses perekaman selesai. Periksa bukti terbaru.';
    else hint.textContent = s.pir_enabled
      ? 'Sensor PIR aktif. YOLO juga berjalan independen untuk mendeteksi manusia.'
      : 'Sensor PIR nonaktif. YOLO tetap berjalan independen dan dapat merekam manusia.';

    if (s.last_event_id !== lastEventId || (wasRecording && !recording)) {
      lastEventId = s.last_event_id;
      loadLatest().catch(() => {});
    }
  }

  async function poll() {
    clearTimeout(timer);
    let delay = 2500;
    try {
      const s = await api('/api/status');
      render(s);
      if (s.recording) delay = 1000;
    } catch {
      setPill('offline', 'Server tidak merespons');
    }
    timer = setTimeout(poll, delay);
  }

  btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      await api('/api/capture', { method: 'POST' });
      hint.textContent = 'Merekam bukti manual...';
      poll();
    } catch (err) {
      hint.textContent = err.message;
      btn.disabled = false;
    }
  });

  pirToggle.addEventListener('change', async () => {
    const wanted = pirToggle.checked;
    pirToggle.disabled = true;
    try {
      await api('/api/settings/pir', { method: 'POST', body: { enabled: wanted } });
      hint.textContent = wanted
        ? 'Sensor PIR diaktifkan. ESP32-CAM akan mengambil status terbaru dari Flask.'
        : 'Sensor PIR dinonaktifkan. YOLO tetap aktif dan tetap dapat merekam manusia.';
      poll();
    } catch (err) {
      pirToggle.checked = !wanted;
      hint.textContent = err.message;
    } finally {
      pirToggle.disabled = false;
    }
  });

  onDelete(() => { loadLatest().catch(() => {}); poll(); });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearTimeout(retry);
      live.removeAttribute('src');
      clearTimeout(timer);
    } else {
      online = null;
      poll();
    }
  });

  setPill('connecting', 'Menyambung');
  poll();
})();
