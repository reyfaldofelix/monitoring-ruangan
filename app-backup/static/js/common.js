(() => {
  'use strict';
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content ?? '';

  async function api(path, { method = 'GET', body } = {}) {
    const headers = { 'X-CSRF-Token': csrf };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, {
      method, headers, credentials: 'same-origin',
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (res.status === 401) { location.href = '/login'; throw new Error('Sesi berakhir'); }
    let data = null;
    try { data = await res.json(); } catch { /* respons tanpa isi */ }
    if (!res.ok) throw Object.assign(new Error(data?.error || 'Terjadi kesalahan.'), { status: res.status });
    return data;
  }

  function h(tag, props = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === 'class') node.className = v; else node.setAttribute(k, v);
    }
    node.append(...kids.filter((k) => k !== null && k !== undefined));
    return node;
  }

  /* ---------- baris bukti (dipakai Pantau & Riwayat) ---------- */
  function eventItem(ev, { showDate = false } = {}) {
    const thumb = ev.image_url
      ? h('img', { src: ev.image_url, alt: '', loading: 'lazy', width: '112', height: '63' })
      : h('span', { class: 'thumb-empty' }, ev.status === 'recording' ? 'Merekam' : 'Gagal');
    const state = ev.status === 'recording' ? 'Sedang merekam...' : ev.status === 'failed' ? 'Gagal merekam' : ev.source_label;
    const btn = h('button', { type: 'button', class: 'event', 'data-status': ev.status },
      h('span', { class: 'thumb' }, thumb),
      h('span', { class: 'event-text' },
        h('span', { class: 'event-time' }, showDate ? ev.when : ev.time),
        h('span', { class: 'event-meta' }, state)));
    btn.addEventListener('click', () => openViewer(ev, btn));
    return h('li', { 'data-id': ev.id }, btn);
  }

  /* ---------- dialog detail ---------- */
  const dlg = document.getElementById('viewer');
  let current = null, afterDelete = null, armTimer = null;

  function resetDeleteButton() {
    const del = document.getElementById('viewer-delete');
    del.textContent = 'Hapus bukti'; del.dataset.armed = '';
    clearTimeout(armTimer);
  }

  function openViewer(ev, source) {
    if (!dlg) return;
    current = ev;
    document.getElementById('viewer-title').textContent = ev.source_label;
    document.getElementById('viewer-sub').textContent = `${ev.day_label}, pukul ${ev.time}`;
    const img = document.getElementById('viewer-img');
    const vid = document.getElementById('viewer-video');
    const err = document.getElementById('viewer-error');
    const ok = ev.status === 'done';
    img.hidden = vid.hidden = !ok;
    img.src = ok ? ev.image_url : '';
    vid.src = ok ? ev.video_url : '';
    document.getElementById('viewer-video-cap').textContent = ok && ev.duration ? `Video ${ev.duration} detik` : 'Video';
    document.getElementById('dl-img').href = ok ? `${ev.image_url}?download=1` : '#';
    document.getElementById('dl-vid').href = ok ? `${ev.video_url}?download=1` : '#';
    document.getElementById('dl-img').hidden = document.getElementById('dl-vid').hidden = !ok;
    err.hidden = ok;
    if (!ok) err.textContent = ev.status === 'recording' ? 'Bukti ini masih direkam.' : `Bukti gagal dibuat. ${ev.note || ''}`;
    resetDeleteButton();
    dlg.dataset.returnFocus = '';
    dlg._opener = source;
    dlg.showModal();
  }

  function closeViewer() {
    const vid = document.getElementById('viewer-video');
    vid.pause(); vid.removeAttribute('src'); vid.load();
    resetDeleteButton();
    if (dlg.open) dlg.close();
  }

  if (dlg) {
    document.getElementById('viewer-close').addEventListener('click', closeViewer);
    dlg.addEventListener('click', (e) => { if (e.target === dlg) closeViewer(); });
    dlg.addEventListener('cancel', () => { document.getElementById('viewer-video').pause(); });
    document.getElementById('viewer-delete').addEventListener('click', async (e) => {
      const del = e.currentTarget;
      if (del.dataset.armed !== '1') {           // tekan sekali: minta konfirmasi
        del.dataset.armed = '1'; del.textContent = 'Yakin hapus? Tekan lagi';
        armTimer = setTimeout(resetDeleteButton, 4000);
        return;
      }
      try {
        await api(`/api/events/${current.id}`, { method: 'DELETE' });
        const deleted = current;
        closeViewer();
        if (afterDelete) afterDelete(deleted);
      } catch (err) {
        const box = document.getElementById('viewer-error');
        box.hidden = false; box.textContent = err.message; resetDeleteButton();
      }
    });
  }

  window.App = { api, h, eventItem, onDelete: (fn) => { afterDelete = fn; } };
})();
