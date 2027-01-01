/* Market DNA panel: renders /api/dna/<code> (src/analyst/dna.py). Descriptive statistics from the market's own
   finished candles; every block shows its sample. Usage: KORA.renderDNA(element, code) */
(function () {
  const K = (window.KORA = window.KORA || {});
  const esc = (x) => String(x ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const hh = (h) => String(h).padStart(2, '0');
  const f = (v, d = 2) => (v == null ? '—' : Number(v).toFixed(d));
  const date = (iso) => (iso ? new Date(iso).toLocaleDateString([], { day: 'numeric', month: 'short', year: '2-digit' }) : '—');

  function ordinal(n) { const s = ['th', 'st', 'nd', 'rd'], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); }

  function rightNow(d) {
    const t = d.daily.today, u = d.used_now, h = d.hour_now;
    if (!t && u == null) return '';
    const bits = [];
    if (u != null) bits.push(`By ${hh(h)}:00 New York a day has usually covered <b>${u}%</b> of its full range.`);
    if (t) {
      bits.push(`Today's range so far is <b>${f(t.range_pct)}%</b>, the <b>${ordinal(t.rank)} percentile</b> of ${t.days} full days (median day ${f(t.median_pct)}%).`);
      if (t.rank >= 80) bits.push('<span class="c-a">It has already moved more than most whole days: late entries have less room left.</span>');
      else if (u != null && u >= 70 && t.rank <= 30) bits.push('<span class="faint">A quiet day so far, late in the usual cycle.</span>');
    }
    return `<div class="dna-now"><i data-lucide="gauge"></i><span>${bits.join(' ')}</span></div>`;
  }

  function heat(hd) {
    const order = [...Array(24).keys()].map((i) => (hd.roll_hour + i) % 24);        // the trading day starts at 17:00 NY
    const vals = hd.heat.flat().filter((v) => v != null), mx = Math.max(...vals, 1e-9), mn = Math.min(...vals, mx);
    const rows = DAYS.map((dn, di) => {
      if (hd.heat[di].every((v) => v == null)) return '';
      return `<div class="dna-hr"><span class="dna-dl">${dn}</span>` + order.map((h) => {
        const v = hd.heat[di][h], n = hd.counts[di][h];
        if (v == null) return '<span class="dna-c e"></span>';
        const a = 0.08 + 0.92 * (v - mn) / ((mx - mn) || 1);
        return `<span class="dna-c" style="--a:${a.toFixed(2)}" title="${dn} ${hh(h)}:00 NY · average bar range ${f(v, 3)}% · ${n} bars"></span>`;
      }).join('') + '</div>';
    }).join('');
    const ticks = order.map((h, i) => `<span>${i % 3 === 0 ? hh(h) : ''}</span>`).join('');
    return `<div class="dna-heat">${rows}<div class="dna-hr ticks"><span class="dna-dl"></span>${ticks}</div></div>`;
  }

  function bars(arr, order, cls, label) {
    const mx = Math.max(...arr.filter((v) => v != null), 1e-9);
    return `<div class="dna-bars ${cls}" role="img" aria-label="${esc(label)}">` + order.map((h) => {
      const v = arr[h];
      return `<span title="${hh(h)}:00 NY · ${v == null ? 'no data' : v + '%'}"><i style="height:${v == null ? 0 : Math.max(2, 100 * v / mx)}%"></i></span>`;
    }).join('') + '</div>';
  }

  function render(el, d) {
    const hd = d.hourly, dd = d.daily;
    if (!d.enough) {
      el.innerHTML = `<div class="empty">${esc(d.notes[0])}</div>`;
      return;
    }
    const order = [...Array(24).keys()].map((i) => (hd.roll_hour + i) % 24);
    const sess = hd.sessions.map((s) => `<div class="dna-sess"><b>${esc(s.name)}</b>
      <div class="dna-meter"><i style="width:${s.share_of_day || 0}%"></i></div>
      <span class="mono">${f(s.avg_range_pct, 2)}%</span><span class="faint">${s.share_of_day ?? '—'}% of the day's range</span></div>`).join('');
    const rp = dd.range_p || {};
    const wk = dd.weekdays.map((w) => `<tr><td>${w.day}</td><td class="mono">${f(w.avg_range_pct)}%</td><td class="mono">${w.up_pct}%</td><td class="faint">${w.n}</td></tr>`).join('');
    const st = dd.streaks.map((s) => `<tr><td>After ${esc(s.after)}</td><td class="mono">${s.same_pct}%</td><td class="faint">${s.ci ? s.ci[0] + '–' + s.ci[1] + '%' : ''}</td><td class="faint">${s.n}</td></tr>`).join('');
    const drift = hd.drift.length ? `<div class="dna-note warn">${hd.drift.map((x) => `${x.day} ${hh(x.hour)}:00 NY averaged ${x.mean_pct > 0 ? '+' : ''}${f(x.mean_pct, 3)}% (t ${x.t}, ${x.n} bars)`).join(' · ')}</div>` : '';
    el.innerHTML = `
      ${rightNow(d)}
      <div class="dna-grid">
        <div class="dna-card wide"><div class="dna-h">When it moves <span class="faint">average hourly range · New York time · trading day starts 17:00</span></div>${heat(hd)}</div>
        <div class="dna-card"><div class="dna-h">Sessions <span class="faint">${hd.sessions[0].days} days</span></div>${sess}</div>
        <div class="dna-card"><div class="dna-h">When the day's high and low form <span class="faint">share of ${hd.days} days</span></div>
          <div class="dna-lbl">High of day</div>${bars(hd.high_hour, order, 'hi', 'Hour the daily high formed')}
          <div class="dna-lbl">Low of day</div>${bars(hd.low_hour, order, 'lo', 'Hour the daily low formed')}
          <div class="dna-ticks">${order.map((h, i) => `<span>${i % 4 === 0 ? hh(h) : ''}</span>`).join('')}</div>
          <div class="faint dna-fine">Even a random market sets more highs and lows near the start and end of a day, so compare hours with each other, not with an even spread.</div></div>
        <div class="dna-card"><div class="dna-h">Daily range <span class="faint">${dd.days} daily bars</span></div>
          <div class="dna-kv"><span>Quiet day (10th pct)</span><b class="mono">${f(rp[10])}%</b></div>
          <div class="dna-kv"><span>Typical day (median)</span><b class="mono">${f(rp[50])}%</b></div>
          <div class="dna-kv"><span>Big day (90th pct)</span><b class="mono">${f(rp[90])}%</b></div>
          <div class="dna-kv"><span>Trend days <span class="faint">body ≥ 60% of range</span></span><b class="mono">${dd.trend_day_pct ?? '—'}%</b></div>
          <div class="dna-kv"><span>Indecision days <span class="faint">body ≤ 30%</span></span><b class="mono">${dd.range_day_pct ?? '—'}%</b></div></div>
        <div class="dna-card"><div class="dna-h">By weekday</div>
          <table class="dna-t"><thead><tr><th></th><th>Avg range</th><th>Up days</th><th>n</th></tr></thead><tbody>${wk}</tbody></table></div>
        <div class="dna-card"><div class="dna-h">After a streak <span class="faint">chance the next day goes the same way</span></div>
          ${st ? `<table class="dna-t"><thead><tr><th></th><th>Same way</th><th>95% range</th><th>n</th></tr></thead><tbody>${st}</tbody></table>` : '<div class="faint">Not enough streaks yet.</div>'}
          <div class="faint dna-fine">Around 50% means streaks tell you nothing; a range that includes 50% is not a pattern.</div></div>
      </div>
      ${drift}
      <div class="dna-foot faint">${d.notes.map(esc).join(' ')} Hourly data ${date(hd.from)} to ${date(hd.to)} (${hd.bars} bars), daily ${date(dd.from)} to ${date(dd.to)}.</div>`;
    K.icons && K.icons();
  }

  K.renderDNA = function (el, code) {
    if (!el) return;
    el.innerHTML = '<div class="faint" style="padding:10px">Reading the history…</div>';
    fetch('/api/dna/' + encodeURIComponent(code)).then((r) => r.json()).then((d) => {
      if (d.error) { el.innerHTML = `<div class="empty">${esc(d.error)}</div>`; return; }
      render(el, d);
    }).catch(() => { el.innerHTML = '<div class="empty">Could not load the history. Check the connection.</div>'; });
  };
})();
