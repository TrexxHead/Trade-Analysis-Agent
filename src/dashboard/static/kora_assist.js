/* Kora on the chart: avatar button -> panel with plan toggle, chat, "box an area",
   concept lessons, and annotations drawn straight onto the chart. */
(function () {
  const K = window.KORA;
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
  const AVATAR = `<svg viewBox="0 0 48 48" aria-hidden="true"><defs><clipPath id="kac"><circle cx="24" cy="24" r="23"/></clipPath></defs>
    <circle cx="24" cy="24" r="23" fill="#1c4a44"/><g clip-path="url(#kac)"><path d="M14 48 Q24 38 34 48 Z" fill="#5c8a1e"/>
    <circle cx="24" cy="26.5" r="11.5" fill="#8d5a3b"/><circle cx="13" cy="18.5" r="5" fill="#241a12"/><circle cx="18" cy="13.5" r="5.5" fill="#241a12"/>
    <circle cx="24" cy="11.5" r="6" fill="#241a12"/><circle cx="30" cy="13.5" r="5.5" fill="#241a12"/><circle cx="35" cy="18.5" r="5" fill="#241a12"/>
    <path d="M12.5 26 Q12 14.5 24 14 Q36 14.5 35.5 26 Q33 19.5 24 19.5 Q15 19.5 12.5 26 Z" fill="#241a12"/>
    <ellipse cx="19.6" cy="25.5" rx="2.1" ry="2.5" fill="#fff"/><ellipse cx="28.4" cy="25.5" rx="2.1" ry="2.5" fill="#fff"/>
    <circle cx="19.9" cy="25.8" r="1.15" fill="#1d130c"/><circle cx="28.7" cy="25.8" r="1.15" fill="#1d130c"/>
    <path d="M18.5 31.5 Q24 35 29.5 31.5" stroke="#4a2418" stroke-width="1.5" fill="none" stroke-linecap="round"/></g></svg>`;

  // annotations Kora draws (boxes / lines / labels by time & price)
  class KoraLayer {
    constructor() { this.items = []; }
    over(x, api) {
      const ch = api.chart;
      for (const a of this.items) {
        const x1 = ch.idxToX(ch.timeToIdx(a.t1)), x2 = a.t2 ? ch.idxToX(ch.timeToIdx(a.t2)) : x1, col = a.color || '#5ac8fa';
        x.save(); x.strokeStyle = col; x.fillStyle = col; x.lineWidth = 1.6; x.font = '600 10.5px -apple-system,Inter,sans-serif';
        if (a.type === 'box') { const y1 = api.Y(a.p1), y2 = api.Y(a.p2);
          x.globalAlpha = 0.13; x.fillRect(x1, Math.min(y1, y2), Math.max(3, x2 - x1), Math.abs(y2 - y1)); x.globalAlpha = 1; x.setLineDash([5, 3]); x.strokeRect(x1, Math.min(y1, y2), Math.max(3, x2 - x1), Math.abs(y2 - y1)); x.setLineDash([]);
          if (a.text) this.tag(x, a.text, x1 + 4, Math.min(y1, y2) - 6, col); }
        else if (a.type === 'line') { const y = api.Y(a.p1); x.setLineDash([6, 3]); x.beginPath(); x.moveTo(x1, y); x.lineTo(Math.max(x2, x1 + 30), y); x.stroke(); x.setLineDash([]);
          if (a.text) this.tag(x, a.text, Math.max(x2, x1 + 30) + 4, y + 3, col); }
        else if (a.type === 'label') { const y = api.Y(a.p1); x.beginPath(); x.arc(x1, y, 4, 0, Math.PI * 2); x.fill(); if (a.text) this.tag(x, a.text, x1 + 7, y + 3, col); }
        x.restore();
      }
    }
    tag(x, t, px, py, col) { const w = x.measureText(t).width + 10; x.fillStyle = 'rgba(12,14,13,.9)'; x.beginPath(); x.roundRect(px - 2, py - 11, w, 16, 5); x.fill();
      x.strokeStyle = col; x.lineWidth = 1; x.stroke(); x.fillStyle = col; x.fillText(t, px + 3, py + 1); }
  }

  K.KoraAssist = function (chart, opts) {
    const host = opts.host, layer = new KoraLayer(); chart.addLayer(layer);
    let history = [], open = false;
    const btn = document.createElement('button'); btn.className = 'kora-fab'; btn.title = 'Ask Kora'; btn.innerHTML = AVATAR + '<span class="kfab-dot"></span>';
    const panel = document.createElement('div'); panel.className = 'kora-panel'; panel.style.display = 'none';
    panel.innerHTML = `
      <div class="kp-head"><span class="kp-av">${AVATAR}</span><div><b>Kora</b><div class="note">Analyst & tutor · ${esc(opts.code)} ${esc(opts.tf)}</div></div>
        <button class="kp-x" aria-label="Close">×</button></div>
      <div class="kp-row"><label class="kp-switch"><input type="checkbox" id="kp-plan" ${chart.show.kora ? 'checked' : ''}> Show my plan on the chart</label>
        <button class="obtn" id="kp-clear" style="padding:3px 10px;margin-left:auto">Clear marks</button></div>
      <div class="kp-msgs" id="kp-msgs"></div>
      <div class="kp-chips" id="kp-chips"></div>
      <div class="kp-input"><button class="obtn" id="kp-box" title="Draw a box on the chart and Kora explains that area"><i data-lucide="scan-search"></i></button>
        <input class="field" id="kp-q" placeholder="Ask about this chart, or a concept…"><button class="btn-pri" id="kp-send">Ask</button></div>`;
    host.appendChild(btn); host.appendChild(panel);
    const $ = (s) => panel.querySelector(s), msgs = $('#kp-msgs');
    const add = (role, html) => { const d = document.createElement('div'); d.className = 'kp-msg ' + role; d.innerHTML = html; msgs.appendChild(d); msgs.scrollTop = msgs.scrollHeight; return d; };
    const chips = (list) => { $('#kp-chips').innerHTML = list.map((t) => `<button class="fchip">${esc(t)}</button>`).join(''); $('#kp-chips').querySelectorAll('button').forEach((b) => b.onclick = () => ask(b.textContent)); };
    async function ask(q, region) {
      if (!q && !region) return;
      add('me', region ? 'What happened in this area?' + (q ? ' ' + esc(q) : '') : esc(q));
      const wait = add('kora', '<span class="kp-typing"><i></i><i></i><i></i></span>');
      history.push({ role: 'user', text: region ? `[boxed area] ${q || ''}` : q });
      try {
        const r = await K.post('/api/kora/ask', { code: opts.code, tf: opts.tf, question: q || '', region, history: history.slice(-8) });
        wait.innerHTML = esc(r.text || 'No answer.').replace(/\n/g, '<br>') + (r.llm ? '' : '');
        history.push({ role: 'kora', text: r.text });
        layer.items = r.annotations || []; if (r.plan) { chart.show.kora = true; $('#kp-plan').checked = true; }
        chart.req(); chips(r.followups || []);
      } catch (e) { wait.textContent = 'I could not answer just now.'; }
    }
    $('#kp-send').onclick = () => { const q = $('#kp-q').value.trim(); $('#kp-q').value = ''; ask(q); };
    $('#kp-q').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#kp-send').click(); });
    $('#kp-box').onclick = () => {
      K.toast('Click two corners of the area on the chart (Esc to cancel)');
      panel.style.display = 'none';   // step aside so the whole chart can be boxed
      chart.askBox((box) => { panel.style.display = 'flex'; const q = $('#kp-q').value.trim(); $('#kp-q').value = ''; ask(q, box); });
      const back = (e) => { if (e.key === 'Escape') { panel.style.display = 'flex'; document.removeEventListener('keydown', back); } };
      document.addEventListener('keydown', back);
    };
    $('#kp-clear').onclick = () => { layer.items = []; chart.askRect = null; chart.req(); };
    $('#kp-plan').onchange = (e) => { chart.show.kora = e.target.checked; chart.req(); try { localStorage.setItem('kora-show-plan', e.target.checked ? '1' : '0'); } catch (err) {} };
    $('.kp-x').onclick = () => toggle(false);
    btn.onclick = () => toggle(!open);
    function toggle(v) {
      open = v; panel.style.display = v ? 'flex' : 'none'; btn.classList.toggle('on', v);
      if (v && !msgs.children.length) {
        add('kora', `Hi - I'm looking at ${esc(opts.code)} on ${esc(opts.tf)} with you. Ask me anything about it, have me teach a concept (I'll point to real examples on this chart), or press <b>⌗</b> and box an area and I'll explain what happened there.`);
        chips(["What's your read on this chart?", "What's your plan?", 'Teach me fair value gaps', 'Where is the liquidity?', 'Teach me order blocks', 'Mark the key levels']);
      }
      if (v) setTimeout(() => $('#kp-q').focus(), 50);
      if (window.lucide) lucide.createIcons();
    }
    try { const sp = localStorage.getItem('kora-show-plan'); if (sp != null) chart.show.kora = sp === '1'; } catch (e) {}
    return { ask, toggle, layer };
  };
})();
