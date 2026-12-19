// Kora hub UI audit (S7.06 / X4). Runs against a dashboard you have already started, e.g. a sandbox:
//   KORA_DATA_SOURCE=sim python3 scripts/run_dashboard.py --port 5087
//   node scripts/ui_audit.js http://127.0.0.1:5087
// Checks, at desktop 1280 px and phones 390 and 320 px:
//   - no horizontal overflow and no JS errors on the main pages
//   - keyboard: Tab moves focus through visible controls and every focused control shows a focus ring
//   - chart axes: price and time labels are drawn on the chart canvases
//   - offline: when the connection drops, the page says its numbers are old
//   - the chart is one action away from Today, and feedback is two actions away from a decision
// Writes docs/implementation/ui_audit.json and ui_audit.md, and sandbox screenshots to docs/implementation/screens/.
// Screenshots use sandbox (simulated) data only: no account, balance or personal details appear.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.argv[2] || 'http://127.0.0.1:5087';
const OUT = path.join(__dirname, '..', 'docs', 'implementation');
const SHOTS = path.join(OUT, 'screens');
const PAGES = ['/today', '/charts?code=XAUUSD', '/charts/mtf?code=XAUUSD', '/charts/mtf?code=XAUUSD&m5=1', '/research',
  '/positions?tab=costs', '/knowledge', '/agents', '/data', '/calendar', '/playbook', '/strategies', '/settings'];
const WIDTHS = [[1280, 900], [390, 844], [320, 640]];
const SHOT_PAGES = new Set(['/today', '/charts/mtf?code=XAUUSD', '/research', '/positions?tab=costs', '/knowledge']);

// Record the text drawn on canvases so axis labels can be checked without reading pixels.
const CANVAS_HOOK = () => {
  window.__drawn = [];
  const f = CanvasRenderingContext2D.prototype.fillText;
  CanvasRenderingContext2D.prototype.fillText = function (t, ...a) { try { window.__drawn.push(String(t)); } catch (e) {} return f.call(this, t, ...a); };
};

async function newPage(b, w, h) {
  const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
  await ctx.addInitScript(CANVAS_HOOK);
  const p = await ctx.newPage();
  p._errs = [];
  p.on('pageerror', (e) => p._errs.push(e.message));
  p.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) p._errs.push(m.text()); });
  return { ctx, p };
}

async function keyboard(p) {
  await p.evaluate(() => { document.activeElement && document.activeElement.blur(); window.scrollTo(0, 0); });
  const seen = new Set(); let noRing = []; let hidden = 0; let steps = 0;
  for (let i = 0; i < 25; i++) {
    await p.keyboard.press('Tab'); steps++;
    await p.waitForTimeout(250);   // let focus transitions finish before reading the ring
    const f = await p.evaluate(() => {
      const e = document.activeElement; if (!e || e === document.body) return null;
      const r = e.getBoundingClientRect(), s = getComputedStyle(e);
      const ring = (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || (s.boxShadow && s.boxShadow !== 'none');
      const label = (e.getAttribute('aria-label') || e.textContent || e.getAttribute('title') || e.name || e.id || e.tagName).trim().slice(0, 40);
      return { key: e.tagName + '|' + label + '|' + Math.round(r.x) + ',' + Math.round(r.y), label, ring, vis: r.width > 0 && r.height > 0 && s.visibility !== 'hidden' };
    });
    if (!f) continue;
    seen.add(f.key);
    if (!f.vis) hidden++;
    if (f.vis && !f.ring) noRing.push(f.label);
  }
  return { tab_presses: steps, distinct_focus_stops: seen.size, focused_while_invisible: hidden, without_focus_ring: [...new Set(noRing)].slice(0, 8) };
}

(async () => {
  fs.mkdirSync(SHOTS, { recursive: true });
  const b = await chromium.launch();
  const res = { base: 'sandbox', when: new Date().toISOString(), pages: [], keyboard: [], axes: [], offline: [], reach: [] };
  for (const [w, h] of WIDTHS) {
    const { ctx, p } = await newPage(b, w, h);
    for (const u of PAGES) {
      p._errs.length = 0;
      const r = await p.goto(BASE + u, { waitUntil: 'networkidle' }).catch((e) => ({ status: () => 'ERR ' + e.message }));
      await p.waitForTimeout(600);
      const ov = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      const wide = ov > 0 ? await p.evaluate(() => [...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > window.innerWidth + 1 && getComputedStyle(e).position !== 'fixed').slice(0, 4).map((e) => e.tagName + '.' + (e.className || '').toString().split(' ')[0])) : [];
      res.pages.push({ width: w, page: u, status: r.status(), overflow_px: ov, overflowing: wide, js_errors: [...p._errs] });
      if (SHOT_PAGES.has(u) && w !== 320) {
        const name = u.replace(/[/?=&]+/g, '_').replace(/^_/, '') + '-' + w + '.jpg';
        await p.screenshot({ path: path.join(SHOTS, name), type: 'jpeg', quality: 55 });
      }
      if (u === '/today' || u === '/charts/mtf?code=XAUUSD') res.keyboard.push(Object.assign({ width: w, page: u }, await keyboard(p)));
      if (u.startsWith('/charts')) {
        const drawn = await p.evaluate(() => window.__drawn || []);
        const prices = drawn.filter((t) => /^-?[\d,]{1,9}(\.\d+)?$/.test(t.trim())).length;
        const times = drawn.filter((t) => /(\d{1,2}:\d{2})|(\b\d{1,2} [A-Z][a-z]{2}\b)|([A-Z][a-z]{2} \d{1,2})|(^\d{1,2}\/\d{1,2})/.test(t)).length;
        res.axes.push({ width: w, page: u, price_labels: prices, time_labels: times, ok: prices >= 3 && times >= 2 });
      }
    }
    // offline: drop the connection on Today and expect the note within one poll
    await p.goto(BASE + '/today', { waitUntil: 'networkidle' });
    await ctx.setOffline(true);
    await p.waitForTimeout(3500);
    const off = await p.evaluate(() => { const n = document.getElementById('offline-note'); const c = document.getElementById('feed-chip-text');
      return { note: !!n && n.style.display !== 'none' && n.textContent, chip: c && c.textContent }; });
    await ctx.setOffline(false);
    await p.waitForTimeout(3000);
    const back = await p.evaluate(() => { const n = document.getElementById('offline-note'); return !n || n.style.display === 'none'; });
    res.offline.push({ width: w, shown_when_offline: !!off.note, text: off.note || null, chip: off.chip, cleared_when_back: back });
    if (w === 390) { await ctx.setOffline(true); await p.waitForTimeout(3000); await p.screenshot({ path: path.join(SHOTS, 'offline-390.jpg'), type: 'jpeg', quality: 55 }); await ctx.setOffline(false); }

    // chart in one action from Today: a visible link to /charts without scrolling
    await p.goto(BASE + '/today', { waitUntil: 'networkidle' });
    const link = await p.evaluate(() => {
      const a = [...document.querySelectorAll('a[href^="/charts"]')].find((e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight && s.visibility !== 'hidden' && s.display !== 'none'; });
      if (!a) return null; a.setAttribute('data-audit', '1'); return { href: a.getAttribute('href'), text: a.textContent.trim().slice(0, 30) };
    });
    let chartOk = false;
    if (link) {
      await p.click('[data-audit="1"]'); await p.waitForLoadState('networkidle'); await p.waitForTimeout(500);
      chartOk = /\/charts/.test(p.url()) && (await p.$$('canvas')).length > 0;
    }
    res.reach.push({ width: w, task: 'chart from Today', actions: link ? 1 : null, via: link, ok: chartOk });

    // feedback in two actions: the feedback button on a decision card, then a category
    let fbOk = false, via = null, actions = null;
    for (const u of ['/today', '/charts/mtf?code=XAUUSD', '/charts?code=XAUUSD']) {
      await p.goto(BASE + u, { waitUntil: 'networkidle' }); await p.waitForTimeout(500);
      const btn = p.locator('.fb-btn:visible').first();
      if (!(await btn.count())) continue;
      await btn.scrollIntoViewIfNeeded();
      const wait = p.waitForResponse((r) => r.url().includes('/api/feedback') && r.request().method() === 'POST', { timeout: 5000 }).catch(() => null);
      await btn.click();
      const cat = await p.waitForSelector('.fb-pop .fb-cat', { timeout: 3000 }).catch(() => null);
      if (!cat) continue;
      await cat.click();
      const resp = await wait;
      fbOk = !!resp && resp.status() === 200; via = u; actions = 2;
      break;
    }
    res.reach.push({ width: w, task: 'feedback on a decision', actions, via, ok: fbOk });
    await ctx.close();
  }
  await b.close();

  const bad = res.pages.filter((r) => r.overflow_px > 0 || r.js_errors.length || r.status !== 200);
  res.summary = {
    pages_checked: res.pages.length, pages_with_problems: bad.length,
    keyboard_ok: res.keyboard.every((k) => k.distinct_focus_stops >= 5 && k.without_focus_ring.length === 0 && k.focused_while_invisible === 0),
    axes_ok: res.axes.every((a) => a.ok), offline_ok: res.offline.every((o) => o.shown_when_offline && o.cleared_when_back),
    reach_ok: res.reach.every((r) => r.ok),
  };
  fs.writeFileSync(path.join(OUT, 'ui_audit.json'), JSON.stringify(res, null, 1));
  const L = ['# UI audit (S7.06 / X4)', '', `Generated by \`node scripts/ui_audit.js\` against a sandbox dashboard (simulated data) on ${res.when.slice(0, 10)}.`,
    'Screenshots are in `docs/implementation/screens/` and contain sandbox data only.', '', '## Summary', '',
    `| Check | Result |`, `|---|---|`,
    `| Pages at 1280, 390 and 320 px (status 200, no overflow, no JS errors) | ${res.pages.length - bad.length} of ${res.pages.length} clean |`,
    `| Keyboard: focus moves through visible controls with a visible ring | ${res.summary.keyboard_ok ? 'pass' : 'FAIL'} |`,
    `| Chart axes have price and time labels | ${res.summary.axes_ok ? 'pass' : 'FAIL'} |`,
    `| Offline: page says numbers are old, clears when back | ${res.summary.offline_ok ? 'pass' : 'FAIL'} |`,
    `| Chart in one action from Today, feedback in two | ${res.summary.reach_ok ? 'pass' : 'FAIL'} |`, '',
    '## Pages', '', '| Width | Page | Status | Overflow px | JS errors |', '|---|---|---|---|---|',
    ...res.pages.map((r) => `| ${r.width} | \`${r.page}\` | ${r.status} | ${r.overflow_px}${r.overflowing.length ? ' (' + r.overflowing.join(', ') + ')' : ''} | ${r.js_errors.length ? r.js_errors.join('; ').slice(0, 120) : 0} |`), '',
    '## Keyboard', '', '| Width | Page | Focus stops in 25 Tabs | Focused while invisible | Without focus ring |', '|---|---|---|---|---|',
    ...res.keyboard.map((k) => `| ${k.width} | \`${k.page}\` | ${k.distinct_focus_stops} | ${k.focused_while_invisible} | ${k.without_focus_ring.join(', ') || 'none'} |`), '',
    '## Chart axes', '', '| Width | Page | Price labels drawn | Time labels drawn |', '|---|---|---|---|',
    ...res.axes.map((a) => `| ${a.width} | \`${a.page}\` | ${a.price_labels} | ${a.time_labels} |`), '',
    '## Offline', '', '| Width | Note shown | Feed chip | Cleared when back |', '|---|---|---|---|',
    ...res.offline.map((o) => `| ${o.width} | ${o.shown_when_offline ? 'yes' : 'no'} | ${o.chip || ''} | ${o.cleared_when_back ? 'yes' : 'no'} |`), '',
    '## Reach', '', '| Width | Task | Actions | Via | OK |', '|---|---|---|---|---|',
    ...res.reach.map((r) => `| ${r.width} | ${r.task} | ${r.actions ?? '-'} | ${r.via ? (r.via.href || r.via) : '-'} | ${r.ok ? 'yes' : 'no'} |`), '',
    '## Limits', '', '- Sandbox data, one seeded market. Real pages with many markets can be longer; overflow is checked by width only.',
    '- Focus-ring check reads computed outline/box-shadow; it does not judge contrast.',
    '- Axis check counts labels drawn on the canvas; it does not judge legibility.', ''];
  fs.writeFileSync(path.join(OUT, 'ui_audit.md'), L.join('\n'));
  console.log(JSON.stringify(res.summary), '\n', bad.map((r) => `${r.width} ${r.page} ov=${r.overflow_px} ${r.overflowing} err=${r.js_errors}`).join('\n'));
  console.log(JSON.stringify({ keyboard: res.keyboard, axes: res.axes, offline: res.offline, reach: res.reach }, null, 1));
})();
