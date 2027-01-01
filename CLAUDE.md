# CLAUDE.md: Kora / Trade-Analysis-Agent handoff

This file is the full memory of the project up to Dec 17, 2026. The chat that built it has been deleted, so
treat this file as the source of truth for who the user is, what they asked for, what was built, why, and
what was found. Read it all before changing anything.

---

## 1. What Kora is (and the one rule that never bends)

**Kora** is an autonomous market-**analysis** agent with a personal trading hub (the "Kora Terminal" dashboard).
- She watches the user's instruments and finds entries.
- She does technical and fundamental analysis, and runs research, backtests and forward tests.
- She invents and retires her own strategies (the "lab").
- She coaches from the journal.
- She sends briefs and alerts to Telegram.

**Kora NEVER places, modifies or closes a trade.** Not from the service, the dashboard, Telegram or any script.
MT5 access is read-only. Position advice ("hold / take partial / close") is advice only. The old order functions
were removed in Dec 2026 (ADR-001, `docs/governance/adr.md`), and `tests/test_no_order_paths.py` fails if any come
back. Do not revive execution.

**Policy P1 (Dec 2026, `src/governance/`, `docs/governance/README.md`):**
- **When a setup reaches the live account:** only when the setup-on-market scope's *fresh* forward record on the shared
  simulator `sim-1.0` passes the qualification gates, **and** the user approves it in the hub (Strategy Lab → Approvals).
- **Kora's powers:** she may qualify, quarantine and demote, but never promote or approve.
- **Decisions:** every candidate gets a fail-closed decision (`cand["decision"]`). Only `actionable` decisions alert or
  appear in the brief's live section.
- **Evidence:** legacy (pre-sim-1.0) results never count.
- Never re-enable auto-promotion.

**Honest UI rule:** every number, chip and gauge must be backed by real data. If data doesn't exist yet, say so.
Simulated data exists only behind `KORA_DATA_SOURCE=sim` and is labelled on every screen. Never fabricate
results, and report bad backtests honestly. The user explicitly values brutal honesty.

---

## 2. The user

- **Name:** JoWayne. Kora calls him by name. The settings key `user_initial` is "D".
- **Location:** Jamaica (Jamaica time = New York winter time, UTC-5, no DST).
- **PC:** Windows 10 laptop.
  - Repo: `%USERPROFILE%\Trade-Analysis-Agent`. In Git Bash that is `~/Trade-Analysis-Agent`.
  - Shells: Git Bash (MSYS2 UCRT64) and PowerShell.
- **Python:** always `py -3.13` (64-bit 3.13 from the Microsoft Store).
  - A 32-bit Python 3.14 is also installed. Don't use it: the MetaTrader5 package needs 64-bit.
  - pip installs to the user site because the normal site-packages isn't writeable.
  - A long-path error once blocked the `anthropic` install. Settings has a "Test Claude" button and `doctor.py` checks it.
- **Broker:** Deriv. There are two MT5 terminals, both running at once:
  - **Live:** DerivSVG-Server, `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` (`MT5_PATH`).
  - **Demo:** Deriv-Demo, `C:\Program Files\MetaTrader 5 Demo\terminal64.exe` (`MT5_DEMO_PATH`).
  - Account numbers are known. **Never write account numbers, the user's email, or secrets into repo files,
    commits, PRs or published docs.**
- **Equity:** the live account is very small (about $1.51 at one doctor run). This is why small-account growth mode exists.
- **Focus instruments (default watchlist):** XAUUSD, XAGUSD, V75 (Volatility 75 Index), BOOM1000, CRASH1000.
  The user can add or remove instruments from the watchlist in the hub.
- **Preferences:**
  - Free solutions first.
  - Premium, Apple-like, uncluttered UI, organised like TradingView or better.
  - Fewer, better notifications.
  - Brutally honest but risk-taking advice. Kora should tell him when to scalp vs swing, and aim for 2:1.
  - Kaizen: Kora's personal standard is "1% better each day".
- **How he trades:**
  - Enters on M5/M15 and reads the whole chart on M30/H1 (gold: 4H → 1H → 15M).
  - Likes stacking several small positions, though it sometimes hurts him.
  - His main weakness, in his words: he gets the direction right but stays in too long and gets stopped on the reversal.
  - He stays out when he has missed a setup that is still running.
  - He does his weekly audit and setup hunting on **Sunday evening**.
- **Remote access:**
  - Tailscale on the PC (`tailscale serve --bg 5000`) gives a private `https://…ts.net` address on his phone.
  - Oracle Cloud failed twice (out of capacity), so that route was abandoned.
  - A Windows VPS is the next step if he wants Kora running with the PC off.
  - `install_autostart.bat` starts live MT5, demo MT5, the Kora service (after a 60 s wait), the dashboard and the demo reader at Windows log-in.
  - Kora keeps the PC awake (`keepawake.py`, `KORA_KEEP_AWAKE`). Power settings: never sleep when plugged in, lid close does nothing.

### Commands the user runs (Git Bash)
```bash
cd ~/Trade-Analysis-Agent
py -3.13 scripts/run_kora.py          # window 1: the Kora service (analysis, alerts, Telegram, briefs)
py -3.13 scripts/run_dashboard.py     # window 2: dashboard at http://127.0.0.1:5000
py -3.13 scripts/sync_agent.py --demo # optional: demo account reader
py -3.13 scripts/doctor.py            # diagnose MT5 / Deriv / Claude / Telegram
py -3.13 scripts/train_kora.py        # calibrate setups on history (train_kora.bat)
```
- **Updating:** `update_kora.bat` stops Kora, runs `git pull --ff-only` on `BRANCH`, pip-installs and restarts Kora,
  the dashboard and the demo mirror.
- **`BRANCH` in `update_kora.bat` is `claude/nifty-cerf-oqqv2t`.** If PR #1 is merged and work moves to `main`,
  change that line (and tell the user), or his updates silently stop.

When giving the user commands: put each one in its own `bash` block, use `py -3.13`, and give Git Bash paths.
He pastes errors back verbatim, so read them carefully.

---

## 3. Security and git rules (from the session, keep them)

- **Secrets:**
  - Never ask the user to paste API keys or secrets into chat.
  - The Anthropic key is already in `.env` on his PC ("The API key is in the .env").
  - `request_credential` cannot be used for Anthropic hosts.
- **Never commit** any of these (all gitignored; keep it that way):
  - `.env`
  - `data/trades.db`, `data/candles.db`, `data/*.db`, `*.db-shm`, `*.db-wal`
  - `data/journal_shots/`
  - `backups/`
  - `sync_agent.log`, `*.log`, `kora.log`
- **The repo is public.** No account numbers, emails, hostnames with secrets or tokens in any committed file.
- **No model identifiers** in commit messages, PR titles/bodies or code comments.
- **Commit trailer:** end every commit message with:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: <the current session URL>
  ```
  The trailer may be updated by the harness. Follow whatever attribution the current session's system reminder gives.
- **Branch:** `claude/nifty-cerf-oqqv2t`. **PR:** https://github.com/TrexxHead/Trade-Analysis-Agent/pull/1 (open, draft,
  last feature commit `d804147`). Recommendation given: merge PR #1 before the next big update, or keep working on the
  same branch so `update_kora.bat` keeps working.
- Push with `git push -u origin <branch>`.

---

## 4. Running and testing (in this Linux container)

```bash
pip install -r requirements.txt           # requirements-optional.txt has extras
python3 -m pytest -q                      # 586 tests after the Jan 1 platform pass (572 after the workspace draft), about 70 s
python3 scripts/run_dashboard.py --port 5000
KORA_DATA_SOURCE=sim python3 scripts/run_kora.py   # sandbox: no MT5 here, use sim or the Deriv feed
```
- MetaTrader5 is Windows-only. Code must import it lazily and degrade gracefully.
- The PC is Windows: every text read/write names `encoding="utf-8"` (Windows defaults to cp1252; `tests/test_bench.py`
  checks it). Never import Unix-only modules (`resource`, `fcntl`, `pwd`...) at the top of a file
  (`tests/test_bench.py` fails if one appears), and close SQLite connections before deleting temp folders.
- SQLite allows one writer at a time. Never keep a write transaction open across long work (the lab, research,
  network calls): commit each ledger write. In Dec 2026 the lab's experiment ledger committed only at the end of a
  12-minute run, so the service's feed write failed with "database is locked" every tick and no alerts, briefs or
  Telegram went out. `tests/test_db_locks.py` guards this. The service loop now logs one "database busy" line a
  minute and keeps going. Only one Kora service runs per PC (`src/ops/instance.py` holds local port 47615;
  `KORA_ALLOW_SECOND=1` skips the check).
- Test any MT5 logic against stand-ins.
- Playwright and Chromium are available for dashboard screenshots. Check desktop and mobile widths for overflow and JS errors.
- Use `db.get_connection(path)`. There is no `db.connect`.

---

## 5. Architecture map

**Stack:**
- Python with no numpy or scikit-learn: everything is pure Python, deliberately.
- Flask + Jinja dashboard served by waitress. Vanilla JS with canvas charts (`static/chart.js`, `structure.js`,
  `builder.js`, `kora_assist.js`, `kora.js`, `sw.js` PWA).
- SQLite in WAL mode:
  - `data/trades.db` holds the kv table, trades, analyses, quotes, `kora_plans`, `paper_trades`, journal and more.
  - `data/candles.db` is the growing local candle store.
- asyncio service.

**Data sources (`src/live/sources.py`, `src/ingest/`):**
- **MT5** via the MetaTrader5 package (read-only): quotes, positions, balance, history and chart snapshots.
  - With `KORA_DATA_SOURCE=auto`, Kora checks for MT5 every minute and switches to it when it is up.
  - It falls back to the Deriv public WebSocket after 2 minutes of MT5 being down.
  - If `MT5_PATH` points at a missing file, the error lists the installs found. `KORA_MT5_PATH_LOCKED` exists.
- **Deriv** public WebSocket gives prices and candles only, no account data. `DERIV_APP_ID`, `DERIV_WS_URL`.
- **MetaApi** is optional and legacy. Its import must stay lazy: a missing `metaapi_cloud_sdk` once crashed `doctor.py`.
- `sim` is for the sandbox.
- Free Deriv history depth: H1/H4 about 1 year; M15 about 7–10 months; M5 about 2.5–3.5 months.

**Packages:**
- `src/analyst/`, Kora's brain:
  - `service.py` is the `KoraService` loop.
  - `engine.py`, `setups.py`, `calibration.py`, `playbook.py`, `autopilot.py`, `research.py`, `rules.py` and `smc.py`
  - `strategies.py`, `strategy_fixes.py`, `strategy_watch.py`, `library.py`, `refine.py`, `context_model.py`
  - `small_account.py`, `sizing.py`, `briefing.py`, `evening.py`, `follow.py`, `spreads.py`, `notify.py` and `telegram_bot.py`
  - `position_watch.py`, `journal.py`, `coach.py`, `tutor.py`, `knowledge.py`, `memory.py` and `growth.py` (Kaizen)
  - `style.py`, `llm.py`, `fundamentals.py`, `indicators.py`, `ta.py`, `technical.py`, `structure.py`, `ltf.py`
  - `snapshot.py`, `paper.py`, `keepawake.py`, `backtest.py`, `config.py`
- `src/store/`: `db.py` (schema, kv_get/kv_set, record_plan), `candles.py` and `accounts.py` (live/demo).
- `src/ingest/`: `deriv.py`, `metatrader.py`, `mt5_local.py`, `mt5_snap.py`.
- `src/live/`: `sources.py`, `sim.py`.
- Legacy packages: `src/backtest`, `src/strategy`, `src/analysis`, `src/reports`.
- `src/dashboard/`: `app.py` and its templates.

**Other directories:**
- `config/instruments.yaml`: 24 instruments, with timeframes D1 220 / H4 300 / H1 400 bars, `execution_timeframe` H1,
  and the default watchlist.
- `config/rules.yaml` and `config/strategy.yaml`.
- `mql5/KoraSnap.mq5`: an MT5 EA that saves real chart screenshots for alerts and briefs.
- `deploy/`: Linux cloud scripts (`setup_cloud.sh`, `update.sh`, `backup_db.sh`). Cloud mode plus `scripts/sync_agent.py`
  pushes PC data to a server with `KORA_CLOUD_URL`/`KORA_SYNC_TOKEN`. It is built but not used, because Oracle had no capacity.

**Docs:**
- `README.md`
- `docs/alerts_setup.md`, `docs/remote_access.md`, `docs/cloud_setup.md`
- `docs/research.md`, `docs/xauusd_strategy_research.md`
- `docs/improvement_checklist.md`, `docs/dashboard_feature_research.md`, `docs/kora_roadmap.md`

**Dashboard pages** (Jan 2027 layout: 10 sidebar entries, the rest are tabs; `NAV_GROUPS` / `TAB_SETS` in `app.py`):
- **Today:** `/` (home; `/today` still works, `/dashboard` redirects here)
- **Markets:** `/charts` (plus `/charts/mtf`), `/scanner` with tabs `/markets` (All markets) and `/calendar`
- **Kora:** `/kora` with tabs `/insights` (Ask Kora) and `/agents` (Atlas review); `/kora/<code>` is a market's
  breakdown, including Market DNA
- **Strategy Lab:** `/playbook`, `/strategies` (Build & test), `/research`, with tabs `/backtests` (Setups replay),
  `/lab` (Paper trading) and `/governance` (Approvals)
- **Portfolio:** `/positions`, `/journal`, with tabs `/analytics` (now holds the equity curve) and `/growth`;
  sub-pages `/trades`, `/mistakes`, `/pnl-calendar`
- **System:** `/settings` with tabs `/data` and `/knowledge` (Feedback); `/proposals` is a redirect; `/logout`
- **Behaviour:**
  - A red banner on every page says why prices aren't live (service stopped, feed failing, or MT5 disconnected).
  - `DASHBOARD_PASSWORD` protects remote access.
  - Anything custom the user makes (for example a named strategy) must be usable everywhere: you click its name in backtests and it runs.

**Service cycle, every `interval_minutes` (15):**
1. Pull candles and quotes.
2. Record spreads.
3. Run `analyse_instrument` per market.
4. Calibrate.
5. Run the context judge.
6. Size (precision and fit).
7. Record plans.
8. Resolve plans: TP1/SL/expired, plus follow-through auto-match and resolve.
9. Scan the user's strategies.
10. Watch positions.
11. Send alerts.
12. Send briefs or the night/weekly brief when due.
13. Run the autopilot when due.

Telegram polling runs alongside.

**Key kv keys:**
- `settings`, `context_model`, `weekly_snapshot`, `spread_log`, `brief_suggestions`
- `strategy_backups`, `fix_*_done` (one-time migrations)
- Playbook and autopilot state

---

## 6. Features and the decisions behind them

### Setups, calibration, grades
- Five detectors in `setups.py`: trend_pullback, breakout_retest, range_reversion, liquidity_sweep, session_breakout.
  Each emits a full plan: entry, SL, TP1/TP2, RR, confluence, objections, trigger and invalidation. A Boom/Crash
  spike-direction penalty applies.
- **Calibration** (`calibration.py`):
  - Causal, bar-by-bar replay with no lookahead and conservative fills (the stop is checked before the target).
  - LIMIT_FILL_BARS=6, MAX_HOLD_BARS=48.
  - Hit rate and expectancy are tracked per instrument, setup and direction.
  - Confidence shrinks toward the prior (`calibrate_confidence`). `resolve_plan` resolves live plans.
- **Grades:** A ≥70, B 55–69. Every A/B plan is recorded in `kora_plans` and resolved later against real candles,
  so Kora's forward track record is separate from her backtested one.
- **The "conviction score"** measures bias strength. It is not a count of entries: it can be high with zero setups.
  The user asked about this once.

### Playbook (`playbook.py`): Live / Training / Off per setup per instrument
- **Setup keys:** `my:<id>` (the user's strategies), `res:<preset>` (research presets) or a built-in setup id.
- **Promote:** n ≥ 30 forward signals and average R ≥ +0.15 (PROMOTE_N/PROMOTE_R).
- **Demote:** negative after 20 (DEMOTE_N), or 6 losses in a row (DEMOTE_STREAK).
- Only **Live** setups send alerts. Training ones build a record silently (paper-tracked), with no alerts and no capital.
- This came from the user's own instinct to "condense, don't capitalise on everything at once".

### Kora's lab (`autopilot.py`, page `/lab`)
Kora invents strategies from the rule DSL and families, then tests them through a funnel:
- **Discovery → robustness → validation → holdout.** The holdout carries the only confidence that counts.
- **Birth:** confidence ≥ BIRTH_CONF 0.90 (raised from 0.80 in Dec 2026 after a null battery birthed noise at 0.80), judged after the whole run with a haircut for every holdout test, and MIN_HOLDOUT_N 15. Families are de-duplicated.
- **After birth:** forward test, then graduate or retire.
- **Auto-promote** respects the user's manual playbook choices from the last 14 days.
- **Settings:** `autopilot {enabled, auto_promote, budget_minutes 12, every_hours 24}`.
- **Run logs** keep name lists: born, graduated, retired and promoted (5 max each).
- **Last real run:** 1,840 ideas → 211 passed discovery → 190 robust → 74 validated → **2 born, both CRASH1000 M5:**
  - a 10-bar breakout: holdout +0.63R over 108 trades
  - an RSI(2) idea: holdout +0.84R over 69 trades

  Both are in forward test.

### Research (`research.py`, `library.py`, `rules.py`, page `/research`)
- Walk-forward plus bootstrap confidence (P(mean ≤ 0)). Presets are tested per trading style: scalp M5, intraday M15/H1, swing H4.
- **Cross-reference rule:** integrate something only at ≥65% confidence, checked against reliable sources and
  non-negotiables. Internet trading claims are often misleading.
- **The rule DSL** (`rules.py`) runs the Build & test strategy builder. Indicators, operators (`crosses_above`, `within`
  and others), stops (swing, ATR, pct, max_atr), exits (fixed_r, trail, time) and filters (session, chop, max_ext,
  cooldown) are all handled.
- **Research universe:** `research_universe` (EURUSD, GBPUSD, USDJPY, XPTUSD, US30, NAS100, BTCUSD) plus the
  watchlist. A USD basket (USDIDX) is used as a proxy.
- **Results so far (honest):**
  - **XAGUSD mean reversion** was the only family to pass out-of-sample early on (about 86–88% confidence).
  - **Gold NY 8:20 box (Model B)** came out at +0.18R, but on only 23 trades.
  - **Gold trend setups** are unproven (15–22%).
  - **Boom, Crash and V75:** nothing passed in the style research. On synthetics, chart patterns have little to work
    with because Deriv's process generates the price.
  - Per-style bests included XAGUSD MACD + 200 EMA H1 (+0.62R over 23 trades) and Ichimoku H1 on gold (+0.28R over 42).
    All were small-sample and none passed.

### Structure / SMC entry models (`smc.py`)
Built from the user's TikTok PDF of XAUUSD/XAGUSD entry models:
- **A:** 4H sweep → 15m break of structure (BOS) → limit in the 15m fair value gap.
- **B:** NY "one box" opening range: 09:30, or the 8:20 COMEX open. The first 5m close outside triggers a limit on the retest.
- **C:** daily open → 1H sweep → 1H BOS → limit between the break and the open.
- **D:** the user's XAUUSD daily strategy (below).

All are causal, with limits that must actually be touched, the spread charged, and the stop checked before the target.

### Chart (`/charts`)
- **Movement and tools:** free-flowing pan and zoom, drawing tools, saved indicator mixes and templates.
- **Fullscreen:** fits the screen, with a reset button for free movement vs snapping back to the current price.
- **Structure overlays** are toggleable and stack on each other: supply/demand zones, CHoCH/BOS, FVG types and labels.
- **Trade markers:** blue for buys and red for sells, with thin white borders.
- **Kora on the chart:** a small Kora icon toggles her plan and opens chat. She can explain or teach, and the user can
  box an area of the chart to ask about it.
- **Kora button:** movable floating button, with chat docked to the side so it doesn't cover the chart.

### The user's own strategies (Strategy Lab, `strategies.py`, `strategy_fixes.py`)
The user can choose per instrument: his strategy vs Kora's analysis (`modes`, `active_strategy`). Saved strategies can
be switched, and all of them are scanned live every cycle (`strategy_watch.py`). Signals carry "Kora's take" and are
forward-tested.

1. **Boom/Crash "EMA cross + Stoch zones"** (`ema_stoch_bc`):
   - **Indicators:** EMA 14/50 cross on close; Stochastic (1,1,1) with a 10 EMA inside it; 20 is the buy zone, 80 the sell zone.
   - **Entry:** the 2nd candle after the cross must close beyond the EMAs.
   - **Direction:** both ways; he reads the general direction.
   - **Timeframes:** enter on M5/M15, read the chart on M30/H1.
   - **Exits:** he hasn't settled on exits, so several are offered (ema_trail by default, fixed 1R/2R, zone, time,
     scale = half off at 1R plus a trail). He wanted radical and conservative take-profit ideas.
   - **Variant:** Kora's `ema_stoch_drift_m5` trades only with the drift (sell Boom, buy Crash).
   - **Results:** negative as set up in testing; a trailing exit tested better.
2. **"Volatility 75 - Intraday (SCALP)"**, the ATG Traders method (`atg_v75_scalp`):
   - **Indicators (M5):** price crosses the 60 EMA and the MACD bars (12/26, signal SMA 2) cross zero the same way.
   - **Entry:** both crosses within 3 candles, checked at the close.
   - **Added for testing:** swing stop over the last 6 candles, 2R target, 36-bar max hold.
   - **Refinements (too-late, chop, cooldown):** left OFF because they tested worse.
   - **Results:** about breakeven out-of-sample (+0.02R over 127 trades), so it stays in Training.
3. **"XAUUSD Daily · 5 AM 4H range"** (`xau_daily_5am`, Model D, `smc.zone_today`, `/zone`):
   - **Zone:** mark the **wicks** of the 4H candle that opens at 05:00 **New York**. That is 05:00 Jamaica in winter.
     In summer, NY time keeps tracking the same OANDA/TradingView candle; a "05:00 Jamaica" summer candle isn't real
     and tested at −0.40R.
   - **Bias:** a 4H **close** outside the zone sets the day's bias. Wicks back in (fakeouts or retests) don't change it.
     A close inside means wait.
   - **Reading and entry:** read the 1H around the edge, then enter on 15M.
   - **Entry mode:** the user chose a **limit order on the retest** of the broken edge. It tested +0.11R vs +0.04R for
     waiting on a 15M close back out.
   - **Other rules:** stop beyond the far side of the zone, 2R target, no new entries after 17:00 NY, one trade a day.
   - **Bodies vs wicks:** the user asked whether marking the zone with candle bodies was more profitable. Wicks were kept.

### Context filter / meta-labelling (`context_model.py`)
- **Model:** pure-Python logistic regression on 14 causal features:
  - trend_agree, htf_agree, adx, volatility, squeeze, stretch, rsi_side
  - rr1, stop_atr, rule_score, limit_entry
  - asia, london, new_york
- **Training:** a 70/30 time split, pooled and per instrument. Retrained in `refine.retrain`. Forward samples come from
  `kora_plans.context`.
- **Enabled only if all hold:** kept n ≥ 30, lift ≥ 0.05R and Welch t ≥ 1.5. Otherwise it runs in **shadow mode**
  (adj 0) and nothing is shown as confluence.
- **Real result:** 12,130 setups across 10 markets showed **no reliable lift** (best was CRASH +0.096R at t 1.2), so
  it runs in shadow mode.

### Stop slippage
- 0.05 ATR is charged on stop fills everywhere: `rules.SLIP_ATR`, `smc.run(slip_atr)` and `calibration.SLIP_ATR`.
- It was added after a noise test exposed a stop-fill bias.
- **After slippage, the built-in setups average about −0.10R.** This is an honest, important finding.
- Parity tests pass `slip_atr=0.0`.

### Small-account growth mode (`small_account.py`, `growth_mode` setting)
- **Problem:** the user had few suggestions because of small equity. The root cause was the min-lot vs `max_risk_pct`
  tradability filter.
- **Precision entries:** lower-TF confirmation with a tighter stop sized to `max_risk_pct` (3%). Targets stay the same.
  The minimum stop is 0.5 × the lower-TF ATR.
- **Fit:** each setup is marked full / precision / unfit.
- **Equity ladder** (🪜 line): 50 / 100 / 250 / 500 / 1k / 2.5k / 5k / 10k / 25k / 50k / 100k.
- **Risk-step advice:** +0.25% up to a 2% cap, floor 0.5%, **suggested only, never automatic**.
- **Sizing is display-only.**

### Briefs (`briefing.py`, `evening.py`, `follow.py`, `spreads.py`)
- **Schedule:**
  - Mon–Sat at 07:00 and 13:00: morning and afternoon briefs.
  - Mon–Fri at 20:00: the **night brief**.
  - **Saturday at 20:00: the weekly recap** (for his Sunday planning).
  - **No briefs on Sunday** (`rest_days [6]`).
  - FX, metals and indices are excluded while their markets are closed (Fri 21:00 – Sun 22:00 UTC).
- **Daily briefs are action-first:**
  - Dated header and session line.
  - **Live account first:** up to 3 setups with full details, evidence, valid-until time, a news-within warning, fit or
    precision, and a spread line.
  - **Demo suggestions:** up to 4, for untested setups worth gathering data on. Kora's own lab strategies are flagged.
  - **⏳ WATCH lines:** "if price does X by Y" (max 6).
  - Then positions, news and the gold zone.
  - **Footer:** "👆 Took one? Tap live / demo / skip".
- **Night brief:** adds "🧭 WHERE TODAY'S MOVES CAME FROM":
  - Which session did the work and which gave back.
  - The biggest hour, matched to a calendar event.
  - The dollar basket.
  - Spike counts on Boom/Crash. Synthetics are marked as having no news drivers.
- **Weekly recap:** covers playbook and lab changes, proven edges, "1% better", Kora's progress and 🎯 follow-through,
  **only when they changed** (compared against `weekly_snapshot`). It ends with the next-week map, the calendar and
  Sunday setups. The user explicitly moved these sections out of the daily briefs.
- **Follow-through:** inline Telegram buttons (`f:<id>:l|d|s|u`) log a suggestion as taken live, on demo, skipped or
  undone. Trades are also auto-matched (same market and direction, within 12h, open within 0.6 × the stop distance)
  and resolved on H1. Shown on `/growth`.
- **Spread line:** "Spread 0.60 now · usually 0.20 at 14:00 UTC · 12% of the stop", with ⚠ at ≥10%.
- **Sending:** `briefing.send()` builds, sends, records follow items and sends the buttons. Use it everywhere: the
  service, `scripts/send_brief.py`, `/api/brief` and `/api/evening`.
- **Preview builds must use `save=False`,** otherwise they overwrite the weekly snapshot.
- **Formatting:** succinct, organised, uncluttered, with no lost detail. The most important details are in bold.

### Alerts, Telegram, position manager
- **Focused mode** (default):
  - Only Live playbook setups alert.
  - Max 4 setup alerts a day.
  - 6h cooldown per market and direction.
  - Quiet hours 22:00–07:00, except close-now calls.
  - No repeat alerts every scan. The user complained about noise.
- **Position manager** (`position_watch.py`): messages only when the advised next step changes (hold, take early
  profit, partial, close) because of a meaningful market shift. It never spams.
- **Telegram bot:** a personal assistant chat grounded in the whole platform, including lower-timeframe reads
  (`ltf.py`). Commands:
  - `/brief`, `/report` (night brief), `/week`, `/lab`, `/zone`, `/ltf`
  - `/positions`, `/strategies`, `/mute`, `/unmute`, `/help`
- Polling uses `allowed_updates` ["message", "callback_query"] and accepts only the configured chat.
- **Other channels:** ntfy, email (SMTP), webhook (Discord/Slack).
- **Snapshots:** alerts and briefs can include the real MT5 chart (KoraSnap EA) alongside Kora's platform chart.

### Journal, coaching, Kaizen, Kora's character
- **Journal:**
  - Rich template: execution fields auto-filled from MT5, plus the user's own inputs (preset options or free text).
  - A setup list with many named options.
  - Extras: how many times the stop was moved, Kora's bias at entry next to his when they differ, and Kora's
    suggested setup and timeframe at that time.
  - Each trade has a snapshot, a "view on chart" link and an "Ask Kora" review that can be saved to the entry.
  - Live and demo trades are badged.
- **Kaizen growth engine** (`growth.py`, `memory.py`, `coach.py`, `knowledge.py`): Kora learns from each trade, the
  journal, the user's habits and chats. The growth is visible across the platform (`/growth`, briefs, the weekly recap).
- **Kora's character:** dark-skinned, welcoming and attractive. Since Dec 31, 2026 her avatar is the user's own
  portrait image (`static/brand/kora-avatar-256.webp`, 512 px PNG for Telegram's BotFather), drawn by
  `_kora_avatar.html` everywhere (sidebar, chart button, chat). Her mood shows as the glow around the ring
  (`#kora-avatar[data-mood]`: content/joy mint, concerned amber, sad red); the old SVG face with animated mouth is gone.
- **Brand (Dec 31, 2026):** "KORA TRADING" logo from the user (mint `#33d9b7`, teal `#0f8778`, navy `#08101f`; CSS
  `--brand`, `--brand-deep`, `--brand-navy`). `static/brand/`: logo, wordmark (sidebar), K mark; app icons and
  `favicon-32.png` are the K on navy. Page titles and the PWA say "Kora Trading". The UI accent (lime `--g`, also used
  for gains) was left as it was.
  - **Voice:** brutally honest, a risk-taker like the user, and directs him to scalps vs swings.
  - **Rules:** aims for 2:1 and follows Kaizen.
  - **Style module:** `style.py`.
- **AI** (`llm.py`): Haiku by default (`KORA_MODEL_FAST`), with Sonnet (`KORA_MODEL_DEEP`) only for complex work, to
  save tokens. Settings has a Claude status row and a Test button. `llm_narratives` is off by default.

### Live and demo accounts
- `accounts.py` keeps live and demo separate. The demo comes from `MT5_DEMO_PATH` via `sync_agent.py --demo` or `run_demo_mirror.bat`.
- `learn_from_demo` is True: Kora uses the demo for testing and journalling, and the demo is always labelled.
- The dashboard shows when the live balance was last updated, and warns if Kora is reading the wrong terminal.

---

## 7. Settings defaults (`src/analyst/config.py` DEFAULT_SETTINGS)
```
interval_minutes 15; alert_threshold 65
notify {setups, snapshots, mt5_snapshots, watch False, news, risk, structure False, positions, my_strategies,
        focused, quiet, quiet_start 22:00, quiet_end 07:00, max_setups_day 4, cooldown_hours 6}
brief {enabled, times [07:00, 13:00], weekdays_only False}; evening {enabled, time 20:00}; rest_days [6]
llm_narratives False; watchlist None; custom_instruments []; setups_off {}
risk_pct 1.0; min_rr 2.0; appetite bold; learn_from_demo True
research_universe [EURUSD, GBPUSD, USDJPY, XPTUSD, US30, NAS100, BTCUSD]
autopilot {enabled, auto_promote, budget_minutes 12, every_hours 24}
max_risk_pct 3.0; growth_mode True; auto_tune True; strategies None; modes {}
research_live True; active_strategy {}; user_initial "D"; pnl_mode "usd"
market_lists {}; scan_list None; all_markets_history True
```
Settings are stored in kv `settings` and edited at `/settings` through `/api/settings`. Line 42 of `config.py` has some
jumbled old comments; they are harmless.

## 8. Environment variable names (values live only in the user's `.env`)
- **Claude:** ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_PROFILE, KORA_MODEL_DEEP, KORA_MODEL_FAST
- **Atlas (OpenAI):** OPENAI_API_KEY, KORA_ATLAS_MODEL
- **Kora and dashboard:** KORA_DATA_SOURCE, KORA_KEEP_AWAKE, KORA_ALLOW_SECOND, KORA_INSTANCE_PORT, KORA_PUBLIC, KORA_CLOUD_URL, KORA_SYNC_TOKEN,
  DASHBOARD_PASSWORD, DASHBOARD_PUBLIC_URL, FLASK_SECRET
- **MT5:** MT5_PATH, MT5_DEMO_PATH, MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, KORA_MT5_PATH_LOCKED
- **Deriv and MetaApi:** DERIV_API_TOKEN, DERIV_APP_ID, DERIV_WS_URL, METAAPI_ACCOUNT_ID, METAAPI_TOKEN
- **Backups and health:** KORA_BACKUP_KEY, KORA_BACKUP_OFFSITE_DIR, KORA_HEARTBEAT_URL
- **Alerts:** TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, KORA_TELEGRAM_CHAT, KORA_WEBHOOK_URL, NTFY_SERVER, NTFY_TOPIC
- **Email:** BRIEF_EMAIL_TO, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD
- **Feedback mirrors (optional, off by default):** NOTION_TOKEN, KORA_NOTION_DB, KORA_SHEET_ID, GOOGLE_SHEETS_TOKEN
- **Release figures (optional, free):** BLS_API_KEY (raises the BLS limit from 25 to 500 requests a day)

The user's `.env` once had duplicate `MT5_PATH` lines, and the later, wrong one won. If MT5 won't connect, suspect that first.

---

## 9. Honest state of the edge (tell the truth about this)
- **Built-in setups:** about −0.10R average after slippage. They are not an edge.
- **Context filter:** no reliable lift yet, so it runs in shadow mode.
- **Lab:** only 2 born strategies, both CRASH1000 M5, in forward test.
- **Synthetics (Boom, Crash, V75):** chart patterns mostly fail.
- **The user's own strategies:** in Training, not proven.
- **XAGUSD mean reversion:** the one early out-of-sample pass.
- **Economic calendar (ForexFactory):** has forecast and previous figures but **no "actual" figures**, so Kora can't
  react to the release itself.
- **Audit doc** (full history, limitations, ML bottlenecks, market evaluation, UX and chart review, the autonomy plan):
  https://claude.ai/artifact/U64i8eN4AjtPbDPRyMdYMX (Claude Doc "Kora platform audit").

## 9b. Stage 1 governance (Dec 2026)
- **New packages:**
  - `src/sim/engine.py`: the shared cost-aware simulator.
  - `src/governance/`: `policy`, `decision`, `gate`, `ledger`, `lifecycle`, `evidence`, `forward`.
  - `src/ops/`: `backup` and `health`.
- **New scripts:** `scripts/backup_kora.py` and `scripts/kora_audit.py`.
- **New page and endpoints:** `/governance` (the Approvals tab), `/api/governance` (JSON only, reason required),
  `/api/decisions`, `/healthz`.
- **Telegram:** `/status` is read-only; approvals never happen from chat.
- **Still to do:**
  - K02 is done in code (Dec 18): `rules.simulate`, `smc.simulate`, calibration replay, the lab and rule paper trades
    all fill on sim-1.0 (market orders at the NEXT bar's open, R against the planned risk). The old models remain only
    as `simulate_legacy` / `engine="legacy"` for comparison; old results show a "Legacy result" tag.
    `tests/test_sim_consumers.py` checks every consumer gives the identical fill. Still to do on the PC:
    `py -3.13 scripts/rerun_sim.py` (read-only before/after report), then a retrain.
  - K03/K06 done in code (Dec 18): finished bars only (`src/ingest/quality.py`), candle quality and coverage,
    incidents, rule-version and instrument registries, spread observations, trade↔signal links
    (`src/governance/registry.py`). The new page `/data` ("Data health", a tab next to Settings) shows them. An automatic
    Deriv fallback makes decisions watch-only. Approvals is now in the Strategy Lab tab strip.
  - K05 (Notion / Sheets) needs the user's approval of the accounts and data scope first.
- **Backlog and audit:** `docs/governance/`.

- **K05 feedback (Dec 18):** `src/feedback/` (store, outbox, adapters, inbound, provision). Buttons next to decisions,
  positions, the journal and the chart; `/feedback` and alert buttons on Telegram; the Feedback page `/knowledge`.
  Notion/Sheets mirrors are built and mock-tested only. They stay OFF (`feedback_sync.enabled`) until the user approves
  the workspace or sheet and the data scope. See `docs/feedback_sync.md`; the dry run is `scripts/feedback_sync.py --plan`.
- **K07 + K10 (Dec 18):**
  - `src/governance/robust.py`: day-clustered SE and effective n, day-block bootstrap, Student-t tail, `conservative_p`
    (the worse of bootstrap and clustered t), walk-forward with purge/embargo.
  - `src/governance/experiments.py`: experiment registry (`exp_runs`, `exp_candidates`, append-only) and the holdout
    access log (`exp_holdout_log`, append-only). Shown on Research.
  - The lab defers births: `autopilot.search(..., defer=True)` then `autopilot.judge()` haircuts for every holdout test
    in the whole run. On 1,200 random-walk ideas that births 0 (a per-search haircut birthed 1).
  - Evidence reports carry `n_eff`, `days` and a clustered 95% range; the gate uses the worse lower bound.
  - `src/governance/confidence.py`: five-part confidence on every candidate (`cand["confidence_parts"]`), shown on the
    market report. The old 0–100 "confidence" is now labelled **setup score** everywhere (not a probability).
  - `src/analyst/context_reports.py`: regime report (kv `regime_report`) and the context model's calibration report.
- **K08 + K09 (Dec 18):**
  - **Today** (`/today`, `src/dashboard/today.py`, `_decision_card.html`): first in the sidebar and the phone tab bar.
    It shows eligible/watch/blocked counts, decision cards, your markets' stance and "wait for" lines, positions with
    Kora's last advice, high-impact news for the next 24h, and sync/health. It's read-only and never shows the login.
  - **Readiness checklist (K01-e):** opt-in (`readiness_checklist`, off by default). Five questions per card: invalidation,
    confirmation, not late, exposure, no revenge. It never changes a decision.
  - **Chart workspace** `/charts/mtf?code=X`: 4H/1H/15M with a linked crosshair time and linked scrolling. On phones,
    one chart at a time and the decision in a bottom sheet.
  - **Position lines** (`position_overlays`): solid, labelled "Your BUY/SL/TP" with money and R. Kora's plan lines are
    faint, dashed and labelled "Kora plan".
- **B7, K04/K11–K14 + K00 docs (Dec 18):**
  - **Restore drill:** `scripts/backup_kora.py --drill` restores into a temp folder, checks hashes, integrity and row
    counts, times it and saves `backups/last_drill.json`. Proposed RPO 1 h local / 24 h offsite, RTO 2 h (`runbook_backup_restore.md`).
  - **Remote access:** a security checklist in `docs/remote_access.md` (serve, never funnel; no open ports; no RDP).
  - **Uptime baseline** (`src/ops/uptime.py`): built from `gov_incidents`. Shown on `/data`; it gives a verdict after 14 days (PC vs VPS).
  - **LLM budget** (`llm.py`): daily/monthly token and call caps (`llm_budget`), usage log in kv `llm_usage`, set in
    Settings. Over the cap, chat answers with a fixed message and no call is made.
  - **Outside ideas:** `exp_sources` (URL, author, date and hypothesis; append-only; never promotes) on Research.
    Feedback items and sources can open an `EXP-…` experiment, and closing them closes it.
  - **Coaching axes** (`coach.separate`): reviews split decision quality, process adherence and outcome. The weekly
    recap has "🧭 YOUR PROCESS THIS WEEK".
  - **Line alerts** (`line_alerts.py`, `/api/line-alerts`, chart button): touch or close above/below, with expiry.
    Each fires once, on finished bars only, and is informational only.
  - **Replay mode** (chart page): hides future bars, live prices, Kora's current plan, positions and marks. Practice
    trades fill at the next open, with a 1 ATR stop and 2R target, stop checked first. They're stored in kv
    `replay_practice` (`/api/replay-practice`), labelled practice, and are never in the journal, stats or evidence.
  - **Docs:** `docs/governance/architecture.md` (diagrams and § Outages) and `data_dictionary.md` (a test fails if a
    table is undocumented). `tests/conftest.py` blocks any outside network connection during tests.
  - Working list: `docs/governance/CHECKLIST.md` (100 done; what's left needs the user's approval, his PC or time).

## 9c. Atlas and the "Data unavailable" fix (Dec 18, 2026)
- **The user asked for** a second, OpenAI-powered agent ("Atlas", Chief Research & Risk Officer) next to Kora, and said
  the platform showed "data unavailable" for many markets. His choices: **shadow first, then veto** (veto only
  downgrades), **spend as little as possible** ("do as much as you can for free"), jobs = **review setups, daily +
  weekly review, research critique** (NOT chat with Atlas). He has an OpenAI API key; it goes in `.env` as `OPENAI_API_KEY`.
- **Data unavailable, root cause (verified on Deriv's live feed):** Deriv's OTC indices close about 22:00–07:00 UTC,
  metals pause 22:00–23:00 UTC, FX and the USD basket shut at weekends. The gate assumed indices traded 24/5, and
  stale-data reasons outranked MARKET_CLOSED. Fix: `src/ingest/sessions.py` learns hour-of-week trading hours per
  market from its H1 candles (kv `trading_hours`, refreshed daily by the service). A closed market gets
  MARKET_CLOSED with "reopens …" and skips the stale checks; a real fault includes the feed's error. Data health has
  "Markets right now". `quality.check(..., hours=)` treats learned closures as expected breaks.
- **Atlas** (`src/agents/`, `docs/agents.md`, page `/agents`):
  - OpenAI Responses API over urllib; default model `gpt-6-luna` ($0.10 / $0.50 per 1M tokens, Dec 2026 pricing page);
    `KORA_ATLAS_MODEL` overrides. Caps in settings `atlas` (default $0.10/day, $1/month), checked before every call.
  - Kora's side of a review is deterministic (`schema.kora_view`), free. Atlas does a blind read (no Kora plan),
    then reviews the plan. Label-only JSON; invented probabilities are scrubbed.
  - Append-only tables `agent_runs`, `agent_assessments`, `agent_reviews` (one per signal), `agent_notes`.
  - Orchestrator: every eligible setup + up to 6 watchlist A/B plans a day (for a track record); daily review 21:30;
    weekly council Saturday 19:30 (feeds the weekly recap); critiques of new lab births; 6 h pause after key/credit errors.
  - Veto mode (switch via `/api/atlas/mode` with a reason; the settings API can't set it) adds `AGENT_OBJECTION`
    (WATCH) to an eligible decision. Never upgrades. Atlas unavailable means Kora's decision stands.
  - Scorecard (`scorecard.py`): Atlas's verdicts vs resolved `kora_plans` outcomes; "not enough data" under 20 resolved / 8 opposed.
  - Never sent to OpenAI: account number, server, balance/equity in money, position values, journal notes (tested).
- **Env names added:** OPENAI_API_KEY, KORA_ATLAS_MODEL.

## 9d. The implementation brief (Dec 19, 2026): PR #6, branch `claude/happy-bardeen-pfyf23`
- **The user uploaded** "Kora and Atlas | Incremental implementation brief" and asked for four extras alongside it
  (X1 actual release figures, X2 VPS guide, X3 more history depth, X4 mobile polish). Steps 0–8 are done in code.
- **Tracker (read first in any follow-up):** `docs/KORA-IMPLEMENTATION.md` (status, blockers, evidence index, cost
  register, review cadences, session log, final report with readiness verdicts) and `docs/implementation/tasks.yaml`.
  Check with `python3 scripts/check_implementation.py`; after a full-suite pass, `--stamp IDs` then `--write`
  (doc edits make doc-backed proofs stale: write first, stamp after, re-check). Only VERIFIED counts; sign-off lines
  tick themselves from the tracker. 92/95 verified; open: S6.08 (Notion/Sheets approval), S3.12 (real MT5 deals),
  S6.11 (the user says the OpenAI key is in `.env`; waiting for the first real Atlas reviews and his blind checks).
- **New modules by step:**
  - S1 `src/governance/authorship.py`, `pause.py` (global scope `"*"`; position warnings keep working), `presentation.py`.
  - S2 candle arrival time and revisions in `src/store/candles.py` (`load_as_of`), `src/governance/outcomes.py`.
  - S3 `src/governance/execution.py`: per-leg, read-only execution ledger, signed adverse fill error, investigations.
  - S4 `src/governance/protect.py` (preregistration, fingerprints, reserved holdouts, `candidates_view`),
    `incubator.py`, `evaluate.py`. The Playbook's "earned live status" bar was removed.
  - S5 `scripts/xau_mtf_study.py`, `src/analyst/mtf_study.py`: XAUUSD 4H/1H/15m study. B0 −0.173R over 145 trades;
    no component survives Holm; Model D −0.054R over 69. Development evidence only.
  - S6 `src/agents/evaluation.py`: preselected random rejects (weighted 1/p), blind adjudication at
    `/agents/judge/<id>`, weighted metrics, cause classification, five-check retraining gate. Feedback link fields and
    versioned corrections in `src/feedback/store.py`.
  - S7 Today attention strip (`today.attention`), MTF workspace "Known at" view and optional 5M (`m5=1`), Research
    frozen candidates and sample/range, Positions → Costs and process (`src/dashboard/portfolio.py`), Knowledge chain,
    `src/ops/reviews.py` (daily/weekly/monthly/quarterly; Data health → Reviews), `scripts/bench_load.py`,
    `scripts/ui_audit.js` (run against a sandbox dashboard; offline notice and focus rings came from it).
  - X1 `src/ingest/releases.py`: BLS actuals (CPI, core CPI, payrolls, unemployment, earnings, PPI), append-only
    `release_actuals` with first-seen time, polled only within 3 h after a release, capped at 12 a day.
    X2 `docs/vps_setup.md`. X3 `scripts/backfill_history.py`. X4 UI audit fixes.
  - S8 `scripts/trace_decision.py` (eligible, blocked, adverse; fingerprints), `tests/test_final_boundary.py` with
    `tests/fixtures/db_3ecc609.sql` (a pre-brief database; migrations must stay additive).
  - S0.08 (the user pasted the 161-item review on Dec 19): `docs/implementation/review_map.yaml` maps every item
    (134 covered, 17 deferred with a trigger, 10 excluded); `tests/test_review_map.py` checks every cited proof exists.
    The review contains his full name: never commit the review text itself. Gaps it found, now built:
    `src/governance/drawdown.py` (time-weighted drawdown with deposits/withdrawals removed; kv `cash_flows` from MT5
    balance deals, read-only), the opt-in `drawdown_pause_pct` (default 0 = off, set on Approvals with a reason,
    reason `RISK_DRAWDOWN_PAUSE`), the `added_to_loser` mistake (averaging down), and `DATA_ABNORMAL_BAR` (a finished
    bar far outside the market's own past ranges makes the decision WATCH). Tests: `tests/test_review_gaps.py`.
- **Not done on the PC yet:** backup drill, backfill, `rerun_sim.py`. `bench_load.py` ran on the PC on Dec 22
  (`docs/implementation/bench_load_pc.md`: scans on time under load, 0 lock errors, p95 scan 2.46 s loaded vs 1.34 s
  alone on 2 CPUs). PC runs now write to `data/bench/` (gitignored); `--evidence` writes the committed docs copy. Nothing in the brief was measured
  on his machine; never claim profitability, sync success or live evidence without measurements.

## 9e. Feed lag, all Deriv markets, efficiency (Dec 31, 2026; first draft, branch `claude/happy-bardeen-pfyf23`)
- **The user reported** delayed prices and a very high "ms", asked for every Deriv market (charts and data for all,
  nothing to type in by hand) with updates and entries only for the watchlist or a list he picks, and for the site,
  storage and data use to be made efficient. He called it a first draft; more improvement follows.
- **Causes and measured results:** `docs/implementation/feed_speed.md` (measured on Deriv's feed in the container, not on
  his PC). Main PC cause: `mt5_local.tick()` slept up to 3 s per market without a price, every 2 s tick. The chip's "ms"
  was a round-trip time, not price age: it now shows price age (`data.price_freshness`).
- **Live set** (`service.live_codes`): live prices are read/streamed only for the scan list, open positions, open paper
  trades, active line alerts and charts viewed in the last 15 min (kv `chart_views`). `source.set_live()`; Deriv
  re-subscribes only when the set changes. MT5 candle reads run in a worker thread; the cycle calls `breathe()` between
  markets so the feed keeps writing during scans.
- **Incremental candles** (`src/ingest/history.py`): the cycle and charts read `data/candles.db` first and download only
  the bars since (full download if the store is short, holed or too far behind; sim is never stored). `last_cycle`
  records `bars_downloaded` and `candle_requests`. Tests: `tests/test_history_incremental.py`.
- **All Deriv markets:** `config/deriv_markets.json` (95, refreshed daily into kv `deriv_catalog`) + `src/ingest/catalog.py`
  generate the 71 markets not in `instruments.yaml` (`auto: True`; core codes unchanged). `config.catalog()` returns all
  95; `config.in_view()` (core + markets in a list or with a price) feeds Scanner, Data health, Settings and the calendar;
  `scripts/train_kora.py` and `sync_agent.py` stay on the core markets. `src/ingest/allmarkets.py` keeps H1/H4/D1 of every
  market (6 requests a minute, own Deriv connection, stops a step at the first error; setting `all_markets_history`).
- **Lists:** settings `market_lists {name: [codes]}` and `scan_list` (None = Watchlist). `watchlist_codes()` returns the
  active list (alias `scan_codes`); `base_watchlist()` is the Watchlist itself. `/api/lists` (save, delete, use, toggle).
  Page `/markets` ("All markets", under Markets in the sidebar): grouped, searchable, ★ edits the chosen list, last daily
  close and change (kv `market_board`), stored history depth, chart links.
- **Efficiency:** gzip on HTML/JSON/CSS/JS over 1 kB (`_gzip` hook); `/api/live` reuses trades until one is added
  (`trades_cached`); `prune_analyses` keeps every scan 3 days, then one per market per hour, plus any a plan or decision
  points at (30-day limit unchanged). Analytics no longer crashes when the start balance is unknown.
- **Remote access to his PC:** `list_computer_folders` showed his folder ("Kora Terminal Trading Platform" on his laptop)
  under `cannot_be_used` (`not_available`), so a cloud session can't run `update_kora.bat` for him yet.

## 9f. TradingView-inspired workspace (Jan 1, 2027; draft 1, branch `claude/happy-bardeen-pfyf23`)
- **The user sent** two PDFs ("Kora improvements from a TradingView review" and a workspace research note) and asked to
  improve Kora "to the utmost", going over everything twice. Item-by-item audit: `docs/implementation/tradingview_review.md`.
- **Chart (`static/chart.js`, `templates/charts.html`):** W1 (built from D1 in `src/ingest/resample.py`; `asof.TF_MIN["W1"]`),
  pinned timeframes, in-place timeframe switch with a `seq` guard (keys 1–8), styles candles/hollow/bars/line/area/Heikin
  Ashi (HA labelled, real bars for prices), log scale, bar countdown on the server clock (`/api/chart` returns `now`,
  `tf_seconds`, `forming`), undo/redo, lock/hide/duplicate, Objects panel, `SessionLayer` (Tokyo/London/NY shading,
  daily open, NY 9:30 box, 05:00 NY zone; DST via Intl), fractals (chart only), labelled rail, View menu and simple view.
- **Search:** Ctrl+K / "/" palette, ranked in `src/dashboard/search.py` (`/api/search`): exact code, alias, prefix, words.
- **Multi-chart:** `/charts/mtf?p=CODE:TF,...` (1–4 panes, `parse_panes`), per-pane market/timeframe, `same=0` unlinks, layouts in localStorage.
- **Position tool:** `src/analyst/plan_tool.py`, `/api/size` (spread charged; bid == ask means unknown). Display only.
- **Checklists:** `src/analyst/checklist.py`, `/api/checklist/<code>` (XAUUSD/XAGUSD; Model A steps + session, Model D).
- **Guardrails:** `src/analyst/guardrails.py`, setting `guardrails {daily_loss_pct 0, max_trades_day 0, spread_warn_pct 10}`;
  New York day, demo excluded; warnings on Today and the position tool. Informational only.
- **Overfitting (`src/governance/overfit.py`):** deflated Sharpe on each lab birth (`evidence.deflated_sharpe`, warning only,
  not a gate), PBO by CSCV per search (`summary.pbo`, `evidence.search_pbo`), permutation importance in the context model.
- Tests: `tests/test_workspace_v2.py`.

## 9g. Platform pass (Jan 1, 2027; branch `claude/happy-bardeen-pfyf23`)
- **The user asked** for the whole platform to be made more innovative, fun, refined and efficient, and for sections
  that aren't needed to be merged or improved. Findings and changes: `docs/implementation/platform_review_jan2027.md`.
- **Sections:** the sidebar went from 14 entries to 10; Today is home at `/` (the Dashboard was merged away).
- **Since you last looked** (`src/dashboard/since.py`, `/api/since?t=`): Today lists only real changes since the last
  visit. The visit time is kept in browser localStorage `kora-last-seen`.
- **Market DNA** (`src/analyst/dna.py`, `/api/dna/<code>` cached hourly, `static/dna.js`):
  - Activity heatmap (New York time, trading day 17:00 to 17:00), session ranges, high/low timing, range used by
    this hour, today's range percentile, daily profile and streaks.
  - The hourly drift test is Bonferroni-corrected over 168 hours with t critical values.
  - Shown on `/kora/<code>`, and as a per-row hint on the Scanner.
- **Speed:** `static/vendor/icons.js` (198 icons, 37 kB, built by `node scripts/build_icons.js`) replaces the 347 kB
  Lucide library on every page; re-run the script after using a new icon (`tests/test_platform_v3.py` checks). The
  Google font loads without blocking.
- **Sessions:** `fundamentals.sessions()` follows each city's clock (DST-correct).
- **Second run-through (same day):**
  - Settings has a sticky section bar (`.set-nav`) and a folded watchlist (`?edit=watchlist` opens it).
  - Playbook folds markets with nothing to show into one list.
  - The Kora page folds idle strategy scans.
  - Global keys: G then a letter goes to a page; ? shows the shortcut sheet (`kora.js` `GO`).

## 10. Open ideas / roadmap
- The "HUGE update to Kora" he announced most likely arrived as the Dec 19 implementation brief (§9d). Ask him what is next.
- **Ideas suggested and not yet built:**
  - Release figures beyond US data (BLS covers US only; ForexFactory still has no actuals).
  - TradingView alert webhooks.
  - Promoting the context filter once forward samples build up.
- See `docs/improvement_checklist.md` and `docs/kora_roadmap.md`. The roadmap's "Next improvements" list is older; much
  of it is now built (outcome tracking, walk-forward, daily digest, journal ↔ Kora loop).

## 11. Coding conventions
- Pure Python. **No numpy, pandas or scikit-learn.** Keep dependencies free and light.
- **Causal everything:** no lookahead. A swing is known only after its confirming bars close. Fills are conservative,
  the stop is checked before the target, a target can't hit on the fill bar, and spread plus slippage are charged.
- Sizing and position advice are display-only. Never automate risk changes or trades.
- One-time data migrations go in `strategy_fixes.py`-style functions guarded by a kv `fix_*` flag, with a backup.
- Timezones: store in UTC; New York via `zoneinfo` (needs `tzdata` on Windows); Jamaica = UTC-5.
- MT5 and MetaApi imports must be lazy, with guards.
- Keep UI copy plain and honest. Every new UI element needs real data or an explicit "not enough data yet".
- Check new pages at desktop and mobile widths: no horizontal overflow, no JS errors.
- Small migrations of SQLite schema go in `_schema` functions. `paper._MIGRATED` is keyed by the DB file, not `id(conn)`:
  id reuse broke a test once.

## 12. Testing conventions
- Tests live in `tests/`: 586 passing after the Jan 1, 2027 platform pass (572 after the workspace draft, 550 after the Dec 31 brand update, 529 after the Dec 2026 brief). The original 21 files (134 at d804147) were:
  - test_accounts, test_analyst, test_autopilot, test_brief_extras, test_briefs, test_context_model
  - test_growth, test_journal_sheet, test_knowledge, test_model_d, test_notify, test_playbook
  - test_positions_bot, test_refinements, test_rules, test_small_account, test_source_switch
  - test_sources, test_strategy_watch, test_sync
- Use temp SQLite files and synthetic candles; no network access.
- Run the full suite before every push and state the count to the user.
- When a feature changes a number in a brief or the UI, render it in the sandbox and look at it before claiming it works.
