# Kora data dictionary (K00)

This lists every table and stored key that Kora writes. The data lives on your PC in `data/trades.db` and
`data/candles.db` (both SQLite in WAL mode). **None of it is ever committed to Git.** Backups go to `backups/`,
encrypted when `KORA_BACKUP_KEY` is set.

**Append-only** means database triggers block `UPDATE` and `DELETE` on the row, or on the fields that matter, so the
record can't be rewritten after the fact. Corrections are new rows that point back at the old one.

**Private** means the field can hold account data, so it never goes to Notion or Sheets, PRs or published docs.

The schema comes from a fresh database; regenerate it with the snippet at the end if tables change.

## `data/candles.db`

| Table | What it holds | Key columns | Written by |
|---|---|---|---|
| `candles` | The local candle store, growing over time | `src, code, tf, time` (primary key, `time` = bar OPEN in UTC), `open, high, low, close, volume`; provenance (S2): `ingested_at` (first stored), `available_at` (first seen finished, NULL while forming or for older rows), `revision` (0 = never changed after it finished), `revised_at` | `src/store/candles.py` `save()`, every scan and history sync |
| `candle_revisions` | Append-only log of a FINISHED bar that the provider later changed: the old and new OHLCV and when it changed. A forming bar updating is not a revision. | `src, code, tf, time, revised_at`, the old `open…volume` and the `new_open…new_volume` | `candles.save()`; read by `candles.load_as_of()` to undo later corrections in a replay |

## `data/trades.db`: governance ledger (Policy P1)

| Table | What it holds | Notes |
|---|---|---|
| `gov_signals` | One row per distinct setup signal: market, timeframe, direction, entry/stop/targets, planned R, first/last seen, `valid_until`, data and quote time, feed, account mode, policy, engine and feature-schema versions, context snapshot | Append-only. `signal_key` gives each signal a lasting identity, so an expired one is never revived. `parent_id` (S2.08) groups re-detections of one idea (same setup and market, same side, stop within 0.5 ATR, within 6 h); evidence counts distinct parents. |
| `gov_decisions` | Every fail-closed decision: status, reason codes, evaluation and expiry times, the decision it supersedes, whether it alerted | Append-only. The source for Today, briefs, Telegram `/status` and `/api/decisions`. |
| `gov_lifecycle_events` | Strategy-scope lifecycle moves (discovered → … → approved / quarantined / retired), with who did it (you or Kora), the reason, the evidence and the expiry | Append-only. Only you can write an approval. |
| `gov_strategy_versions` | Each rule version a setup has run under (rules JSON) | Append-only. Approvals are tied to one version. |
| `gov_incidents` | Outages and problems: `scan_gap`, `feed_fallback`, `backup`, data quality. Start, detection and resolution times | Append-only apart from resolving. Feeds the Data health page and the uptime baseline. |
| `gov_instruments` | The instrument registry: symbol, aliases, asset class, session time zone, hours, feeds, digits | Refreshed at service start. |
| `gov_spread_obs` | Spread observations (bid/ask/spread per market and time) | Append-only. Used for cost estimates. |
| `gov_trade_links` | Links your trades to the signal they matched, with how (manual or auto), the entry difference in R and the minutes after | Append-only. **Private** (it holds your trades). |
| `exec_legs` | S3: one row per broker deal (entry, partial exit, exit, close-by, reversal): intent and parent IDs, side, account kind, expected / paper / actual price and what "expected" meant, decision and delivery quotes, fees, swap, currency, tick value, planned price and cash risk, the simulator's allowance, match method and quality | Append-only (no update, no delete). **Private.** Ticket, order and position numbers are never stored, only keyed hashes (`ref_hash`, `position_hash`, `trade_id_hash`; the salt is kv `exec_ref_salt`). |
| `exec_investigations` | S3: open/close events for a segment whose fill tail beat the simulator's allowance materially | Append-only. Closing needs an actor and a reason. |
| `exec_calibrations` | S3: versioned cost assumptions per segment; each supersedes the previous one, which stays | Append-only. Kora may only raise an assumption; lowering needs you. |
| `gov_scan_stats` | Per-scan counts and duration | For the audit and health. |
| `gov_authorship` | Who authored and contributed to each hypothesis or strategy scope (Kora, Atlas, you, external), so the right reviewer challenges it (S1) | Append-only. |
| `gov_pause_events` | Every alert pause and resume: when, scope (everything, one market, one setup), manual or emergency, who, why | Append-only. The pause state is derived from it, so it survives restarts. |

`gov_decisions.dims_json` (added Dec 2026) stores each decision's dimensions (controls, feed health, strategy maturity,
current trigger, account feasibility, independent review). Older rows have it empty and are read with the dimensions
re-derived from their reason codes, labelled as derived.

## `data/trades.db`: research and experiments

| Table | What it holds | Notes |
|---|---|---|
| `exp_runs` | Every research or lab run: kind, market, timeframe, seed, bars, dataset, engine version, costs, windows, number of trials, summary | The registry that makes multiple-testing haircuts possible. |
| `exp_candidates` | Each idea tested in a run: family, parameter hash, stage reached, status, reasons, results | Append-only. |
| `exp_holdout_log` | Every look at the holdout window, with how many times that idea had looked before | Append-only. It shows how much the holdout has been reused. |
| `exp_sources` | Outside ideas: URL, author, date, title, market, a testable hypothesis, status, linked experiment | Append-only claim fields. Treated as untrusted; can never promote anything. |
| `exp_strategies` | S4: frozen strategy definitions by fingerprint (canonical rules, parameters, timing, scope, risk, execution), with the parent version | Append-only: a frozen definition never changes; an edit is a new linked fingerprint. |
| `exp_names` | S4: every name a fingerprint has been saved under | Renaming adds a row; the trial count follows the fingerprint, not the name. |
| `exp_prereg` | S4: preregistrations (hypothesis, baseline, rationale, family, budget, metric, minimum effect, regimes, risk, design, stopping rule, review date, failure criteria) and any reopen reason | Append-only. Required before a reserved-window evaluation. |
| `exp_trials` | S4: every trial of a fingerprint: started, completed, failed, abandoned or interrupted, with features and the variant it came from | Append-only. |
| `exp_reserved` | S4: reserved final windows (market, timeframe, start, end, committed cohort hash, prospective flag) | Append-only. Excluded from research, the lab and agents by `protect.exclude_reserved`. |
| `exp_reserved_access` | S4: every access to a reserved window: evaluator, fingerprint, prereg, attempt, state (started / recovered / completed), whether it was fresh, result hash | Append-only. Only the evaluator identity can write it. |

## `data/trades.db`: feedback

| Table | What it holds | Notes |
|---|---|---|
| `fb_items` | Each piece of feedback: category, severity, rating, note, what it was about (decision, chart, alert…), market, page, status, linked experiment; S6 links (candidate, rule version, decision, incident, reviewer, hypothesis, resolution) and the note's correction version | Append-only. The raw note never changes: corrections are `note@vN` rows in `fb_revisions`; links and status changes go through `fb_revisions` too. Notes may be captured unlinked and linked later. |
| `fb_revisions` | Every change to a feedback item: field, old, new, who, why | Append-only. |
| `fb_outbox` | Messages waiting to mirror to Notion or Sheets, with attempts and errors | Mirrors are **off** until you approve a workspace and the data scope. |
| `fb_inbox` | Replies pulled back from a mirror | Append-only. |

## `data/trades.db`: the agent council (Kora + Atlas)

| Table | What it holds | Notes |
|---|---|---|
| `agent_runs` | Every model call Atlas made or was refused: job, model, status (ok / refused / skipped / error), tokens, cost in USD | Append-only. The spend log behind the monthly cap. |
| `agent_assessments` | Each assessment: Kora's (from her engine, no model call), Atlas's blind first read, and Atlas's review of the plan | Append-only. Fixed labels only, never probabilities. |
| `agent_reviews` | One row per reviewed signal: the decision at the time, shadow or veto mode, the field-by-field agreement, the consolidated reasons, and whether Atlas would have vetoed | Append-only, one per signal. Scored later against `kora_plans` outcomes. |
| `agent_notes` | Atlas's daily review, weekly council, research critiques, and every change of Atlas's mode (with your reason) | Append-only. |
| `agent_snapshots` | The exact redacted market packet both agents assessed for a signal (its id is the content hash), with the redaction version | Append-only. Never holds account data: a packet that fails the redaction check is not stored or sent. |
| `agent_selection` | S6.02: one row per signal - stratum (eligible / reject), inclusion probability, the keyed-hash draw, whether it was selected and whether Atlas actually reviewed it | The preselection (stratum, p, draw, selected) can't be edited or deleted; only the reviewed flag and a skip note are set later. |
| `agent_adjudications` | S6.03: a person's blind verdict on a review: findings (reviewer A/B mapped back to Kora/Atlas after writing, error class, critical, caught by the other), whether the outcome was known, unresolved | Append-only. Never written by an agent. The latest verdict on a case counts; earlier ones stay. |
| `agent_causes` | S6.09: why a reviewed setup turned out as it did (data problem, ordinary variability, changed conditions, cost mismatch, user deviation, unresolved) with the evidence used | Append-only. |
| `agent_routing_proposals` | S6.05: proposals to narrow what is routed to Atlas, and a person's accept/reject (a new row that supersedes the proposal) | Append-only. Nothing here changes routing by itself. |
| `retrain_requests` | S6.10: every retraining request and the gate's five checks (recurring failure, simpler baseline, independent plan, benefit after costs, rollback) | Append-only. |
| `release_actuals` | X1: actual US release figures from BLS (CPI, core CPI, payrolls, unemployment, hourly earnings, PPI): series, month, level, the figure the calendar quotes, and when Kora first saw it | Append-only. A revised value is a new row; the first one seen after the scheduled time is the "actual". |

New columns (Dec 2026, additive): `agent_assessments` gains `snapshot_id`, `prompt_version`, `model`, `evidence_json`,
`missing_json`, `expires_at` and `latency_ms`. `agent_reviews` gains `snapshot_id`, `independent`, `conflict`, `routing_json`,
`expires_at`, `review_state` (available / unavailable:&lt;why&gt;), `selection`, `selection_p`, `kora_logged_at`, `atlas_done_at` and `latency_ms`.

## `data/trades.db`: Kora's analysis and forward record

| Table | What it holds | Notes |
|---|---|---|
| `analyses` | Each market report from a scan (bias, conviction, full report JSON) | The latest one per market drives the hub. |
| `decisions` | Kora's decision log (the human-readable lines on the Agent page: START, GAP, alerts sent) | Not the policy decisions; those are `gov_decisions`. |
| `kora_plans` | Every A/B plan Kora recorded, then its outcome on real candles: fill, exit, gross/net R, costs, severe-cost R, MFE/MAE, ambiguity | Kora's forward track record, kept apart from backtests. |
| `setup_stats` | Calibration results per market, setup and direction: n, wins, average R, expectancy | Rebuilt by calibration on sim-1.0. |
| `paper_trades` | Paper (simulated) trades for training-mode setups and rule strategies | Labelled paper everywhere. |
| `alerts_sent` | Dedupe keys for alerts already sent | Stops repeats. |
| `scan_status` | Last scan per symbol and timeframe, with any error | |
| `quotes` | Latest quote per market | Overwritten each minute. |

kv keys added in Dec 2026: `alerts_held` (the last 100 setup alerts held at send time and why: paused, expired while
queued, or blocked by a gate that failed at the moment of sending).

## `data/trades.db`: your account and journal (all **private**)

| Table | What it holds |
|---|---|
| `trades` | Your closed trades from MT5 (live and demo, tagged by `source` and `account_id`): symbol, direction, volume, times, prices, P/L, balance after |
| `trade_annotations` | Your journal entry per trade: setup, emotion, notes, risk, Kora's saved review, extra details |
| `trade_charts` | A candle window stored around each closed trade, for journal thumbnails |
| `trade_flags` | Rule breaches found in a trade (for the Mistakes page) |
| `trade_proposals` | Legacy table from before ADR-001. Kora no longer writes to it; it stays so nothing is deleted. |

## `data/trades.db`: the `kv` table

`kv` holds `key → JSON value` for settings and state. The keys that matter:

| Group | Keys |
|---|---|
| Settings | `settings` (everything on the Settings page, including `market_lists`, `scan_list`, `all_markets_history` and `guardrails`), `chart_templates`, `drawings` |
| Markets | `deriv_catalog` (Deriv's market list, refreshed daily), `market_board` (last daily close and change per market, from the background history), `chart_views` (when each market's chart was last open: its live price streams for 15 minutes after) |
| Service state | `heartbeat`, `last_cycle`, `agent_control`, `feed_state`, `feed_error`, `mt5_probe`, `history_sync`, `notify_mute` |
| Account (**private**) | `account`, `account_seen`, `account_sync`, `terminal_account`, `positions`, `orders` (pending orders, read-only), `equity_history`, `equity_peak`, `equity_sod`, `cash_flows` (deposits, withdrawals and credit from the read-only deal history, for the flow-adjusted drawdown; review A27), `paper_account`, `symbol_specs`, `broker_quotes` |
| Briefs and alerts | `brief_sent`, `brief_suggestions`, `evening_sent`, `evening_reports`, `evening_snapshot`, `weekly_snapshot`, `spread_log`, `position_watch`, `position_plans`, `line_alerts`, `calendar` |
| Strategies and research | `playbook`, `playbook_backup_pre_p1`, `kora_strategies`, `strategy_backups`, `strategy_bt`, `research`, `best_policy`, `auto_disabled`, `correlations`, `sparklines`, `research_now`, `autopilot_now`, `retrain_now` |
| Models | `context_model`, `regime_report`, `trained_at`, `trained_engine`, `trained_source` |
| Kora's memory and growth | `kora_memory`, `kora_interactions`, `kaizen`, `kaizen_kora`, `tg_history` |
| Ops | `backup_state`, `llm_status`, `llm_usage` (token use per day, kept 62 days), `usage` (page visits), `trading_hours` (each market's learned hours), `ops_reviews` (S7.09: each review cadence's last run, last all-clear, next due, owner and results), `storage_history` (monthly database sizes, last 24), `release_poll` (X1: today's BLS request count and whether the daily limit stopped it) |
| Atlas | `agent_usage` (USD and tokens per day, kept 400 days), `atlas_state` (last success, last error, pause), `atlas_sample_salt` (S6.02: the key for the random sample of rejects; changing it would re-roll future picks only) |
| Practice | `replay_practice` (replay-mode practice trades, labelled practice, capped at 500; never in your journal, stats or evidence) |
| One-time migrations | `fix_*` flags (each guards a migration that ran once, with a backup) |
| Login | `flask_secret` (the dashboard's session-signing key; never leaves the PC) |

## Files outside the databases

| Path | What | In Git? |
|---|---|---|
| `.env` | Your keys and paths | Never |
| `data/journal_shots/` | Journal screenshots | Never |
| `backups/` | Snapshots, manifests and `last_drill.json` | Never |
| `*.log` | Service logs | Never |

## Regenerating the table list

```bash
py -3.13 -c "from pathlib import Path; import tempfile; from src.store.db import get_connection; import src.governance.ledger as L, src.governance.experiments as E, src.feedback.store as F, src.analyst.paper as P; c=get_connection(Path(tempfile.mkdtemp())/'t.db'); import src.agents.ledger as A; [m.ensure(c) for m in (L,E,F,A)]; P._schema(c); print([r[0] for r in c.execute(\"select name from sqlite_master where type='table' order by name\")])"
```
