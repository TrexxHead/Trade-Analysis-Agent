/* Kora Terminal client runtime: icons, clock, live polling, search, avatar
   moods, toasts, decision toggles, and the canvas candlestick renderer. */
(function () {
  const K = (window.KORA = window.KORA || {});
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const COLORS = { g: '#9bd35a', r: '#ff6b61', a: '#ffc34d', b: '#5ac8fa', m: 'rgba(235,235,245,.55)' };
  K.$ = $; K.$$ = $$; K.COLORS = COLORS;

  K.icons = () => window.lucide && window.lucide.createIcons();
  K.icons();

  // ---- phone menu (sidebar as a drawer)
  const sb = $('.sidebar'), scrim = $('#scrim');
  const menu = (on) => { if (sb) sb.classList.toggle('open', on); if (scrim) scrim.classList.toggle('open', on); };
  ['#menu-btn', '#tab-more'].forEach((s) => { const b = $(s); if (b) b.onclick = () => menu(!sb.classList.contains('open')); });
  if (scrim) scrim.onclick = () => menu(false);

  // ---- clock
  const clock = $('#clock');
  const tickClock = () => clock && (clock.textContent = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' }));
  tickClock(); setInterval(tickClock, 1000);

  // ---- toast
  let toastT;
  K.toast = (msg) => {
    const t = $('#toast'); if (!t) return;
    t.textContent = msg; t.classList.remove('on'); void t.offsetWidth; t.classList.add('on');
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('on'), 2600);
  };

  // ---- avatar moods (mouth path + eyebrow offset), overrides last 3.2s
  const MOODS = {   // mouth shapes in the 200-unit avatar space; b = brow lift
    content: { d: 'M88 137 Q100 149 112 137 Q100 142 88 137 Z', b: '0px' },
    joy: { d: 'M85 135 Q100 156 115 135 Q100 140 85 135 Z', b: '-4px' },
    neutral: { d: 'M90 140 Q100 143 110 140 Q100 141.6 90 140 Z', b: '0px' },
    concerned: { d: 'M90 142 Q100 137.5 110 142 Q100 139.8 90 142 Z', b: '3px' },
    sad: { d: 'M89 144 Q100 136 111 144 Q100 139.5 89 144 Z', b: '4px' },
  };
  let baseMood = K.mood || 'content', moodT;
  const applyMood = (m) => {
    const av = $('#kora-avatar'); if (!av) return;
    const s = MOODS[m] || MOODS.content;
    const mouth = $('.av-mouth', av), brows = $('.av-brows', av);
    mouth.setAttribute('d', s.d);
    brows.style.transform = `translateY(${s.b})`;
    av.classList.toggle('joy', m === 'joy');
  };
  K.setMood = (m) => { applyMood(m); clearTimeout(moodT); moodT = setTimeout(() => applyMood(baseMood), 3200); };
  applyMood(baseMood);

  // ---- JSON POST helper
  K.post = async (url, body) => {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    return r.json();
  };

  // ---- live polling: every element with data-live="key" is refreshed
  K.quotes = {};
  K.onLive = [];
  async function poll() {
    if (document.hidden) return;   // no polling while the tab is in the background
    try {
      const r = await fetch('/api/live', { cache: 'no-store' });
      if (!r.ok) return;
      const d = await r.json();
      for (const el of $$('[data-live]')) {
        const v = d.values[el.dataset.live];
        if (!v) continue;
        if (el.textContent !== v[0]) el.textContent = v[0];
        if (v[1]) { el.classList.remove('c-g', 'c-r', 'c-a'); el.classList.add('c-' + v[1]); }
      }
      K.quotes = d.quotes || {};
      const badge = $('[data-live-count="positions"]'); if (badge) badge.textContent = d.positions;
      // feed + agent chips
      const fc = $('#feed-chip'), ft = $('#feed-chip-text');
      if (fc && ft) {
        fc.className = 'chipx ' + (d.feed.online ? 'g' : 'm');
        fc.querySelector('.dot').className = 'dot ' + (d.feed.online ? 'bg-g pulse' : 'bg-m');
        ft.textContent = d.feed.online ? (({sim: 'Simulated', mt5: 'MT5 terminal', deriv: 'Deriv feed', metaapi: 'MetaApi'}[d.feed.source] || d.feed.source) + (d.feed.latency ? ` · ${Math.round(d.feed.latency)} ms` : '')) : 'Feed offline';
      }
      const ac = $('#agent-chip'), at = $('#agent-chip-text');
      if (ac && at) {
        ac.className = 'chipx ' + ({ RUNNING: 'g', PAUSED: 'a', STOPPED: 'r' }[d.feed.state] || 'm');
        at.textContent = 'Kora · ' + d.feed.state.charAt(0) + d.feed.state.slice(1).toLowerCase();
      }
      if (d.mood !== baseMood) { baseMood = d.mood; applyMood(baseMood); }
      // new Kora decisions -> bell count, joy on fresh high-confidence setups
      if (d.last_decision && d.last_decision.id > K.lastDecisionId) {
        const ld = d.last_decision;
        const n = $('#bell-n');
        if (n) { n.textContent = Number(n.textContent || 0) + 1; n.style.display = 'block'; }
        if (ld.tone === 'g') { K.setMood('joy'); K.toast(ld.action); }
        K.lastDecisionId = ld.id;
      }
      K.onLive.forEach((fn) => fn(d));
      const fw = document.getElementById('feed-warn');
      if (fw) {   // show / clear the frozen-prices warning without a reload
        const f = d.feed, span = fw.querySelector('span');
        const msg = !f.online ? 'Prices are frozen: the Kora service has stopped (PC asleep, or its window was closed). Start it again with  py -3.13 scripts/run_kora.py'
          : f.feed_ok === false ? `Prices are frozen: the data feed is failing (${(f.feed_error || 'unknown error').slice(0, 140)}). Check MT5 is open and logged in.`
          : f.broker_connected === false ? "Prices are frozen: MT5 isn't connected to the broker. In MT5: File → Login to Trade Account." : '';
        fw.style.display = msg ? '' : 'none';
        if (msg) span.textContent = msg;
      }
      K.setOffline(false);
    } catch (e) { K.setOffline(true); /* offline - keep last values, but say so */ }
  }
  // Browser / connection offline: the page keeps the last values it saw and says they are old.
  K.setOffline = function (off) {
    if (off === K._offline) return;
    K._offline = off;
    document.documentElement.classList.toggle('is-offline', off);
    let b = document.getElementById('offline-note');
    if (off && !b) {
      b = document.createElement('div');
      b.id = 'offline-note'; b.className = 'offline-note'; b.setAttribute('role', 'status');
      b.textContent = 'You are offline. Numbers on this page are the last ones received and are not updating.';
      document.body.appendChild(b);
    }
    if (b) b.style.display = off ? '' : 'none';
    const ft = document.getElementById('feed-chip-text');
    if (off && ft) ft.textContent = 'Offline · last values';
  };
  window.addEventListener('offline', () => K.setOffline(true));
  window.addEventListener('online', () => { K.setOffline(false); poll(); });
  if (navigator.onLine === false) setTimeout(() => K.setOffline(true), 0);
  setInterval(poll, 2000);
  setTimeout(poll, 300);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

  // ---- snappy navigation: prefetch a page when you hover its link, show a progress bar on click
  const pre = new Set();
  const prefetch = (a) => { const u = a.getAttribute('href'); if (!u || !u.startsWith('/') || u.startsWith('/api') || pre.has(u) || a.target) return;
    pre.add(u); const l = document.createElement('link'); l.rel = 'prefetch'; l.href = u; document.head.appendChild(l); };
  document.addEventListener('mouseover', (e) => { const a = e.target.closest && e.target.closest('a[href]'); if (a) prefetch(a); }, { passive: true });
  document.addEventListener('touchstart', (e) => { const a = e.target.closest && e.target.closest('a[href]'); if (a) prefetch(a); }, { passive: true });
  const bar = document.createElement('div'); bar.className = 'navbar-progress'; document.body.appendChild(bar);
  document.addEventListener('click', (e) => { const a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.ctrlKey || e.metaKey || a.target || !a.getAttribute('href').startsWith('/') || a.getAttribute('href').startsWith('/api')) return;
    bar.classList.add('go'); });
  window.addEventListener('pageshow', () => bar.classList.remove('go'));

  // ---- search (instruments + pages), keyboard navigable, "/" focuses
  const si = $('#search-input'), sr = $('#search-results');
  let sel = 0, hits = [];
  const renderSearch = () => {
    const q = si.value.trim().toLowerCase();
    if (!q) { sr.classList.remove('open'); return; }
    hits = K.search.filter((x) => (x.label + ' ' + x.sub).toLowerCase().includes(q)).slice(0, 8);
    sel = Math.min(sel, Math.max(0, hits.length - 1));
    sr.innerHTML = hits.length ? hits.map((h, i) => `<a href="${h.href}" class="${i === sel ? 'sel' : ''}"><b class="mono">${h.label}</b><span class="muted">${h.sub}</span><span class="k">${h.kind}</span></a>`).join('')
      : '<div class="empty" style="padding:10px">No match</div>';
    sr.classList.add('open');
  };
  if (si) {
    si.addEventListener('input', () => { sel = 0; renderSearch(); });
    si.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') { sel = Math.min(sel + 1, hits.length - 1); renderSearch(); e.preventDefault(); }
      if (e.key === 'ArrowUp') { sel = Math.max(sel - 1, 0); renderSearch(); e.preventDefault(); }
      if (e.key === 'Enter' && hits[sel]) location.href = hits[sel].href;
      if (e.key === 'Escape') { si.value = ''; renderSearch(); si.blur(); }
    });
    si.addEventListener('blur', () => setTimeout(() => sr.classList.remove('open'), 150));
    document.addEventListener('keydown', (e) => { if (e.key === '/' && document.activeElement.tagName !== 'INPUT' && document.activeElement.tagName !== 'TEXTAREA') { e.preventDefault(); si.focus(); } });
  }

  // ---- expandable rows (decision log, positions)
  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-toggle]');
    if (!t) return;
    e.preventDefault();
    const box = t.closest(t.dataset.toggle);
    if (!box) return;
    box.classList.toggle('open');
    const chev = t.querySelector('.chev'); if (chev) chev.textContent = box.classList.contains('open') ? '▾' : '▸';
  });

  // ---- local time rendering for ISO timestamps
  for (const el of $$('[data-localtime]')) {
    const d = new Date(el.dataset.localtime);
    const fmt = el.dataset.fmt || 'time';
    el.textContent = fmt === 'datetime' ? d.toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
      : fmt === 'date' ? d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
      : d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  }
  // ---- live countdowns ("in 2h 08m")
  const tickCountdowns = () => {
    for (const el of $$('[data-countdown]')) {
      const ms = new Date(el.dataset.countdown) - Date.now();
      if (ms <= 0) { el.textContent = ms > -3600e3 ? 'just released' : ''; continue; }
      const m = Math.round(ms / 60000);
      el.textContent = m >= 1440 ? '' : `in ${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`;
    }
  };
  tickCountdowns(); setInterval(tickCountdowns, 15000);

  // =================================================================== chart
  K.fm = (n, d) => Number(n).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });


  // ---- feedback (K05): any element with data-fb="kind" (+ data-fb-id / -code / -signal) gets a small button.
  //      Two clicks: open, pick a category (saved straight away). The note is optional and can be typed first.
  const FB_CATS = [['helpful', 'Helpful'], ['unclear', 'Unclear'], ['incorrect', 'Incorrect'], ['missed_setup', 'Missed setup'], ['disagree', 'Disagree']];
  let fbPop = null;
  const fbClose = () => { if (fbPop) { fbPop.remove(); fbPop = null; } };
  K.feedback = (anchor, ctx) => {
    fbClose();
    const pop = document.createElement('div');
    pop.className = 'fb-pop';
    pop.innerHTML = `<div class="fb-h">Feedback on this ${ctx.kind === 'general' ? 'page' : ctx.kind}</div>
      <div class="fb-cats">${FB_CATS.map(([k, l]) => `<button class="fb-cat" data-cat="${k}">${l}</button>`).join('')}</div>
      <textarea class="field fb-note" rows="2" maxlength="2000" placeholder="Optional: what should Kora know? (type first, then pick)"></textarea>`;
    document.body.appendChild(pop);
    const r = anchor.getBoundingClientRect();
    const w = Math.min(320, window.innerWidth - 16);
    pop.style.width = w + 'px';
    pop.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left)) + 'px';
    const below = r.bottom + 6 + 170 < window.innerHeight;
    pop.style.top = (below ? r.bottom + 6 : Math.max(8, r.top - 176)) + 'px';
    fbPop = pop;
    const cid = 'fb_' + Array.from(crypto.getRandomValues(new Uint8Array(6))).map((b) => b.toString(16).padStart(2, '0')).join('');
    $$('.fb-cat', pop).forEach((b) => b.onclick = async () => {
      b.disabled = true;
      try {
        const res = await K.post('/api/feedback', { capture_id: cid, category: b.dataset.cat, note: $('.fb-note', pop).value,
          target_kind: ctx.kind, target_id: ctx.id || null, code: ctx.code || null, signal_id: ctx.signal || null, page: location.pathname });
        K.toast(res.ok ? `Thanks - logged as ${b.textContent.toLowerCase()} (${res.capture_id})` : (res.message || 'Could not save'));
        if (res.ok) { fbClose(); anchor.classList.add('done'); }
      } catch (e) { K.toast('Could not save - try again'); b.disabled = false; }
    });
  };
  K.fbInit = (root = document) => {
    for (const el of $$('[data-fb]', root)) {
      if (el.dataset.fbReady) continue;
      el.dataset.fbReady = '1';
      const btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'fb-btn'; btn.title = 'Give Kora feedback on this'; btn.setAttribute('aria-label', 'Feedback');
      btn.innerHTML = '<i data-lucide="message-square-more"></i>';
      btn.onclick = (e) => { e.preventDefault(); e.stopPropagation();
        K.feedback(btn, { kind: el.dataset.fb, id: el.dataset.fbId, code: el.dataset.fbCode, signal: el.dataset.fbSignal }); };
      el.appendChild(btn);
    }
    K.icons();
  };
  document.addEventListener('click', (e) => { if (fbPop && !fbPop.contains(e.target) && !e.target.closest('.fb-btn')) fbClose(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') fbClose(); });
  K.fbInit();

  // tiny inline candle sparkline (journal thumbnails) from <svg data-candles='[...]'>
  for (const svg of $$('svg[data-candles]')) {
    const cs = JSON.parse(svg.dataset.candles || '[]'); if (!cs.length) continue;
    const W = 300, H = 74; let mn = Infinity, mx = -Infinity;
    cs.forEach((k) => { mn = Math.min(mn, k.low); mx = Math.max(mx, k.high); });
    const Y = (v) => 4 + (H - 8) * (1 - (v - mn) / ((mx - mn) || 1)), cw = W / cs.length;
    const o = parseInt(svg.dataset.openIdx || '-1'), cl = parseInt(svg.dataset.closeIdx || '-1');
    let html = '';
    if (o >= 0 && cl >= o) html += `<rect x="${o * cw}" y="0" width="${(cl - o + 1) * cw}" height="${H}" fill="rgba(41,171,226,.09)"/>`;
    cs.forEach((k, i) => {
      const col = k.close >= k.open ? '#9bd35a' : '#ff6b61', cx = i * cw + cw / 2;
      html += `<line x1="${cx}" x2="${cx}" y1="${Y(k.high)}" y2="${Y(k.low)}" stroke="${col}" stroke-width=".8"/>`;
      const y1 = Y(Math.max(k.open, k.close)), y2 = Y(Math.min(k.open, k.close));
      html += `<rect x="${cx - cw * 0.32}" y="${y1}" width="${Math.max(1, cw * 0.64)}" height="${Math.max(0.8, y2 - y1)}" fill="${col}"/>`;
    });
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('preserveAspectRatio', 'none'); svg.innerHTML = html;
  }
})();
