# Step 0: the real baseline (19 Dec 2026)

Traced from the code at revision `3ecc609` (PR #5 merged into `claude/nifty-cerf-oqqv2t`), in the Linux sandbox. Nothing
here was verified on your PC. Where a number needs your PC, it says **unknown** and names the command that measures it.

## 1. Inventory

| Part | What it is | Where |
|---|---|---|
| Kora service | asyncio loop, one cycle every 15 min (`interval_minutes`). Background jobs run in executor threads: feedback outbox (~1 min), Atlas jobs (~10 min), backups (hourly/daily), refine (daily) and the lab (every 24 h). Telegram polling runs alongside. | `scripts/run_kora.py`, `src/analyst/service.py` (`KoraService.run`, `cycle`) |
| Dashboard | Flask + Jinja on waitress, 79 routes, password-protected for remote use. | `scripts/run_dashboard.py`, `src/dashboard/app.py` |
| Demo reader | Reads the demo MT5 terminal into the same database, labelled demo. | `scripts/sync_agent.py --demo` |
| Trades database | SQLite (WAL), 35 tables plus `paper_trades` (created lazily). Ledgers are append-only, enforced by triggers. | `data/trades.db`, `src/store/db.py`, `src/governance/ledger.py`, `src/agents/ledger.py`, `src/feedback/store.py`, `src/governance/experiments.py` |
| Candle store | SQLite (WAL), one table keyed by source, code, timeframe and time. No provenance columns yet (fixed in S2). | `data/candles.db`, `src/store/candles.py` |
| Market data | MT5, read-only (preferred). Deriv public WebSocket as fallback (prices only). Simulated prices only with `KORA_DATA_SOURCE=sim`. | `src/live/sources.py`, `src/ingest/` |
| Calendar | ForexFactory weekly feed: forecasts and previous figures, **no actual figures**. | `src/analyst/fundamentals.py` |
| AI providers | **Claude** for chat, narratives and coaching (Haiku by default, Sonnet for deep work), capped by `llm_budget`. **OpenAI** for Atlas, capped by `atlas.daily_usd` / `atlas.monthly_usd`, shadow by default. | `src/analyst/llm.py`, `src/agents/` |
| Outputs | Telegram (bot plus buttons), ntfy, email, webhook. Notion and Sheets mirrors are built but off. | `src/analyst/notify.py`, `telegram_bot.py`, `src/feedback/adapters.py` |
| Backups | Hourly and daily online snapshots, manifest with hashes, daily restore test, optional encryption and offsite copy. | `src/ops/backup.py`, `scripts/backup_kora.py` |

**Agent responsibilities today:**
- **Decisions** are deterministic and come from code alone (`src/governance/decision.py`).
- **Kora's side of a review** is computed from her engine: no LLM call, no cost (`src/agents/schema.kora_view`).
- **Atlas** gives a blind read, then reviews Kora's plan, in shadow. In veto mode an objection can only downgrade.
- **The lab** (`src/analyst/autopilot.py`) invents and tests ideas. It can demote, but it never promotes.
- **Approval** is a person's act only, through the hub.

**Versions:** policy `P1-2026.12`, simulator `sim-1.0`, feature schema `ctx-1`, Atlas default model `gpt-6-luna` (`KORA_ATLAS_MODEL` overrides it).

## 2. A full decision and feedback cycle, traced

`scripts/trace_decision.py` runs the path below on a sanitized fixture in a throwaway database. It writes
`docs/implementation/traces/trace_eligible.json` and `trace_blocked.json`; `tests/test_trace.py` keeps it working.

1. **Finished bars:** `analyse_instrument` splits off the forming bar (K06) before any setup detector sees the data.
2. **Candidate:** the five detectors in `setups.py` emit plans in one format, and the trace uses a documented fixture plan in that format.
3. **Decision:** `gate.Env.load` takes one point-in-time snapshot of quotes, account, positions, calendar and approvals, then `decision.decide`
   applies the hard gates in a fixed order. The result is written to `gov_signals` (immutable) and to `gov_decisions` (append-only; a new row only when something changes).
4. **Atlas:** `orchestrator.review_candidate` records Kora's view, then Atlas's blind read, then Atlas's review, all in the append-only `agent_*`
   tables. In shadow mode nothing changes. In the trace the provider is a fake, so there is no network call and no key.
5. **Delivery:** `service.maybe_alert` / `flush_setup_alerts` send only actionable decisions. The sandbox has no channels, so nothing is sent.
6. **Paper outcome:** `forward.resolve` fills on `sim-1.0` (next bar's open, spread charged, stop checked first) under three cost scenarios.
7. **Feedback:** `feedback.store.capture` writes an immutable item linked to the signal and queues it in the outbox for mirrors (off by default).
8. **Backup:** `backup.snapshot` + `verify` check hashes, integrity, row counts and the signal → decision → outcome join.

Result: the approved case comes out `ELIGIBLE_FOR_REVIEW`. The same plan without approval is `WATCH (SCOPE_NOT_APPROVED)`. The paper outcome in
both is a sim-1.0 win (+1.51R net after costs on the synthetic bars), and the backup verifies.

## 3. Baseline measurements

| Measure | Value | How / where | Status |
|---|---|---|---|
| Tests | 338 passed in 48.7 s at `3ecc609`; 349 after the S0 fixes | `python3 -m pytest -q` (sandbox) | measured |
| Scan time per cycle | unknown on your PC | `gov_scan_stats.seconds`, `py -3.13 scripts/kora_audit.py` | needs your PC |
| Scan delay under research load | unknown on your PC; sandbox benchmark in S7.07 | `scripts/bench_load.py` (S7.07) | to measure |
| Storage growth | unknown on your PC | `scripts/kora_audit.py` (DB size, rows per table) | needs your PC |
| Data availability | Every watchlist and research symbol returned data on Deriv's live feed (18 Dec). History depth: H1/H4 ≈ 1 year, M15 ≈ 7–10 months, M5 ≈ 2.5–3.5 months. Learned closures: indices 22:00–07:00 UTC, metals 22:00–23:00 UTC, FX and the USD basket at weekends, synthetics and crypto 24/7 | D1 probe, `/data` page | measured (sandbox, Deriv only) |
| Recovery | Daily automatic restore test in the service. The timed drill has **not** been run on your PC yet | `py -3.13 scripts/backup_kora.py --drill` | needs your PC |
| AI spend | Claude: actual spend unknown here (kv `llm_usage` on your PC). OpenAI: $0 so far (no key yet), capped at $0.10 a day and $1 a month | Settings → AI, Agents page | partly unknown |
| Other running costs | Data feeds free (Deriv public, MT5 via your broker). Hosting is your PC (electricity unknown). Tailscale on its free personal plan | cost register (S7.08) | known / unknown labelled |

## 4. Capability matrix

Status: **verified** = a test exercises it now; **partial** = built, with a named gap; **missing** = not built;
**untestable here** = needs your PC, a key or time.

| Brief requirement | Actual file / function / table | Status | Defect or gap | Test | Patch (task) |
|---|---|---|---|---|---|
| Analysis only, no order path | `tests/test_no_order_paths.py` (static scan) | verified | – | existing | re-run each stage (S8.05) |
| One deterministic decision | `governance/decision.decide` | verified | dimensions not stored separately | test_governance | S1.06 |
| Hard gates before ranking | `decision.candidate_reasons` | verified | no "review required/unavailable" gate | test_governance | S1.05 |
| Human-only approval scoped to version | `lifecycle.approve`, `approval_problems` | verified | – | test_governance | – |
| Kill switch | policy `kill_switch`, Approvals toggle | verified | no per-scope pause; not re-checked at delivery; no pause log | test_governance_ui | S1.09, S1.10 |
| Author / reviewer separation | `agents/review.py` | partial | no authorship record; Atlas could review its own idea | test_agents | S1.02 |
| Blind first reads on one snapshot | `agents/context.market`, `atlas.blind` | partial | no shared snapshot ID; prompt version, latency and expiry not stored | test_agents | S1.03 |
| Disagreement routing | `review.consolidate` | partial | disagreements recorded but not classified or routed | test_agents | S1.04 |
| Unapproved levels kept out of previews | `service.maybe_watch_exception`, `strategy_watch.message` | **defect** | the exception WATCH note shows entry, SL and TP in the push preview | – | S1.08 |
| Finished bars only | `ingest/quality.closed_bars` | verified | – | test_data_integrity | – |
| Point-in-time inputs (as-of) | `gate.Env.load` | partial | candles have no first-available or ingestion time and no revision log | – | S2.01–S2.04 |
| MTF replay / future isolation | – | missing | no 10:35 or byte-equivalence test | – | S2.05, S2.06 |
| Stable parent IDs | `ledger.upsert_signal` (signal key + validity) | partial | lower-timeframe re-detections aren't tied to a parent; independent n isn't counted by parent | – | S2.08 |
| Outcome taxonomy | `kora_plans.status`, `sim` outcome status | partial | trigger / intent / no fill / cancel / expiry / open / resolved / ambiguous / censored not one vocabulary | test_sim_engine | S2.09 |
| Rejected candidates kept | `gov_decisions` (every candidate, with reasons) | verified | – | test_governance | S2.10 (re-verify) |
| One shared simulator | `sim/engine.py`, `tests/test_sim_consumers.py` | partial | **second fill model**: the quote-sampled paper account (`paper.process`) fills at the exact stop every 15 min (no overshoot, misses intrabar) | test_sim_consumers | S3.01 |
| Ambiguous bars, two bounds | `sim.engine` (`ambiguous` flag) | partial | only the conservative bound is reported | test_sim_engine | S3.02 |
| Per-leg execution ledger | `gov_trade_links` (signal ↔ trade) | missing | no legs, no signed fill error, no cost attribution | – | S3.04–S3.10 |
| Hypothesis pre-registration | `exp_runs`, `exp_candidates`, `open_manual` | partial | no pre-registered fields (baseline, metric, budget, stopping rule, review dates) | test_research_science | S4.01 |
| Fingerprint vs run ID | `experiments.param_hash` | partial | the hash isn't rename-invariant canonical rules; no run manifest | – | S4.04 |
| Holdout protection | `exp_holdout_log`, lab run-wide haircut | partial | no reservation before discovery, no evaluator identity, no atomic reserve | test_research_science | S4.06, S4.12 |
| No count-based promotion | `autopilot.apply_suggestions` skips "live" | partial | **defect**: Playbook says "it has earned live status" after 30 results at +0.15R and shows a progress bar toward that count | – | S4.13, S4.11 |
| Incubator | Playbook Live / Training / Off + lifecycle states | missing | two state vocabularies side by side | – | S4.07 |
| Uncertainty for dependent trades | `robust.cluster_stats`, day-block bootstrap | partial | no aligned time-block portfolio series with inactive periods; no block-length sensitivity | test_research_science | S4.09 |
| Atlas measured against Kora alone | `agents/scorecard.py` | partial | no preselected random rejects, no blinded adjudication, no error classes | test_agents | S6.01–S6.05 |
| Feedback links | `fb_items` (signal_id, target) | partial | no version / hypothesis / experiment / incident / resolution link fields | test_feedback | S6.06 |
| Notion / Sheets | `feedback/adapters.py` (mock-tested) | untestable here | off until you approve the accounts and the data scope | test_feedback | S6.07, S6.08 |
| Today board | `dashboard/today.py` | partial | no pause state; no single "first blocker" line | test_today | S7.01 |
| Load and costs measured | `llm_usage`, `agent_usage`, `gov_scan_stats` | partial | no concurrent-load benchmark | – | S7.07 |
| Test isolation | `tests/conftest.py` | **defect, fixed** | tests that didn't pass a path wrote into `data/trades.db` (Telegram tests) | test_trace | S0.09 (done) |

**Two rule paths for one question:**
- The Playbook's Live / Training / Off labels sit next to the lifecycle states (SHADOW, QUALIFIED, APPROVED, …). Only the lifecycle decides eligibility.
  The S4.07 Incubator replaces the old labels with one routing vocabulary and keeps the old IDs.
- The quote-sampled paper account vs the sim-1.0 forward record: only sim-1.0 counts as evidence. S3.01 labels the paper account as
  "practice paper, not evidence".
