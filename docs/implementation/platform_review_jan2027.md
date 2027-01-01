# Platform pass (Jan 2027): sections, new research, speed

You asked for a walk through the whole platform to find what could be more useful, more enjoyable, more refined and
faster, and to say which sections aren't needed, can merge, or can improve.

**How it was checked.** Every page was opened in the build container with simulated data, at 1440 px and 390 px.
For each page I listed its headings, load time, JS errors and overflow. Server render times were measured with curl.

## What was found

| Finding | Evidence |
|---|---|
| Two home pages | Today and Dashboard both showed account figures, Kora's best plans and positions. |
| The Kora section had six tabs, and half of them belonged elsewhere | Scanner is a market screener, Setups replay is a backtest, Growth is journal coaching. |
| The sidebar had 14 entries | There were 30 pages in all, several of them reachable two ways. |
| Pages are fast on the server but slow in the browser | Server render took 6 to 25 ms per page. Every page also loaded the full icon library (347 kB, 79 kB gzipped) and a Google font, both of which blocked drawing. |
| The session clock was wrong half the year | It used fixed UTC hours, so London and New York were an hour off during their summer time. |

## What changed

### Sections: 14 sidebar entries became 10

| Before | After | Why |
|---|---|---|
| Today + Dashboard | **Today** at `/` | One home page. The Dashboard's equity curve moved to Analytics, and its sessions and 1% focus moved to Today. `/dashboard` redirects to `/`, and `/today` still works. |
| Markets: Charts, All markets, Calendar | **Markets: Charts, Scanner**, with tabs Scanner · All markets · Calendar | A screener belongs with markets. Calendar and All markets are one tap away. |
| Kora: Overview, Agents, Scanner, Setups replay, Growth, Ask Kora | **Kora: Overview · Ask Kora · Atlas review** | What's left is about Kora herself. |
| Strategy Lab: 4 in the sidebar, 5 tabs | **Playbook, Build & test, Research** in the sidebar, plus tabs for Setups replay, Paper trading and Approvals | Replaying Kora's setups is research work. |
| Portfolio: Positions, Analytics, Journal | **Positions, Journal** in the sidebar, plus tabs for Analytics and Growth & lessons | Growth coaching is built from your journal. |
| `/proposals` | Still a redirect | It was already retired. |

Every page that left the sidebar is still on its section's tab strip and in Ctrl+K search. A test checks this.

### New: Since you last looked (Today)
Today compares your last visit, remembered in this browser, with now, and lists only real changes:
- your trades that closed
- Kora's plans that hit their target or stop, with the R
- line alerts that fired
- markets whose bias flipped
- the biggest moves on your scan list
- lab births
- Atlas reviews
- data incidents
- feedback that moved on

"Mark seen" resets the list. Code: `src/dashboard/since.py` and `/api/since`.

### New: Market DNA (every market's breakdown page, and a link from the chart)
How the market has actually behaved, measured from its own finished candles:
- **Activity heatmap:** average hourly range by weekday and hour, in New York time.
- **Sessions:** Asia, London and New York ranges, and each one's share of the day.
- **Timing:** which hour the daily high and low usually form.
- **Range so far:** how much of a normal day's range is usually done by this hour, and where today's range sits.
- **Daily figures:** range percentiles, trend days versus indecision days, a weekday profile, and what follows
  2–4 day streaks (with a 95% range).

A "day" is the FX trading day, 17:00 to 17:00 New York, so the Asia session isn't split across two days. The one
figure that could look like an edge (does any hour drift one way?) is tested against all 168 hours of the week at
once: a Bonferroni correction with Student-t critical values for small samples. On a random walk it finds none, and
a test checks that.

The Scanner shows each watched market's "today: range ≥ X% of days". Code: `src/analyst/dna.py`, `/api/dna/<code>`
(cached hourly) and `static/dna.js`.

### Speed
- **Icons:** pages now load only the icons Kora uses: 198 icons in `static/vendor/icons.js`, built by
  `node scripts/build_icons.js`. That's 37 kB (10 kB gzipped), down from 347 kB (79 kB gzipped). A test fails if a
  page uses an icon the bundle lacks.
- **Font:** the Inter font no longer holds the page back. Text shows straight away in the system font and then
  switches.

### Refinements
- **Today's top half:**
  - A greeting for your time of day.
  - Live session pills (time left or time to open; London and New York follow their own daylight saving).
  - The 1% focus with your streak.
  - One status bar in place of seven tiles.
- **Session clock:** DST-correct everywhere it's used (`fundamentals.sessions`).
- **Analytics:** now holds the equity curve.

## Second run-through (same day, at your request)

I walked through the pages again with full-length screenshots, looking at the pages pass 1 hadn't touched.

| Page | Problem | Change | Height (1440 px wide) |
|---|---|---|---|
| Settings | One 5,244 px scroll. The 24-switch watchlist repeats All markets, and switches sat at uneven positions. | A sticky section bar (Connections, API keys, Kora, Guardrails, Setups, Watchlist, Briefs, Notifications) that highlights where you are. The watchlist folds to one line ("Watching: …", with Edit). Every switch lines up on the right. | 5,244 → 4,028 |
| Playbook | Five identical "Not tested yet" cards when nothing has been researched. | Markets with nothing live, no forward results and no research share one "Nothing to show yet" list; each row opens its setups. Markets with results keep their full card. | 1,936 → 1,125 |
| Kora | Seven near-identical "waiting" rows for your strategies. | Strategies that are signalling show first; the rest fold into "N waiting for their next setup". | 2,524 → 2,103 |
| Every page | No quick way around. | Press **G**, then a letter, to go to a page (G T Today, G C Charts, G S Scanner, G K Kora, G J Journal …). **?** shows all shortcuts. | n/a |

I also rechecked the pass 1 code. The Market DNA drift test now uses Student-t critical values, not normal ones: with 30 bars a cell, the normal cut-off let one random cell through in the sandbox. The DNA day also changed from the calendar day to the 17:00 New York trading day, because the calendar day split the Asia session and inflated its share to 92%.

## Not done in this pass
- The Kora Overview page is still dense (regime, signals, strategies, briefs, track record and the decision log on one
  page). Splitting it needs your say on what you look at first.
- The Playbook's "Kora's lab" panel and the tab called "Paper trading" (at `/lab`) are still easy to confuse. Renaming
  the address would break your bookmarks, so the labels were left as they are.

Nothing here was measured on your PC or phone.
