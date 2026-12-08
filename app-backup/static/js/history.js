(() => {
  'use strict';
  const { api, h, eventItem, onDelete } = window.App;
  const $ = (id) => document.getElementById(id);
  const timeline = $('timeline'), more = $('more'), empty = $('empty'), total = $('total');
  const state = { next: null, loading: false };

  function query(extra = {}) {
    const p = new URLSearchParams({ limit: '20' });
    if ($('f-day').value) p.set('day', $('f-day').value);
    if ($('f-source').value) p.set('source', $('f-source').value);
    for (const [k, v] of Object.entries(extra)) if (v) p.set(k, v);
    return `/api/events?${p}`;
  }

  function groupFor(ev) {
    let group = timeline.querySelector(`section[data-day="${ev.day}"]`);
    if (!group) {
      group = h('section', { class: 'day-group', 'data-day': ev.day },
        h('h2', { class: 'day-title' }, ev.day_label), h('ul', { class: 'event-list rail' }));
      timeline.append(group);
    }
    return group.querySelector('ul');
  }

  async function load(reset) {
    if (state.loading) return;
    state.loading = true; more.disabled = true;
    try {
      if (reset) { timeline.replaceChildren(); state.next = null; }
      const data = await api(query({ before_id: reset ? '' : state.next }));
      data.events.forEach((ev) => groupFor(ev).append(eventItem(ev)));
      state.next = data.next_before_id;
      total.textContent = `${data.total} bukti`;
      empty.hidden = timeline.children.length > 0;
      more.hidden = !state.next;
    } catch (err) {
      total.textContent = err.message;
    } finally { state.loading = false; more.disabled = false; }
  }

  onDelete((ev) => {
    const item = timeline.querySelector(`li[data-id="${ev.id}"]`);
    const group = item?.closest('section');
    item?.remove();
    if (group && !group.querySelector('li')) group.remove();
    empty.hidden = timeline.children.length > 0;
  });

  $('filters').addEventListener('submit', (e) => e.preventDefault());
  $('f-day').addEventListener('change', () => load(true));
  $('f-source').addEventListener('change', () => load(true));
  $('f-reset').addEventListener('click', () => { $('f-day').value = ''; $('f-source').value = ''; load(true); });
  more.addEventListener('click', () => load(false));
  load(true);
})();
