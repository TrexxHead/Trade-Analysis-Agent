/* Kora market-structure layer: auto-drawn, context-aware chart labels.
   Computed from the candles of the chart on screen (its instrument + timeframe),
   so everything re-forms when you change symbol or timeframe. Every element is
   causal: a swing only exists once the candles after it have closed, and a
   zone's status (fresh / tested / filled / broken) is tracked candle by candle.

   Elements (each toggles on/off independently):
     swings     HH / HL / LH / LL swing labels
     bos        Break of structure (with the trend)
     choch      Change of character (first break against the trend)
     ob         Order blocks (last opposite candle before a structure break)
     breaker    Breaker blocks (order blocks that failed and flipped)
     sd         Supply & demand zones (base before a strong impulse: RBR, DBR, DBD, RBD)
     fvg        Fair value gaps, unfilled
     fvg_part   Partially filled FVGs (shows how far price has filled)
     fvg_filled Filled FVGs (history, faded)
     ifvg       Inverse FVGs (gap closed through: flips from support to resistance or back)
     bpr        Balanced price ranges (overlap of a bullish and a bearish FVG)
     ce         Consequent encroachment (50% line of each gap)
     liq        Equal highs / lows (resting liquidity) and buy-/sell-side sweeps
     pd         Premium / discount of the current dealing range + equilibrium + OTE (62-79%)
     sessions   Asia / London / New York session boxes (intraday charts)
     levels     Previous day / week high & low, daily open
*/
(function () {
  const K = window.KORA;
  const G = '#9bd35a', R = '#ff6b61', B = '#5ac8fa', A = '#ffc34d', P = '#bf9cff', W = 'rgba(235,235,245,.7)';
  const rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; };

  const ELEMENTS = {
    swings: { name: 'Swing labels (HH/HL/LH/LL)', group: 'Structure' },
    bos: { name: 'BOS: break of structure', group: 'Structure' },
    choch: { name: 'CHoCH: change of character', group: 'Structure' },
    ob: { name: 'Order blocks', group: 'Zones' },
    breaker: { name: 'Breaker blocks', group: 'Zones' },
    sd: { name: 'Supply & demand zones', group: 'Zones' },
    fvg: { name: 'FVG: unfilled', group: 'Fair value gaps' },
    fvg_part: { name: 'FVG: partially filled', group: 'Fair value gaps' },
    fvg_filled: { name: 'FVG: filled (history)', group: 'Fair value gaps' },
    ifvg: { name: 'Inverse FVG (IFVG)', group: 'Fair value gaps' },
    bpr: { name: 'Balanced price range (BPR)', group: 'Fair value gaps' },
    ce: { name: 'Consequent encroachment (50%)', group: 'Fair value gaps' },
    liq: { name: 'Liquidity: equal highs/lows & sweeps', group: 'Liquidity' },
    pd: { name: 'Premium / discount + OTE', group: 'Liquidity' },
    sessions: { name: 'Sessions (Asia / London / NY)', group: 'Time & levels' },
    levels: { name: 'PDH / PDL / PWH / PWL / daily open', group: 'Time & levels' },
  };
  const PRESETS = {
    'Smart money': ['swings', 'bos', 'choch', 'ob', 'fvg', 'fvg_part', 'ifvg', 'liq', 'pd'],
    'Supply & demand': ['sd', 'bos', 'choch', 'levels'],
    'FVG suite': ['fvg', 'fvg_part', 'fvg_filled', 'ifvg', 'bpr', 'ce'],
    'Liquidity map': ['liq', 'levels', 'sessions', 'swings'],
    'Your Model A': ['liq', 'bos', 'choch', 'fvg', 'fvg_part', 'levels'],
    'Clean': [],
  };

  // --------------------------------------------------------------------- compute
  function atrOf(c, n = 14) {
    const out = c.map(() => null); let a = null;
    for (let i = 0; i < c.length; i++) {
      const tr = i ? Math.max(c[i].high - c[i].low, Math.abs(c[i].high - c[i - 1].close), Math.abs(c[i].low - c[i - 1].close)) : c[i].high - c[i].low;
      if (i < n) { a = (a || 0) + tr / n; if (i === n - 1) out[i] = a; } else { a = (a * (n - 1) + tr) / n; out[i] = a; }
    }
    return out.map((v) => v ?? a);
  }
  const nyParts = (() => { try { const f = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: 'numeric', hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit' });
    return (t) => { const o = {}; for (const p of f.formatToParts(new Date(t))) o[p.type] = p.value; return { h: +o.hour + +o.minute / 60, d: `${o.year}-${o.month}-${o.day}` }; }; } catch (e) { return (t) => { const d = new Date(Date.parse(t) - 5 * 36e5); return { h: d.getUTCHours() + d.getUTCMinutes() / 60, d: d.toISOString().slice(0, 10) }; }; } })();

  function compute(c, tf) {
    const n = c.length, atr = atrOf(c), out = { swings: [], breaks: [], obs: [], fvgs: [], bprs: [], sd: [], eq: [], sweeps: [], pd: null, sessions: [], levels: [] };
    if (n < 30) return out;
    const k = n > 3000 ? 4 : 3;     // swing strength (left/right candles)
    // ---- swings (confirmed k candles later) + structure breaks
    let lastH = null, lastL = null, prevH = null, prevL = null, trend = 0;
    const highs = [], lows = [];
    for (let i = 0; i < n; i++) {
      const j = i - k;
      if (j >= k) {
        let isH = true, isL = true;
        for (let q = j - k; q <= j + k; q++) { if (q === j) continue; if (c[q].high >= c[j].high) isH = false; if (c[q].low <= c[j].low) isL = false; }
        if (isH) { const lab = prevH ? (c[j].high > prevH.p ? 'HH' : 'LH') : 'H'; const sw = { i: j, p: c[j].high, t: 1, lab, known: i }; out.swings.push(sw); highs.push(sw); prevH = sw; lastH = { ...sw, broken: false }; }
        if (isL) { const lab = prevL ? (c[j].low < prevL.p ? 'LL' : 'HL') : 'L'; const sw = { i: j, p: c[j].low, t: -1, lab, known: i }; out.swings.push(sw); lows.push(sw); prevL = sw; lastL = { ...sw, broken: false }; }
      }
      const cl = c[i].close;
      if (lastH && !lastH.broken && cl > lastH.p) {
        const type = trend === -1 ? 'CHoCH' : 'BOS'; trend = 1; lastH.broken = true;
        out.breaks.push({ from: lastH.i, to: i, p: lastH.p, dir: 1, type });
        // order block: the lowest down-close candle in the leg that broke structure
        let ob = null; for (let q = i; q >= Math.max(lastH.i - 2, 0); q--) if (c[q].close < c[q].open && (!ob || c[q].low < c[ob].low)) ob = q;
        if (ob == null) for (let q = i; q >= Math.max(lastH.i - 2, 0); q--) if (ob == null || c[q].low < c[ob].low) ob = q;
        out.obs.push({ i: ob, top: c[ob].high, bot: c[ob].low, dir: 1, made: i });
      }
      if (lastL && !lastL.broken && cl < lastL.p) {
        const type = trend === 1 ? 'CHoCH' : 'BOS'; trend = -1; lastL.broken = true;
        out.breaks.push({ from: lastL.i, to: i, p: lastL.p, dir: -1, type });
        let ob = null; for (let q = i; q >= Math.max(lastL.i - 2, 0); q--) if (c[q].close > c[q].open && (!ob || c[q].high > c[ob].high)) ob = q;
        if (ob == null) for (let q = i; q >= Math.max(lastL.i - 2, 0); q--) if (ob == null || c[q].high > c[ob].high) ob = q;
        out.obs.push({ i: ob, top: c[ob].high, bot: c[ob].low, dir: -1, made: i });
      }
    }
    out.trend = trend;
    // order block life: tested when price returns, broken when a close goes through -> breaker (flipped role)
    for (const ob of out.obs) {
      ob.state = 'fresh';
      for (let q = ob.made + 1; q < n; q++) {
        const x = c[q];
        if (ob.state !== 'breaker') {
          if ((ob.dir > 0 && x.close < ob.bot) || (ob.dir < 0 && x.close > ob.top)) { ob.state = 'breaker'; ob.brokeAt = q; continue; }
          if ((ob.dir > 0 && x.low <= ob.top) || (ob.dir < 0 && x.high >= ob.bot)) ob.state = 'tested';
        } else if ((ob.dir > 0 && x.close > ob.top) || (ob.dir < 0 && x.close < ob.bot)) { ob.state = 'dead'; ob.deadAt = q; break; }
      }
    }
    // ---- fair value gaps + their life
    for (let i = 2; i < n; i++) {
      const a = atr[i] || 0, minGap = a * 0.12;
      if (c[i].low > c[i - 2].high && c[i].low - c[i - 2].high >= minGap) out.fvgs.push({ i: i - 1, top: c[i].low, bot: c[i - 2].high, dir: 1 });
      if (c[i].high < c[i - 2].low && c[i - 2].low - c[i].high >= minGap) out.fvgs.push({ i: i - 1, top: c[i - 2].low, bot: c[i].high, dir: -1 });
    }
    const merged = [];
    for (const g of out.fvgs) {
      const m = merged[merged.length - 1];
      if (m && m.dir === g.dir && g.i - m.i <= 3 && g.bot <= m.top && g.top >= m.bot) { m.top = Math.max(m.top, g.top); m.bot = Math.min(m.bot, g.bot); continue; }
      merged.push({ ...g });
    }
    out.fvgs = merged;
    for (const g of out.fvgs) {
      g.state = 'open'; g.fill = g.dir > 0 ? g.top : g.bot;
      for (let q = g.i + 2; q < n; q++) {
        const x = c[q];
        if (g.state === 'inverse') { if ((g.dir > 0 && x.close > g.top) || (g.dir < 0 && x.close < g.bot)) { g.state = 'dead'; g.end = q; break; } continue; }
        if (g.dir > 0) {
          if (x.close < g.bot) { g.state = 'inverse'; g.invAt = q; g.end = q; continue; }
          if (x.low <= g.bot) { g.state = 'filled'; g.end = q; break; }
          if (x.low < g.top) { g.state = 'partial'; g.fill = Math.min(g.fill, x.low); }
        } else {
          if (x.close > g.top) { g.state = 'inverse'; g.invAt = q; g.end = q; continue; }
          if (x.high >= g.top) { g.state = 'filled'; g.end = q; break; }
          if (x.high > g.bot) { g.state = 'partial'; g.fill = Math.max(g.fill, x.high); }
        }
      }
    }
    // balanced price ranges: a bullish and a bearish gap formed within 10 candles that overlap
    for (let a = 0; a < out.fvgs.length; a++) for (let b = a + 1; b < out.fvgs.length && out.fvgs[b].i - out.fvgs[a].i <= 10; b++) {
      const g1 = out.fvgs[a], g2 = out.fvgs[b]; if (g1.dir === g2.dir) continue;
      const top = Math.min(g1.top, g2.top), bot = Math.max(g1.bot, g2.bot);
      if (top > bot) out.bprs.push({ i: g2.i, top, bot, dir: g2.dir });
    }
    // ---- supply & demand: a base (1-3 small candles) before a strong impulse candle
    for (let i = 4; i < n; i++) {
      const x = c[i], rng = x.high - x.low, body = Math.abs(x.close - x.open), a = atr[i - 1] || rng;
      if (!(rng >= 1.6 * a && body >= 0.6 * rng)) continue;
      const dir = x.close > x.open ? 1 : -1;
      let b0 = i - 1, nb = 0;
      while (b0 >= 1 && nb < 3 && Math.abs(c[b0].close - c[b0].open) <= 0.5 * Math.max(c[b0].high - c[b0].low, 1e-12) && (c[b0].high - c[b0].low) <= 1.1 * a) { b0--; nb++; }
      const first = nb ? b0 + 1 : i - 1, base = c.slice(first, i);
      const bodyTop = Math.max(...base.map((q) => Math.max(q.open, q.close))), bodyBot = Math.min(...base.map((q) => Math.min(q.open, q.close)));
      const top = dir > 0 ? bodyTop : Math.max(...base.map((q) => q.high)), bot = dir > 0 ? Math.min(...base.map((q) => q.low)) : bodyBot;
      if (top - bot <= 0 || top - bot > 2.5 * a) continue;
      const before = c[Math.max(0, first - 3)].close, into = c[first].close, came = into >= before ? 'R' : 'D';
      const lab = dir > 0 ? `${came}BR` : `${came}BD`;
      const z = { i: first, top, bot, dir, lab, made: i, tests: 0, state: 'fresh' };
      let inside = false;
      for (let q = i + 1; q < n; q++) {
        const y = c[q];
        if ((dir > 0 && y.close < bot) || (dir < 0 && y.close > top)) { z.state = 'broken'; z.end = q; break; }
        const touch = dir > 0 ? y.low <= top : y.high >= bot;
        if (touch && !inside) { z.tests++; z.state = 'tested'; }
        inside = touch;
      }
      // merge with an overlapping zone of the same side
      const prev = out.sd.find((o) => o.dir === dir && o.state !== 'broken' && o.top >= bot && o.bot <= top && Math.abs(o.i - first) < 60);
      if (prev) { prev.top = Math.max(prev.top, top); prev.bot = Math.min(prev.bot, bot); continue; }
      out.sd.push(z);
    }
    // ---- liquidity: equal highs / lows and sweeps of swing points
    const tolOf = (i) => (atr[i] || 0) * 0.12;
    const pairEq = (arr, side) => {
      for (let a = 1; a < arr.length; a++) {
        const s2 = arr[a];
        for (let b = a - 1; b >= 0 && s2.i - arr[b].i <= 80; b--) {
          const s1 = arr[b]; if (Math.abs(s1.p - s2.p) > tolOf(s2.i)) continue;
          let clean = true; for (let q = s1.i + 1; q < s2.i; q++) if (side > 0 ? c[q].high > Math.max(s1.p, s2.p) : c[q].low < Math.min(s1.p, s2.p)) { clean = false; break; }
          if (!clean) continue;
          const lvl = side > 0 ? Math.max(s1.p, s2.p) : Math.min(s1.p, s2.p), e = { i1: s1.i, i2: s2.i, p: lvl, side, state: 'resting' };
          for (let q = s2.known; q < n; q++) { const x = c[q];
            if (side > 0 && x.high > lvl) { e.state = x.close < lvl ? 'swept' : 'taken'; e.end = q; break; }
            if (side < 0 && x.low < lvl) { e.state = x.close > lvl ? 'swept' : 'taken'; e.end = q; break; } }
          out.eq.push(e); break;
        }
      }
    };
    pairEq(highs, 1); pairEq(lows, -1);
    for (const sw of out.swings) {
      for (let q = sw.known; q < Math.min(n, sw.known + 120); q++) { const x = c[q];
        if (sw.t > 0 && x.high > sw.p) { if (x.close < sw.p) out.sweeps.push({ i: q, p: x.high, side: 1, lvl: sw.p, from: sw.i }); break; }
        if (sw.t < 0 && x.low < sw.p) { if (x.close > sw.p) out.sweeps.push({ i: q, p: x.low, side: -1, lvl: sw.p, from: sw.i }); break; } }
    }
    // ---- premium / discount of the current dealing range
    const hS = highs[highs.length - 1], lS = lows[lows.length - 1];
    if (hS && lS && hS.p > lS.p) {
      const up = lS.i < hS.i, rng = hS.p - lS.p;
      out.pd = { from: Math.min(hS.i, lS.i), hi: hS.p, lo: lS.p, eq: (hS.p + lS.p) / 2, up,
        ote: up ? [hS.p - 0.79 * rng, hS.p - 0.62 * rng] : [lS.p + 0.62 * rng, lS.p + 0.79 * rng] };
    }
    // ---- sessions (New York time) and key levels
    const tfm = { M1: 1, M5: 5, M15: 15, M30: 30, H1: 60, H4: 240, D1: 1440 }[tf] || 15;
    if (tfm <= 60) {
      const S = [['Asia', 20, 24, B], ['London', 2, 5, P], ['New York', 7, 10, A], ['NY PM', 13.5, 16, G]];
      let cur = {};
      for (let i = 0; i < n; i++) {
        const t = nyParts(c[i].time);
        for (const [name, a, b, col] of S) {
          const key = name + (name === 'Asia' && t.h >= 20 ? t.d + '+' : t.d);
          if (t.h >= a && t.h < b) { const o = cur[name]; if (o && o.key === key) { o.i2 = i; o.hi = Math.max(o.hi, c[i].high); o.lo = Math.min(o.lo, c[i].low); }
            else { cur[name] = { key, name, col, i1: i, i2: i, hi: c[i].high, lo: c[i].low }; out.sessions.push(cur[name]); } }
        }
      }
    }
    if (tfm <= 240) {
      const days = [], weeks = [];
      for (let i = 0; i < n; i++) {
        const d = c[i].time.slice(0, 10), wd = new Date(d + 'T00:00:00Z'), wk = new Date(wd - ((wd.getUTCDay() + 6) % 7) * 864e5).toISOString().slice(0, 10);
        const D = days[days.length - 1]; if (!D || D.d !== d) days.push({ d, i1: i, o: c[i].open, hi: c[i].high, lo: c[i].low }); else { D.hi = Math.max(D.hi, c[i].high); D.lo = Math.min(D.lo, c[i].low); }
        const Wk = weeks[weeks.length - 1]; if (!Wk || Wk.w !== wk) weeks.push({ w: wk, i1: i, hi: c[i].high, lo: c[i].low }); else { Wk.hi = Math.max(Wk.hi, c[i].high); Wk.lo = Math.min(Wk.lo, c[i].low); }
      }
      if (days.length >= 2) { const pd = days[days.length - 2], td = days[days.length - 1];
        out.levels.push({ p: pd.hi, lab: 'PDH', from: td.i1, col: R }, { p: pd.lo, lab: 'PDL', from: td.i1, col: G }, { p: td.o, lab: 'Daily open', from: td.i1, col: W }); }
      if (weeks.length >= 2) { const pw = weeks[weeks.length - 2], tw = weeks[weeks.length - 1];
        out.levels.push({ p: pw.hi, lab: 'PWH', from: tw.i1, col: R, dash: [8, 4] }, { p: pw.lo, lab: 'PWL', from: tw.i1, col: G, dash: [8, 4] }); }
    }
    return out;
  }

  // ------------------------------------------------------------------------ draw
  let LABELS = [];
  function place(px, py, w, h = 14) {   // returns a y that doesn't collide with earlier labels, or null to skip
    for (const dy of [0, -14, 14, -28, 28]) {
      const r = { x1: px - w / 2, x2: px + w / 2, y1: py + dy - h / 2, y2: py + dy + h / 2 };
      if (!LABELS.some((o) => r.x1 < o.x2 && r.x2 > o.x1 && r.y1 < o.y2 && r.y2 > o.y1)) { LABELS.push(r); return py + dy; }
    }
    return null;
  }
  function tag(x, txt, px, py, col, bg = true) {
    x.font = '600 10px -apple-system,Inter,sans-serif'; const w = x.measureText(txt).width + 8;
    const yy = place(px, py, w); if (yy == null) return; py = yy;
    if (bg) { x.fillStyle = 'rgba(15,18,17,.85)'; x.beginPath(); x.roundRect(px - w / 2, py - 7, w, 14, 4); x.fill(); }
    x.fillStyle = col; x.textAlign = 'center'; x.fillText(txt, px, py + 3.5); x.textAlign = 'left';
  }
  function box(x, api, i1, i2, top, bot, fill, stroke, label, labCol) {
    const { X, Y, plotW } = api, x1 = X(i1) - api.cw / 2, x2 = i2 == null ? plotW : X(i2) + api.cw / 2;
    if (x2 < 0 || x1 > plotW) return;
    const y1 = Y(top), y2 = Y(bot); x.fillStyle = fill; x.fillRect(x1, y1, x2 - x1, y2 - y1);
    if (stroke) { x.strokeStyle = stroke; x.lineWidth = 1; x.strokeRect(x1, y1, x2 - x1, y2 - y1); }
    if (label && x2 - x1 > 40 && Math.abs(y2 - y1) >= 3) { x.font = '600 10px -apple-system,Inter,sans-serif'; const w = x.measureText(label).width + 6, lx = Math.max(4, x1) + 4;
      const yy = place(lx + w / 2, Math.min(y1, y2) + 7, w, 12); if (yy != null) { x.fillStyle = labCol || stroke || W; x.fillText(label, lx, yy + 4); } }
  }

  class StructureLayer {
    constructor(on) { this.on = new Set(on || []); this.data = null; this._key = ''; this._t = 0; }
    onData(c, tf) {
      if (!this.on.size) { this.data = null; return; }
      const key = `${tf}|${c.length}|${c[0] && c[0].time}|${c[c.length - 1] && c[c.length - 1].time}`, now = Date.now();
      if (key === this._key && now - this._t < 2000 && this.data) return;   // live ticks: recompute at most every 2s
      this._key = key; this._t = now; this.data = compute(c, tf);
    }
    visible(i1, i2, api) { return (i2 == null ? api.n : i2) >= api.s - 2 && i1 <= api.e + 2; }
    inView(top, bot, api) { const L = api.chart.L, pad = (L.mx - L.mn) * 0.15; return bot <= L.mx + pad && top >= L.mn - pad; }
    pick(list, alive, api, per = 4) {   // the most recent live items on each side that overlap the price range on screen
      const out = [], cnt = { 1: 0, '-1': 0 };
      for (let q = list.length - 1; q >= 0; q--) { const z = list[q]; if (!alive(z) || !this.inView(z.top, z.bot, api)) continue;
        if (cnt[z.dir] >= per) continue; cnt[z.dir]++; out.push(z); }
      return out.reverse();
    }
    under(x, api) {
      LABELS = [{ x1: 0, x2: api.plotW * 0.6, y1: 0, y2: 26 }];
      const D = this.data, on = this.on; if (!D) return;
      const vis = (a, b) => this.visible(a, b, api);
      if (on.has('pd') && D.pd) { const p = D.pd, x1 = api.X(p.from), x2 = api.plotW;
        if (x1 < x2) { x.fillStyle = rgba(R, 0.05); x.fillRect(x1, api.Y(p.hi), x2 - x1, api.Y(p.eq) - api.Y(p.hi)); x.fillStyle = rgba(G, 0.05); x.fillRect(x1, api.Y(p.eq), x2 - x1, api.Y(p.lo) - api.Y(p.eq));
          x.fillStyle = rgba(A, 0.09); x.fillRect(x1, api.Y(p.ote[1]), x2 - x1, api.Y(p.ote[0]) - api.Y(p.ote[1]));
          x.strokeStyle = 'rgba(235,235,245,.35)'; x.setLineDash([5, 4]); x.beginPath(); x.moveTo(x1, api.Y(p.eq)); x.lineTo(x2, api.Y(p.eq)); x.stroke(); x.setLineDash([]);
          tag(x, 'Premium', x2 - 36, api.Y(p.hi) + 9, rgba(R, 0.9)); tag(x, 'Discount', x2 - 36, api.Y(p.lo) - 9, rgba(G, 0.9));
          tag(x, 'EQ 50%', x2 - 36, api.Y(p.eq) - 9, 'rgba(235,235,245,.75)'); tag(x, 'OTE 62-79%', x2 - 44, api.Y((p.ote[0] + p.ote[1]) / 2), rgba(A, 0.95)); } }
      if (on.has('sessions')) for (const s of D.sessions) { if (!vis(s.i1, s.i2)) continue; box(x, api, s.i1, s.i2, s.hi, s.lo, rgba(s.col, 0.06), rgba(s.col, 0.35), s.name, rgba(s.col, 0.9)); }
      if (on.has('sd')) { const live = this.pick(D.sd, (z) => z.state !== 'broken', api, 4);
        for (const z of live) { const col = z.dir > 0 ? G : R;
          box(x, api, z.i, null, z.top, z.bot, rgba(col, z.state === 'fresh' ? 0.16 : 0.08), rgba(col, 0.5), `${z.dir > 0 ? 'Demand' : 'Supply'} · ${z.lab}${z.tests ? ' · tested ' + z.tests + '×' : ' · fresh'}`, col); } }
      if (on.has('ob')) for (const o of this.pick(D.obs, (o) => o.state === 'fresh' || o.state === 'tested', api, 3)) { const col = o.dir > 0 ? B : '#ff9f0a';
        box(x, api, o.i, null, o.top, o.bot, rgba(col, o.state === 'fresh' ? 0.14 : 0.07), rgba(col, 0.55), `${o.dir > 0 ? 'Bull' : 'Bear'} OB${o.state === 'tested' ? ' · tested' : ''}`, col); }
      if (on.has('breaker')) for (const o of this.pick(D.obs, (o) => o.state === 'breaker', api, 2)) { const col = o.dir > 0 ? '#ff9f0a' : B;
        box(x, api, o.brokeAt, o.state === 'dead' ? o.deadAt : null, o.top, o.bot, rgba(col, 0.09), rgba(col, 0.6), `${o.dir > 0 ? 'Bear' : 'Bull'} breaker`, col); }
      const showF = { open: on.has('fvg'), partial: on.has('fvg_part'), filled: on.has('fvg_filled'), inverse: on.has('ifvg') };
      const liveF = new Set([...this.pick(D.fvgs, (g) => g.state === 'open' && showF.open, api, 5), ...this.pick(D.fvgs, (g) => g.state === 'partial' && showF.partial, api, 4),
        ...this.pick(D.fvgs, (g) => g.state === 'inverse' && showF.inverse && api.n - g.invAt < 250, api, 2)]);
      for (const g of D.fvgs) {
        if (!showF[g.state]) continue;
        if (g.state === 'filled' ? !vis(g.i, g.end) : !liveF.has(g)) continue;
        const col = g.state === 'inverse' ? P : g.dir > 0 ? G : R;
        if (g.state === 'inverse') { box(x, api, g.invAt, null, g.top, g.bot, rgba(P, 0.12), rgba(P, 0.55), `IFVG ${g.dir > 0 ? '↓ now resistance' : '↑ now support'}`, P); continue; }
        const i2 = g.state === 'filled' ? g.end : null;
        box(x, api, g.i, i2, g.top, g.bot, rgba(col, g.state === 'filled' ? 0.05 : 0.13), g.state === 'filled' ? null : rgba(col, 0.45),
          g.state === 'filled' ? null : `${g.dir > 0 ? 'Bull' : 'Bear'} FVG${g.state === 'partial' ? ' · ' + Math.round(Math.abs((g.dir > 0 ? g.top - g.fill : g.fill - g.bot) / (g.top - g.bot)) * 100) + '% filled' : ''}`, col);
        if (g.state === 'partial') { const y = api.Y(g.fill); x.strokeStyle = rgba(col, 0.7); x.setLineDash([2, 3]); x.beginPath(); x.moveTo(api.X(g.i), y); x.lineTo(api.plotW, y); x.stroke(); x.setLineDash([]); }
        if (on.has('ce') && g.state !== 'filled') { const y = api.Y((g.top + g.bot) / 2); x.strokeStyle = rgba(col, 0.6); x.setLineDash([4, 3]); x.beginPath(); x.moveTo(api.X(g.i), y); x.lineTo(api.plotW, y); x.stroke(); x.setLineDash([]); }
      }
      if (on.has('bpr')) for (const b of this.pick(D.bprs, () => true, api, 3)) { box(x, api, b.i, null, b.top, b.bot, rgba(A, 0.16), rgba(A, 0.7), 'BPR', A); }
      if (on.has('levels')) for (const l of D.levels) { const x1 = Math.max(0, api.X(l.from)), y = api.Y(l.p);
        x.strokeStyle = l.col; x.globalAlpha = 0.75; x.setLineDash(l.dash || [3, 3]); x.beginPath(); x.moveTo(x1, y); x.lineTo(api.plotW, y); x.stroke(); x.setLineDash([]); x.globalAlpha = 1;
        x.font = '600 10px -apple-system,Inter,sans-serif'; x.fillStyle = l.col; x.fillText(l.lab, x1 + 4, y - 4); }
    }
    over(x, api) {
      const D = this.data, on = this.on; if (!D) return;
      const vis = (a, b) => this.visible(a, b, api), { X, Y } = api, dense = api.cw < 4;
      for (const b of D.breaks) {
        const want = b.type === 'BOS' ? on.has('bos') : on.has('choch'); if (!want || !vis(b.from, b.to)) continue;
        const col = b.type === 'CHoCH' ? (b.dir > 0 ? G : R) : (b.dir > 0 ? rgba(G, 0.75) : rgba(R, 0.75)), y = Y(b.p);
        x.strokeStyle = col; x.lineWidth = b.type === 'CHoCH' ? 1.4 : 1; x.setLineDash(b.type === 'CHoCH' ? [] : [4, 3]);
        x.beginPath(); x.moveTo(X(b.from), y); x.lineTo(X(b.to), y); x.stroke(); x.setLineDash([]);
        tag(x, b.type, (X(b.from) + X(b.to)) / 2, y + (b.dir > 0 ? -9 : 9), col);
      }
      if (on.has('swings') && !dense) for (const s of D.swings) { if (!vis(s.i, s.i)) continue;
        const col = s.lab === 'HH' || s.lab === 'HL' ? G : s.lab === 'LH' || s.lab === 'LL' ? R : W;
        tag(x, s.lab, X(s.i), Y(s.p) + (s.t > 0 ? -12 : 12), col, false); }
      if (on.has('liq')) {
        for (const e of D.eq) { if (!vis(e.i1, e.end ?? api.n)) continue; const col = e.side > 0 ? A : B, y = Y(e.p), x2 = e.end != null ? X(e.end) : api.plotW;
          x.strokeStyle = col; x.globalAlpha = e.state === 'resting' ? 0.9 : 0.45; x.setLineDash([1, 3]); x.lineWidth = 1.6; x.beginPath(); x.moveTo(X(e.i1), y); x.lineTo(x2, y); x.stroke(); x.setLineDash([]); x.globalAlpha = 1;
          tag(x, `${e.side > 0 ? 'EQH' : 'EQL'}${e.state === 'swept' ? ' · swept' : e.state === 'taken' ? ' · taken' : ' · $$$'}`, X(e.i2), y + (e.side > 0 ? -10 : 10), col); }
        for (const s of D.sweeps) { if (!vis(s.i, s.i)) continue; const col = s.side > 0 ? R : G, y = Y(s.p);
          x.strokeStyle = rgba(col, 0.55); x.setLineDash([2, 2]); x.beginPath(); x.moveTo(X(s.from), Y(s.lvl)); x.lineTo(X(s.i), Y(s.lvl)); x.stroke(); x.setLineDash([]);
          tag(x, s.side > 0 ? 'BSL sweep' : 'SSL sweep', X(s.i), y + (s.side > 0 ? -11 : 11), col); }
      }
    }
  }

  K.Structure = { ELEMENTS, PRESETS, compute, Layer: StructureLayer };
})();
