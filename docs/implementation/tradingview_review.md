# TradingView reviews → Kora workspace (Jan 2027, draft 1)

You sent two reviews on 31 Dec 2026: a hands-on TradingView tour ("Kora improvements from a TradingView review") and a
documentation-based research note ("Kora | TradingView-Inspired Analysis Workspace Research"). Both said to check each
item against the repository before building. This is that check (Phase 0). Every item below is marked:

- **had**: already in Kora before this draft (file named)
- **built**: added in this draft (file and test named)
- **partial**: some of it is built; the note says what's missing
- **deferred**: not built, with the reason and what would trigger it
- **n/a**: doesn't apply to Kora (read-only, no order path: ADR-001)

Nothing here was measured on your PC. Screenshots were taken in the build container at 1440 px and 390 px (no overflow,
no JS errors), against the sandbox dashboard with simulated prices.

## Chart core (review 1 "Build first", research §1 and Phase 1)

| Item | Status | Where / note |
|---|---|---|
| Timeframes 1m to 1D | had | `templates/charts.html` (M1–D1) |
| Weekly (1W) | **built** | Built from daily bars with a Monday 00:00 UTC week (`src/ingest/resample.py`); as-of views treat a weekly bar as known only when the week closes (`src/ingest/asof.py`). `tests/test_workspace_v2.py` |
| Pin favourite timeframes | **built** | "⋯" on the timeframe bar; saved in this browser |
| Switching keeps the symbol and drawings | **built** | The timeframe changes in place (no page reload). Drawings belong to the market, so they stay. Keys 1–8 switch. A sequence guard drops answers for a timeframe you've already left (checked by fast-clicking W1 → M15 → M5 in the browser: M5 won) |
| Symbol search; "XAU" shows XAUUSD first | **built** | Ctrl+K / "/" palette over all 95 markets, pages and your strategies, ranked server-side (`src/dashboard/search.py`): exact code, then alias ("gold" = XAUUSD, not GOLDIDX), then code prefix, then name words. Watchlist/active list and recent markets lift results within a tier. Each row says "live" or "no live price". Enter opens the chart; the "Kora" tag opens Kora's read |
| Source shown, unsupported disabled with a reason | partial | Rows show live/no live price and the feed (Deriv · MT5). Markets the broker may not carry aren't flagged until MT5 reports its symbol list |
| Chart types: candles, hollow, bars, line, area | **built** | `static/chart.js` `STYLES`; one select on the toolbar; remembered |
| Heikin Ashi | **built** | Labelled on the chart "averaged bars, not real prices"; prices, levels, tools and fills always use the real bars |
| Drawing tools (trend, horizontal line/ray, rectangle, Fibonacci, measure, magnet) | had | `static/chart.js` TOOLS |
| Lock, hide, duplicate, undo/redo | **built** | Lock stops moves and deletes; Ctrl+Z / Ctrl+Y (100 steps); buttons on the tool rail and in the Objects panel |
| Drawings saved per symbol | had | `/api/drawings` |
| Object list + clear saved state | **built** | Objects panel: find (click to jump), hide, lock, delete; "All changes saved" / "Not saved: check the connection" |
| Price scale: auto, log | **built** | Log scale in View; auto/free had |
| Countdown to bar close (server candle) | **built** | Runs on the server's clock (`now` and `tf_seconds` from `/api/chart`), under the last price |
| Percent / invert scale | deferred | Low value for how you trade; add if asked |
| Indicators with remembered settings | had | 24 indicators, saved mixes, remembered in the browser |
| Fractals | **built** | "Fractals (chart only)": a pivot shows only once the two bars after it have closed. Display only; not in the strategy builder |
| Crosshair OHLC inspector | had | Header line on hover |
| Labelled tools mode; simple view | **built** | "Labels" on the rail shows tool names; View → Simple hides the advanced toolbar |
| Keep upgrade prompts out | n/a | Kora has none |
| Buy/Sell buttons, confirm orders | n/a | Kora has no order path (ADR-001, `tests/test_no_order_paths.py`) |

## Workflow (review 1 "Build next", research §2 and Phase 2)

| Item | Status | Where / note |
|---|---|---|
| Watchlist with price and change, names readable | had | Chart sidebar and All markets page |
| Multi-chart 2 and 4 with sync | **built** | `/charts/mtf`: 1–4 charts, each with its own timeframe; "Same market" or one market per chart; linked crosshair time (toggle); linked scrolling when the market is shared; named layouts saved in this browser. URL `p=XAUUSD:H4,XAUUSD:H1,…` |
| Alerts: price, line cross, candle close to the phone | had | Line alerts (`src/analyst/line_alerts.py`), Telegram |
| Alert inbox (active, fired, expired, removed) | had | Line-alert list on the chart |
| Bar replay | had | Replay on the chart (K13-a) |
| Replay: pick a start candle by date, step back | deferred | Start is "N bars back" today. Next: click a candle to start there |

## What could set Kora apart (review 1) and planning (research §4)

| Item | Status | Where / note |
|---|---|---|
| Risk-sized position tool (lots, spread) | **built** | Select a long/short drawing: lots for your risk %, money at risk and target, reward:risk before and after the spread, spread as % of the stop, the minimum-lot ceiling (`src/analyst/plan_tool.py`, `/api/size`). A one-price feed counts as "spread unknown", never zero. Display only: no order button exists |
| Setup checklists for gold and silver | **built** | Chart sidebar on XAUUSD/XAGUSD: Model A step by step (4H candle → sweep → 15m break of structure → gap), session, and Model D (your 5 AM zone) (`src/analyst/checklist.py`, `/api/checklist/<code>`). Finished 15m bars only. It says plainly that a full checklist isn't evidence of an edge |
| Session tools: London/NY shading, daily open, 9:30 NY box | **built** | Chart → Sessions: Tokyo, London, New York, daily open (00:00 UTC, as Model C), NY 9:30 box (Model B), 5 AM zone (Model D). Daylight saving handled (tested) |
| Automatic journal with snapshot, reason, win rate by setup | had | Journal (MT5 auto-fill, snapshots, setup stats) |
| Guardrails: daily loss limit, max trades, wide spread warning | **built** | Settings → Your guardrails (0 = off). Warnings on Today and on the position tool; demo trades don't count; the day is the New York day (`src/analyst/guardrails.py`). Informational: nothing is blocked or closed |
| Edits to a plan never rescore the approved signal | had | Drawings are yours and separate from Kora's plan lines (dashed, labelled) |

## Data correctness and architecture (research §3, §5, §6)

| Item | Status | Where / note |
|---|---|---|
| Canonical instrument registry | had | `config/instruments.yaml` + Deriv catalogue (`src/ingest/catalog.py`) + registry (`src/governance/registry.py`) |
| Stale / closed / unavailable states distinct | had | Feed chip, banner, learned trading hours (`src/ingest/sessions.py`) |
| Closed-bar semantics, no future bars in replay | had | As-of view (S7.02), replay hides future bars |
| Render only visible bars, incremental candles | had | `chart.js` draws the visible range; `src/ingest/history.py` |
| Race-free symbol/interval switching | **built** | Sequence guards on the chart and on each multi-chart pane |
| Accessibility | partial | Focus rings, aria labels on new controls, keyboard shortcuts with on-screen equivalents. A data table alternative for candles is deferred |
| Lightweight Charts library | deferred | Kora's own canvas engine already covers panning, drawings and overlays; switching engines would lose the drawing layer for no measured gain |

## Research engine and machine learning (your "improve everything" request)

| Item | Status | Where / note |
|---|---|---|
| Deflated Sharpe ratio | **built** | Every lab birth records the chance its holdout result beats the luckiest of the N holdout tests in that run, allowing for skew and fat tails (`src/governance/overfit.py`). Shown on the Playbook. Below 0.95 is written into the experiment registry as a warning. It does not gate births yet: that is your call |
| Probability of backtest overfitting (PBO, CSCV) | **built** | Each lab search measures how often its best discovery idea lands in the bottom half on the other half of the data. Shown on the Playbook as the lab's overfitting risk |
| Feature importance for the context model | **built** | Permutation importance on held-out setups; Research → "Which features does it actually use?" |
| Gate births on the deflated Sharpe | deferred | Would change which strategies are born. Decide after a few runs show the numbers |

## Not done in this draft

Percent/invert scale, replay start by clicking a candle, a candle data table for screen readers, and gating births on
the deflated Sharpe. The live walkthrough the research note asks for (your data, your PC, your phone) is still yours to do
after updating.
