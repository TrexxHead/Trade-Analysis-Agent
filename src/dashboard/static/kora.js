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

  // ---- avatar moods: shown as the glow around Kora's ring (kora.css [data-mood]); a mood set by an event lasts 3.2s
  const MOODS = ['content', 'joy', 'neutral', 'concerned', 'sad'];
  let baseMood = K.mood || 'content', moodT;
  const applyMood = (m) => {
    const av = $('#kora-avatar'); if (!av) return;
    av.dataset.mood = MOODS.includes(m) ? m : 'content';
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
        ft.textContent = d.feed.online ? (({sim: 'Simulated', mt5: 'MT5 terminal', deriv: 'Deriv feed', metaapi: 'MetaApi'}[d.feed.source] || d.feed.source) + (d.feed.fresh ? ` · ${d.feed.fresh}` : '')) : 'Feed offline';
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

  // ---- command palette: every market (ranked server-side, src/dashboard/search.py), pages, strategies.
  //      Ctrl/Cmd+K or "/" focuses it. Typing "XAU" or "gold" puts XAUUSD first. Enter opens the chart.
  const si = $('#search-input'), sr = $('#search-results');
  let sel = 0, hits = [], qseq = 0, qT = null;
  const RKEY = 'kora-recent-markets';
  const recents = () => { try { return JSON.parse(localStorage.getItem(RKEY)) || []; } catch (e) { return []; } };
  (() => { const m = location.pathname.match(/^\/kora\/([A-Z0-9_.]+)/i), c = m ? m[1] : (location.pathname.startsWith('/charts') ? new URLSearchParams(location.search).get('code') : null);
    if (c) { const r = [c.toUpperCase(), ...recents().filter((x) => x !== c.toUpperCase())].slice(0, 12); try { localStorage.setItem(RKEY, JSON.stringify(r)); } catch (e) {} } })();
  const escS = (v) => String(v ?? '').replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch]);
  const drawHits = () => {
    sel = Math.min(sel, Math.max(0, hits.length - 1));
    sr.innerHTML = hits.length ? hits.map((h, i) => `<a href="${escS(h.href)}" class="${i === sel ? 'sel' : ''}" role="option" aria-selected="${i === sel}">
        <b class="mono">${h.fav ? '★ ' : ''}${escS(h.label)}</b><span class="muted">${escS(h.sub)}${h.group ? ' · ' + escS(h.group) : ''}</span>
        <span class="k">${h.kind === 'instrument' ? (h.live ? 'live' : 'no live price') : escS(h.kind_label || h.kind)}</span>
        ${h.alt_href ? `<span class="k2" data-alt="${escS(h.alt_href)}" title="Kora's read of ${escS(h.label)}">Kora</span>` : ''}</a>`).join('')
      : '<div class="empty" style="padding:10px">No match</div>';
    sr.classList.add('open');
    sr.querySelectorAll('[data-alt]').forEach((el) => el.addEventListener('mousedown', (e) => { e.preventDefault(); e.stopPropagation(); location.href = el.dataset.alt; }));
  };
  const localRank = (q) => K.search.filter((x) => (x.label + ' ' + x.sub).toLowerCase().includes(q))
    .sort((a, b) => (b.label.toLowerCase().startsWith(q) - a.label.toLowerCase().startsWith(q)) || a.label.length - b.label.length).slice(0, 8);
  const renderSearch = () => {
    const q = si.value.trim().toLowerCase();
    if (!q) { sr.classList.remove('open'); return; }
    hits = localRank(q); drawHits();                       // instant, from the page; the ranked full list replaces it
    clearTimeout(qT); const my = ++qseq;
    qT = setTimeout(async () => { try { const r = await (await fetch('/api/search?q=' + encodeURIComponent(q) + '&recent=' + encodeURIComponent(recents().join(',')))).json();
      if (my === qseq && si.value.trim().toLowerCase() === q && r.results) { hits = r.results; drawHits(); } } catch (e) { /* offline: keep the local results */ } }, 90);
  };
  if (si) {
    si.setAttribute('role', 'combobox'); si.setAttribute('aria-controls', 'search-results'); sr.setAttribute('role', 'listbox');
    si.placeholder = 'Search markets, pages, strategies…  (Ctrl K)';
    si.addEventListener('input', () => { sel = 0; renderSearch(); });
    si.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') { sel = Math.min(sel + 1, hits.length - 1); drawHits(); e.preventDefault(); }
      if (e.key === 'ArrowUp') { sel = Math.max(sel - 1, 0); drawHits(); e.preventDefault(); }
      if (e.key === 'Enter' && hits[sel]) location.href = e.shiftKey && hits[sel].alt_href ? hits[sel].alt_href : hits[sel].href;
      if (e.key === 'Escape') { si.value = ''; renderSearch(); si.blur(); }
    });
    si.addEventListener('blur', () => setTimeout(() => sr.classList.remove('open'), 150));
    document.addEventListener('keydown', (e) => {
      const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
      if ((e.key === 'k' || e.key === 'K') && (e.ctrlKey || e.metaKey)) { e.preventDefault(); si.focus(); si.select(); return; }
      if (e.key === '/' && !typing) { e.preventDefault(); si.focus(); }
    });
  }

  // ---- go-to keys: press g, then a letter (g t Today, g c Charts ...); "?" shows the list
  const GO = {t: ['/', 'Today'], c: ['/charts', 'Charts'], m: ['/charts/mtf', 'Multi-chart'], s: ['/scanner', 'Scanner'],
    a: ['/markets', 'All markets'], e: ['/calendar', 'Calendar'], k: ['/kora', 'Kora'], p: ['/playbook', 'Playbook'],
    b: ['/strategies', 'Build & test'], r: ['/research', 'Research'], o: ['/positions', 'Positions'], j: ['/journal', 'Journal'],
    g: ['/growth', 'Growth'], d: ['/data', 'Data health'], ',': ['/settings', 'Settings']};
  let goArmed = 0;
  function shortcutSheet() {
    let el = document.getElementById('kbd-sheet');
    if (el) { el.remove(); return; }
    el = document.createElement('div'); el.id = 'kbd-sheet'; el.setAttribute('role', 'dialog'); el.setAttribute('aria-label', 'Keyboard shortcuts');
    const row = (k, l) => `<div class="kbd-r"><span>${l}</span><span>${k}</span></div>`;
    el.innerHTML = `<div class="kbd-box"><div class="kbd-h"><b>Keyboard shortcuts</b><button aria-label="Close" class="kbd-x">×</button></div>
      <div class="kbd-cols"><div><div class="lbl-up">Anywhere</div>${row('<kbd>Ctrl</kbd> <kbd>K</kbd> or <kbd>/</kbd>', 'Find a market, page or strategy')}${row('<kbd>?</kbd>', 'This list')}${row('<kbd>Esc</kbd>', 'Close')}
      <div class="lbl-up" style="margin-top:12px">Chart</div>${row('<kbd>1</kbd>–<kbd>8</kbd>', 'Timeframe M1 to W1')}${row('<kbd>Ctrl</kbd> <kbd>Z</kbd> / <kbd>Y</kbd>', 'Undo / redo a drawing')}${row('<kbd>Del</kbd>', 'Delete the selected drawing')}</div>
      <div><div class="lbl-up">Go to: press <kbd>G</kbd>, then</div>${Object.entries(GO).map(([k, v]) => row(`<kbd>${k.toUpperCase()}</kbd>`, v[1])).join('')}</div></div></div>`;
    el.addEventListener('click', (e) => { if (e.target === el || e.target.closest('.kbd-x')) el.remove(); });
    document.body.appendChild(el);
  }
  document.addEventListener('keydown', (e) => {
    if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Escape') { const el = document.getElementById('kbd-sheet'); if (el) el.remove(); return; }
    if (e.key === '?') { e.preventDefault(); shortcutSheet(); return; }
    if (goArmed && Date.now() - goArmed < 1200) {
      goArmed = 0;
      const to = GO[e.key.toLowerCase()];
      if (to) { e.preventDefault(); location.href = to[0]; }
      return;
    }
    if (e.key === 'g' || e.key === 'G') goArmed = Date.now();
  });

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
