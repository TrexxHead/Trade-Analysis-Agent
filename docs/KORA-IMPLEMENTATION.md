# Kora and Atlas: implementation tracker

This is the persistent checklist the Dec 2026 brief asked for ("Kora and Atlas | Incremental implementation brief").
It sits beside the older working list (`docs/governance/CHECKLIST.md`), whose items stay as they are.

- **Authoritative task record:** `docs/implementation/tasks.yaml`. Each task has an ID, owner, prerequisites, capability,
  acceptance test, status, claims, evidence, proof stamp, cost, next action and review trigger.
- **Checker:** `python3 scripts/check_implementation.py`. It reports missing IDs, cycles, unmapped requirements, false
  completions and stale proofs, with counts by state. `--write` refreshes the block below.
- **Baseline and capability matrix:** `docs/implementation/baseline.md`.
- **Sample decision traces:** `docs/implementation/traces/`.

States are OPEN, READY, IN PROGRESS, BLOCKED, FAILED, AWAITING EVIDENCE and VERIFIED, and only VERIFIED earns a tick.
These claims are tracked separately: code implemented → tests passed → integration verified → prospective evidence sufficient → release approved (by you).
A stage can have finished code and still be waiting for forward data. When a proof's files change, the proof goes stale and the task is re-verified.

## Current status

<!-- tracker:start -->
```
Tasks: 95 · requirements: 87 · excluded (separate): 0
By state: BLOCKED 1 · AWAITING EVIDENCE 2 · VERIFIED 92
Verified (effective, stale proofs excluded): 85/95 (89.5%)
Stale proofs: S4.07, S4.13, S7.06, S7.08, S7.10, X4, S8.04
```
<!-- tracker:end -->

## How a session starts and ends

1. **Start:** read this file and run the checker. Check for intervening changes (`git log`) and re-check BLOCKED tasks.
   Resume from the earliest unresolved dependency.
2. **End:** record the tested revision, completed IDs, failed and blocked IDs, unverified assumptions, cost changes and
   the next ready task in the session log below.

## Checklist for every change (from the brief)

- [ ] Confirm the existing behaviour, baseline result, underlying problem and expected measurable improvement.
- [ ] Verify required code paths, data quality, package compatibility, permissions, compute, storage and budget. Identify the actual dependencies.
- [ ] Select the least expensive approach that meets the acceptance criteria. Record the alternative and the reason for choosing it.
- [ ] Define a failure test and safe rollback before integration. Verify a restore on disposable data before migrations affecting persisted records.
- [ ] Implement the smallest coherent change. Preserve established limits, read-only broker access and historical evidence.
- [ ] Run success, failure, boundary, restart and relevant regression tests. Record exact commands, results, failures and sanitized evidence. Distinguish tests skipped from tests passed.
- [ ] Compare performance, reliability, cost and user impact with the baseline. Verify rollback or flag disablement. Update the tracker and operating instructions.

## Stage sign-off checklists (from the brief)

Each line maps to tasks in `tasks.yaml`. A line is ticked here only when all of its tasks are VERIFIED.

**S0 | Baseline**
- [x] Inventory actual services, databases, providers, agent responsibilities and versions. Trace a full decision and feedback cycle. *(S0.03, S0.04)*
- [x] Record current tests, operating costs, scan delay, storage growth, data coverage and recovery status. Label unknowns. *(S0.05)*
- [x] Build the requirement map, dependency order, blocker register and evidence index. *(S0.07)*

**S1 | Governance**
- [x] Verify authorship separation, blind reviews, unavailable reviewers and deterministic control of all output channels. *(S1.02–S1.05, S1.08)*
- [x] Test approval scope, pause persistence, restart, queued alerts and continued position warnings. *(S1.09–S1.12)*

**S2 | Data**
- [x] Prove as-of correctness, closed-bar handling, delayed feeds, revisions, timezone boundaries and future-data isolation. *(S2.01–S2.07)*
- [x] Verify stable parent IDs, deduplication and separate handling of unavailable, unfilled and unresolved outcomes. *(S2.08–S2.10)*

**S3 | Execution**
- [x] Reconcile simulator outputs on identical inputs. Test spread, currency conversion, partials, gaps and missing quotes. *(S3.01–S3.03, S3.11)*
- [ ] Verify signed fill errors, deal linkage, cost attribution and reporting. Record actual matched coverage separately from fixtures. *(S3.04–S3.10, S3.12)*

**S4 | Research**
- [x] Verify fingerprints, failed-trial history, protected holdout access and prevention of repeat inspection. *(S4.01–S4.06, S4.12)*
- [ ] Test incubation versus failed validation, uncertainty reporting, version changes and human approval boundaries. *(S4.07–S4.11, S4.13)*

**S5 | Experiments**
- [x] Freeze the baseline, common candidate cohort, costs, trial budget and evaluation plan before comparisons. *(S5.01–S5.03, S5.06)*
- [x] Report timing, filter and exit comparisons including missed opportunities, unsupported feeds, negative results and pending forward evidence. *(S5.04, S5.05, S5.07–S5.09)*

**S6 | Agents and feedback**
- [ ] Compare blinded reviews, verified objections, errors, latency and costs on paired cases. *(S6.01–S6.05, S6.11)*
- [ ] Test both external inboxes, duplicate prevention, conflict handling, outages and restore. Verify each destination separately. *(S6.06–S6.08)*

**S7 | Product and infrastructure**
- [ ] Verify desktop and mobile flows, alert consistency, clear blockers and distinction between actual and hypothetical positions. *(S7.01–S7.06)*
- [ ] Measure resource contention, backup recovery, scan delay and ongoing costs under simultaneous workloads. *(S7.07–S7.09)*

**S8 | Final reconciliation**
- [x] Trace a successful and a blocked case end to end. Confirm the read-only boundary, migration safety and rollback. *(S8.01, S8.02)*
- [x] Reconcile every requirement, pending dependency, failed test and postponed item. Independently rerun critical tests against the final revision. *(S8.03, S8.05)*
- [ ] Deliver operating instructions, cost comparison, evidence index, remaining work, review triggers and a clear readiness verdict per capability. *(S8.04)*

## Blocker register

| ID | Missing prerequisite | Affected tasks | Risk | Safe interim behaviour | What unblocks it | Recommended remedy (owner, effort, cost) | Proof to clear |
|---|---|---|---|---|---|---|---|
| B-01 | ~~The 161-item review was not supplied~~ **Cleared 19 Dec:** supplied in chat and reconciled (S0.08) | S0.08 | – | – | – | – | `docs/implementation/review_map.yaml`, `tests/test_review_map.py` |
| B-02 | You say `OPENAI_API_KEY` is already in `.env` on your PC (not checkable from here); no real Atlas review exists yet | S6.11 | No real Atlas evidence until Kora runs with the key | Atlas unavailable means Kora's decision stands; reviews are recorded as unavailable | Kora running on your PC after the update | You: run `doctor.py` once (section 4) | doctor section 4 passes; first real shadow review appears on the Agents page; then your blind checks |
| B-03 | Notion / Sheets accounts and data scope not approved | S6.08 | Mirrors stay off | The durable local queue and Knowledge page keep everything | Your approval of the workspace, sheet and scope | You choose; both free tiers suffice | Each destination reconciled exactly once by capture ID |
| B-04 | Real deals for execution matching | S3.12 | Fill-error figures are fixture-only until real deals exist | The report says "no matched trades yet"; no fill claims | Kora running on your PC after the update | None beyond running it | Matched share and counts on Data health from real deals |
| B-05 | Forward outcomes take time | S5.07, S6.11, the incubator | No candidate can qualify faster | Frozen candidates collect prospective results; nothing is promoted | Time | None | Scheduled review dates in the registry |

## Review reconciliation (S0.08)

The review "Kora and Atlas | Review of the supplied trading-system notes" (18 Dec 2026) has 161 items: A01–A46, B01–B33,
C01–C21, D01–D46 and E01–E15. Each is mapped in `docs/implementation/review_map.yaml` and checked by
`tests/test_review_map.py`, which fails if an ID is missing, if a cited file or test doesn't exist, or if a deferral
has no reason and trigger.

**Result: 134 covered, 17 deferred, 10 excluded.** The third-party returns in the review are never used as targets.

Gaps found during the reconciliation and built in the same change (A27, A28, A29, A31):
- **A27:** account drawdown is now time-weighted with deposits and withdrawals taken out (`src/governance/drawdown.py`).
  The flows come from the terminal's read-only deal history. Before this, a deposit could hide a loss and a withdrawal
  looked like one.
- **A29:** an optional drawdown pause on the Approvals page. Off by default, because your existing limits stay as they
  are. When on, new setups stop being eligible (`RISK_DRAWDOWN_PAUSE`); position warnings keep working.
- **A28:** adding to a position that is already losing is now flagged on Mistakes (`added_to_loser`). Stacking onto a
  winner isn't flagged. Proposed adds were already blocked (`RISK_EXISTING_POSITION`).
- **A31:** a bar far outside the market's own range history (above the 99.5th percentile of its past 500 bars and at
  least 3× the median), or an impossible bar, turns the decision to Watch (`DATA_ABNORMAL_BAR`). Boom/Crash spikes that
  are normal for those markets don't trigger it.

Deferred, with what is built and what would reopen each:

| ID | Built | Missing | Revisit when |
|---|---|---|---|
| A18 | late-entry gate, distance from trigger, delay split | late vs on-time outcome comparison | 30 resolved late-flagged candidates |
| D10, D24 | the lab's nearby-settings robustness stage | a predeclared grid and tolerance in the preregistration, neighbours counted as trials | before any first approval of a lab-born strategy |
| D45 | future perturbation, null pipelines, cost shocks, best-cluster removal | time-shift tests, full leave-one-cluster-out | same |
| D02 | both bounds for ambiguous bars | M1 history | ambiguous bars move results materially |
| B29 | US release figures with first-seen time (X1) | other data types and countries | a licensed, timestamped source for a hypothesis |
| A32, A33, A36 | – | exchange crypto, CCXT | you name a venue and a hypothesis |
| A38, A40, A41, A42, A46 | benchmark: no limit found | TA-Lib, PostgreSQL, Redis, Ubuntu, a VPS provider | a measured bottleneck or downtime |
| B32, E03, E06 | – | advanced methods, equities | a documented failure or an equity study |

Excluded: A02, B22, B27, C14, C20, E01, E05, E13, E15 (anecdotes, biographies, quotas, equity-insider data and automated
execution), plus A39 (no framework change: the benchmark found nothing a switch would fix).

## Evidence index

| Evidence | What it proves | Path |
|---|---|---|
| Tracker checker tests | missing ID, cycle, false completion, stale proof are all caught | `tests/test_tracker.py` |
| Decision traces | the path from bars to backup: eligible, blocked and adverse; reproducible by fingerprint | `docs/implementation/traces/*.json`, `scripts/trace_decision.py`, `tests/test_trace.py` |
| Test isolation | tests can't write into `data/trades.db` | `tests/conftest.py`, `tests/test_trace.py` |
| Review reconciliation | all 161 review items mapped to proof, deferred with a trigger, or excluded with a reason; evidence must exist | `docs/implementation/review_map.yaml`, `tests/test_review_map.py`, `tests/test_review_gaps.py` |
| Final boundary checks | old records readable after migration, no order path, no self-eligible strategy, providers fail safe | `tests/test_final_boundary.py`, `tests/fixtures/db_3ecc609.sql` |
| UI audit | 1280/390/320 px: no overflow or JS errors, keyboard focus rings, axis labels, offline notice, chart in 1 action, feedback in 2 | `scripts/ui_audit.js`, `docs/implementation/ui_audit.md`, `docs/implementation/screens/` |
| Load benchmark | scan delay, memory, DB contention, storage growth, queue age and spend with everything running at once | `scripts/bench_load.py`, `docs/implementation/bench_load.md`, `tests/test_bench.py` |
| Release figures | BLS actuals with first-seen times, capped polling, fail-safe | `src/ingest/releases.py`, `tests/test_releases.py` |
| History depth | backfill pages back, survives rate limits, resumes; depth per series on Data health | `scripts/backfill_history.py`, `tests/test_history_depth.py` |

## Cost register

Pricing date: 19 Dec 2026 (USD). "Existing" means something you already have; first-year incremental cash cost = setup + 12 × monthly recurring + usage.

| Item | Current | Incremental setup | Monthly recurring | Usage driver | First-year incremental | Notes |
|---|---|---|---|---|---|---|
| Claude (chat, narratives) | existing; actual spend unknown here (Settings → AI shows it) | $0 | unknown | messages, briefs with narratives (off by default) | $0 incremental by this brief | daily/monthly caps (`llm_budget`) are enforced before each call |
| OpenAI (Atlas) | $0 so far (no key) | $0 | ≤ $1.00 (cap) | reviews per day | ≤ $12.00 | `gpt-6-luna` $0.10 / $0.50 per 1M tokens (Dec 2026 pricing page); caps checked before every call |
| Market data | free (Deriv public, MT5 via your broker) | $0 | $0 | – | $0 | – |
| Release figures (X1) | BLS public API, free | $0 | $0 | US releases (CPI, jobs, PPI): one request covers every series | $0 | unregistered limit 25 requests/day per IP; Kora caps itself at 12 and stops on BLS's limit message; a free `BLS_API_KEY` raises the limit to 500 |
| Notion / Google Sheets mirrors | off (B-03) | $0 | $0 on free tiers | feedback notes | $0 | stay off until you approve the workspace, sheet and scope |
| Hosting | your PC (existing) | $0 | electricity unknown | uptime | $0 incremental | the load benchmark (`docs/implementation/bench_load.md`) found no capacity limit: no lock errors, scans on schedule with everything at once |
| Windows VPS (option, not bought) | not used | not priced here (provider-specific) | not priced here | uptime only | setup + 12 × monthly, to be filled from a real quote | `docs/vps_setup.md`. Justified only if Data health → Uptime shows laptop-caused downtime; keep it only if missed scans fall materially over 30 days |
| Remote access | Tailscale free personal plan (existing) | $0 | $0 | – | $0 | – |
| Backups and storage | local disk (existing) | $0 | $0 | DB growth: measured monthly by the Reviews job (Data health → Reviews → storage growth) | $0 | the benchmark wrote about 3.8 MB in 40 s of compressed, everything-at-once load; real growth is far slower; offsite folder is your choice |
| Monitoring | built-in `/healthz`, optional free heartbeat, review cadences (S7.09) | $0 | $0 | – | $0 | daily/weekly/monthly/quarterly checks run inside Kora; results on Data health → Reviews |
| Maintenance | developer hours (labour kept separate: no rate supplied) | – | – | – | – | – |

## Review cadences

These run inside Kora (`src/ops/reviews.py`, called each scan). Data health → **Reviews** shows each one's last run,
last all-clear, next due date and results. A failing automatic check opens a `review` incident; it resolves when the
check passes. Checks marked "needs you" never raise incidents and are never reported as done on your behalf.

| Cadence | Owner | Checks | On failure |
|---|---|---|---|
| Daily | Kora (automatic) | feed and data gaps, scan lag, failed workers, overdue mirror sync, account sync age, backup age, AI spend against caps | incident on Today and Data health |
| Weekly | you, on the Sunday audit | incidents open over a week, failures repeated 3+ times, open cost investigations, untriaged feedback, Atlas's blind-check verdict, research candidates whose registered review date has arrived | listed in the recap and on Data health |
| Monthly | you (Kora checks what it can see) | restore drill age and result, storage growth, Atlas cost per real catch, services switched on with no use | incident for an overdue drill; the rest is listed |
| Quarterly | you | context filter vs the no-filter baseline, dashboard password and devices, recovery procedure, components with measured low value | listed with a proposal; nothing is removed automatically |

Not automated (stated on the page too):
- The restore drill itself needs your PC: `py -3.13 scripts/backup_kora.py --drill`.
- Reviewing Tailscale devices is a person's job.
- Offsite copies are checked only when `KORA_BACKUP_OFFSITE_DIR` is set.

## Session log

| Date | Revision tested | Completed | Failed / blocked | Unverified assumptions | Cost changes | Next ready task |
|---|---|---|---|---|---|---|
| 2026-12-19 | 3ecc609 + S0 work | (see tracker) | B-01..B-05 | PC-only measurements unknown | none | S1.06 |
| 2026-12-19 | 39f1ed9 (S1) | S1.01–S1.12 verified; 375 tests | none new | Atlas live behaviour only mock-tested | none | S2.01 |
| 2026-12-19 | 39f1ed9 + S2 work | S2.01–S2.10 verified; 392 tests. Fixed a real leak: `closed_bars()` dropped only the last bar, so a replay given future bars could see them | none new | old candles (no `available_at`) replay only under a stated arrival assumption, or are excluded in strict mode | none | S3.01 |
| 2026-12-19 | c0c2189 + S3 work | S3.01–S3.11 verified; 411 tests. Execution ledger per leg from read-only deals, signed adverse error, delay split, report on Data health, investigations, versioned recalibration, ambiguity bounds. Quote-sampled paper and the scripts-only backtester labelled as not evidence | S3.12 awaits your PC's deal history | deal `reason` (SL/TP) assumed present in MT5 history; manual closes have no expected price | none | S4.01 |
| 2026-12-19 | da490d3 + S4 work | S4.01–S4.13 verified; 437 tests. Preregistration, fingerprint vs run ID, near-duplicates, reserved windows with evaluator identity (found and fixed a race: a schema call inside the lock committed early), metrics, aligned-block bootstrap, Holm/BH/interim plan, TSLA fixtures, Incubator view; "earned live status" and the progress bars removed; the lab flags for review only on P1 evidence | none new | reserved windows protected in code, not a separate store (stated in `isolation_limits()`) | none | S5.01 |
| 2026-12-19 | b1a6d86 + S5 work | S5.01–S5.09 verified; 449 tests. XAUUSD 4H/1H/15m study run on a year of Deriv data: B0 −0.173R over 145 trades, no component survives Holm (chandelier trail +0.25R paired, p 0.005, needed ≤ 0.0045); Model D −0.054R over 69. Polite resumable backfill script added (X3) | none | results are development evidence only: prior access to this history is unknown | free (Deriv public feed) | S6.01 |
| 2026-12-19 | 4333876 + S6 work | S6.01–S6.07, S6.09, S6.10 verified; 476 tests. Random sample of rejects (keyed hash, fixed before review, weighted 1/p); blind adjudication page with error classes; selection-weighted, day-clustered metrics; routing-narrowing proposals decided by a person; agreement never boosts; feedback links + versioned note corrections; mirror restore, reconnect, idempotency, conflicts; secrets, broker ids and held-out results scrubbed; cause classification for every resolved review; five-check retraining gate | S6.08 (your approval), S6.11 (needs the OpenAI key + your blind checks) | the cause classifier sees regime only when the signal context stored one | none (classification and metrics are free) | S7.01 |
| 2026-12-19 | 45bdee9 + S7 work | S7.01–S7.10 and X1–X4 verified; 499 tests. Today: top position warning, pause, feed age, first blocker (a quiet day is valid). Workspace: optional 5M, "Known at" view of what was known then (current decision hidden), confirmation/expiry/distance, hypothetical vs actual lines. Research: frozen candidates, failed checks, history, prior failures, sample and range instead of a bare percentage. Positions → Costs and process: actual/demo/paper/shadow kept apart. Knowledge: note → decision → critique → experiment → resolution. Review cadences. Load benchmark (no infrastructure change justified). X1 BLS actual figures with first-seen time; X2 VPS guide; X3 backfill test found and fixed a rate-limit wait that used up a page; X4 UI audit at 1280/390/320 found and fixed missing focus rings, no offline notice, an empty note bar and a sparse 320 px time axis | none new | BLS live polling not exercised here (the sandbox IP had hit BLS's daily limit); benchmark ran on the build container, not the PC | BLS free; optional free BLS key | S8.01 |
| 2026-12-19 | 554975e + S8 work | S8.01–S8.05 verified; 508 tests. Three reproducible traces (eligible, blocked, adverse) with fingerprints; a pre-brief database (3ecc609) opens, migrates additively, keeps its rows and renders the hub; no order path; no self-eligible strategy; missing providers fail safe. Sign-off lines now tick from the tracker. Final report, readiness verdicts and PC commands added | S0.08 (review file), S6.08 (your approval) | S3.12 and S6.11 wait for your PC's deals and the OpenAI key; nothing was measured on your PC | none | your Sunday audit (see Next evidence review) |
| 2026-12-19 | ed8da22 + S0.08 work | S0.08 verified; 520 tests. All 161 review items mapped in `docs/implementation/review_map.yaml`: 134 covered with proof, 17 deferred with a reason and trigger, 10 excluded with a scope reason. Four gaps built: flow-adjusted drawdown (deposits and withdrawals removed) with an opt-in drawdown pause (off by default, set with a reason), an averaging-down mistake flag, an abnormal-bar check from each market's own history (WATCH), and the role map's wrong file names fixed | S6.08 (your approval) | the drawdown needs MT5 balance deals and equity readings from your PC; nothing measured there yet | none | S6.11 once Atlas has run on your PC |
| 2026-12-19 | b14f75d + PC fix | 522 tests. Your PC: `bench_load.py` crashed on Windows (`resource` is Linux/macOS only). Peak memory now comes from the Windows API (standard library, nothing to install); worker DB connections close so Windows can delete the temp folder; a crashed worker is now reported instead of vanishing; a test fails if any script or module imports a Unix-only module at the top | none | the Windows memory call is tested only for degrading safely here (no Windows in the container) | none | re-run `bench_load.py` on your PC |
| 2026-12-22 | PC fix: database is locked | 528 tests. Your PC: the service printed `database is locked` every tick and sent nothing to Telegram. Cause: Kora's lab wrote its experiment ledger in one open transaction and committed only at the end of the run (12-minute budget), and SQLite allows one writer, so every other write waited 15 s and failed; the loop then skipped alerts, briefs and the rest of the tick. The lab starts 10 min after every service start when due, so restarting didn't help. Fix: each ledger write commits at once; the loop logs one "database busy" line a minute and carries on; a second Kora service window now refuses to start | none | reproduced and fixed here (sim data, transaction tracer); not yet run on your PC | none | update, restart, watch for briefs and Telegram replies |
| 2026-12-22 | PC benchmark + encoding fix | 529 tests. `bench_load.py` ran on your PC (Windows, 2 CPUs): scans stayed on time under load (p95 delay 0.17 s), 0 'database is locked' errors in the benchmark, scans 1.8× slower while research runs (CPU, not the database). Saved in `bench_load_pc.md` from the run's own output, because the run crashed saving its report: Windows writes text as cp1252, and the report has '≈'. Every text read/write now names UTF-8 (a test checks it); PC runs save to `data/bench/` (not in git) so they never leave a changed file that blocks the update's `git pull` | none | the benchmark uses simulated candles and a stand-in Atlas | none | restore the file the crashed run changed (see the chat), then update |
| 2026-12-31 | Lag, all Deriv markets, efficiency (first draft) | 548 tests. Your report: delayed prices, very high "ms". Causes and fixes in `docs/implementation/feed_speed.md`: MT5 price reads slept up to 3 s per closed market every 2 s tick (now never); every catalogue market was read or streamed (now only the live set: scan list, positions, open charts); candle history re-downloaded every scan (now incremental: 815 kB → 12 kB a scan on Deriv); scans held up feed writes. The chip shows price age instead of round-trip ms. All 95 Deriv markets in the catalogue with history kept for all (6.9 MB once, ≈ 3 MB a day); a Markets page with lists, and Kora scans the list you choose. gzip responses, a lighter `/api/live`, old analyses thinned. Fixed an Analytics crash when the start balance is unknown | none | measured on Deriv's feed in the build container; the MT5 fix is tested against a stand-in only | none (Deriv's feed is free) | update, then check the chip reads "live" with MT5 open |
| 2027-01-01 | TradingView-inspired workspace (draft 1) | 572 tests. From your two TradingView reviews (audit: `docs/implementation/tradingview_review.md`). Chart: weekly bars, pinned timeframes, in-place switching with a race guard, chart types incl. Heikin Ashi (labelled), log scale, countdown on the server clock, undo/redo, lock/hide/duplicate, object list with save state, session tools (Tokyo/London/NY, daily open, NY 9:30 box, 5 AM zone), fractals, labelled tools, simple view. Ctrl+K search over all 95 markets ("XAU" → XAUUSD first). Multi-chart 1/2/4 with per-chart market and timeframe and saved layouts. Position tool sizes lots from equity with the spread charged (display only). Gold/silver Model A/D checklists. Guardrails (daily loss, trades a day, spread; informational). Lab: deflated Sharpe on every birth and PBO per search; context model feature importance | none | build container only, sandbox data; no PC measurement | none | update, Ctrl+F5, try Ctrl+K "xau", Sessions and the position tool on XAUUSD |
| 2027-01-01 | Platform pass (two run-throughs): sections, Since you last looked, Market DNA, speed | 586 tests. Findings and changes in `docs/implementation/platform_review_jan2027.md`. Sidebar 14 → 10 entries with Today as the one home page (Dashboard merged; equity curve to Analytics). Scanner, All markets and Calendar under Markets; Growth with the journal; Setups replay in Strategy Lab. Today: greeting, DST-correct session pills, 1% focus, one status bar, and "Since you last looked" from real records. Market DNA per market: activity heatmap, sessions, high/low timing, range used by this hour, today's range percentile, streaks (drift test corrected for 168 hours). Icons 347 kB → 37 kB; font no longer blocks. Session clock now follows daylight saving. Second run-through: Settings section bar and folded watchlist (5,244 → 4,028 px), Playbook folds empty markets (1,936 → 1,125 px), Kora folds idle strategy scans, G-then-letter page keys and a ? shortcut sheet | none | build container, simulated data; no PC measurement | none | update, Ctrl+F5, open Today twice a few hours apart, open a market's breakdown for its DNA |

## Final report (Step 8)

Revision tested: the commit that adds this section, on branch `claude/happy-bardeen-pfyf23` (draft PR #6, base
`claude/nifty-cerf-oqqv2t`). Environment: Linux build container, Python 3.13, sandbox data only. Nothing here was run on
your PC, against your MT5 terminals or against a paid provider.

### What changed

About 120 files since the pre-brief revision `3ecc609` (additions only to the database; no table or column removed).

| Area | Main paths |
|---|---|
| Tracker | `docs/KORA-IMPLEMENTATION.md`, `docs/implementation/tasks.yaml`, `src/ops/tracker.py`, `scripts/check_implementation.py` |
| Governance (S1) | `src/governance/authorship.py`, `pause.py`, `presentation.py`, `decision.py`, `gate.py`, `ledger.py` |
| Data timeline (S2) | `src/store/candles.py` (arrival time, revisions), `src/governance/outcomes.py`, `src/ingest/quality.py` |
| Execution (S3) | `src/governance/execution.py`, `src/sim/engine.py` |
| Research (S4) | `src/governance/protect.py`, `incubator.py`, `evaluate.py`, `robust.py` |
| XAUUSD study (S5) | `scripts/xau_mtf_study.py`, `src/analyst/mtf_study.py`, `docs/research/xau_mtf_study.md` |
| Atlas evaluation and feedback (S6) | `src/agents/evaluation.py`, `orchestrator.py`, `src/feedback/*` |
| Product and operations (S7) | `src/dashboard/today.py`, `portfolio.py`, `app.py`, templates, `static/*`; `src/ops/reviews.py`; `scripts/bench_load.py`, `scripts/ui_audit.js` |
| Extras | X1 `src/ingest/releases.py`; X2 `docs/vps_setup.md`; X3 `scripts/backfill_history.py`; X4 UI audit fixes |

### Migration and rollback

- **Migration:** automatic, at start-up, additive only (`CREATE TABLE IF NOT EXISTS`, `ALTER TABLE … ADD COLUMN`). Tested on a
  database written by the pre-brief code (`tests/fixtures/db_3ecc609.sql`, synthetic): every old table and column is
  kept in place, every row is still there, old decisions and feedback read through today's code, the hub's pages render,
  and the append-only triggers still refuse edits (`tests/test_final_boundary.py`).
- **Before updating:** take a backup. `update_kora.bat` does not do this for you.
- **Rollback:** because nothing was removed or retyped, older code still opens the migrated file and ignores the new
  tables. To go back: stop Kora, check out the previous revision, start Kora. If a file is ever damaged, restore the
  backup taken before the update (`--restore`, below) into an empty folder and swap it in.

### Tests run and actual results

| Command | Result |
|---|---|
| `python3 -m pytest -q` (whole suite, final revision) | 508 passed, 0 failed, 0 skipped (about 54 s) |
| `python3 scripts/check_implementation.py` | structure OK; counts in "Current status" above |
| `python3 scripts/trace_decision.py` | three traces written; fingerprints match the committed ones (`tests/test_trace.py`) |
| `node scripts/ui_audit.js http://127.0.0.1:5087` (sandbox dashboard) | 39 page loads at 1280/390/320 px clean; keyboard, axes, offline and reach checks pass |
| `python3 scripts/bench_load.py` (40 s) | p95 scan delay 0.01 s, 0 lock errors, about 50 MB memory; no infrastructure change justified |

Skipped, not passed: anything needing your PC, MT5, a real OpenAI or Notion/Sheets account, or BLS from a fresh IP.

### Decision traces (reproducible)

`docs/implementation/traces/trace_{eligible,blocked,adverse}.json`, from `python3 scripts/trace_decision.py`. Each one
runs on synthetic data in a throwaway database and carries a fingerprint of everything except random ids. A re-run gives
the same fingerprint.

- **Eligible:** bars → analysis → candidate → decision *Eligible for review* → Atlas in shadow → no channel configured,
  nothing sent → paper outcome won on sim-1.0 → feedback linked to the decision → backup verified.
- **Blocked:** same inputs without your approval: *Watch*, reason `SCOPE_NOT_APPROVED`. It would never alert.
- **Adverse:** eligible, then price falls through the stop. Paper outcome −0.88R (gross −0.78R, costs 0.10R). You
  "enter" 25 minutes late and 1.20 worse, which is 0.12R, recorded read-only as an execution leg. The cause classifier
  says **unresolved**: the late entry is within tolerance and a 3-trade record is too short to call the loss normal.
  The raw note stays as written and a versioned correction is kept beside it.

### The four boundary checks (final revision)

| Check | Result | Proof |
|---|---|---|
| Old records stay readable | pass | `tests/test_final_boundary.py::test_old_database_opens_migrates_additively_and_keeps_its_rows`, `::test_hub_pages_render_on_the_old_database` |
| No order-capable path | pass | `tests/test_no_order_paths.py` (static scan of every source file), re-run by `::test_no_order_capable_path_exists` |
| No new strategy becomes eligible by itself | pass: a scope with an excellent record but no approval stays *Watch*; Kora, Atlas, the lab, schedulers and mirrors can't approve; only the hub's approval route and the sandbox fixture call `approve` | `::test_no_new_strategy_becomes_eligible_by_itself` |
| Missing providers fail safe | pass: BLS down records nothing; mirrors off keep notes queued; Claude without a key answers plainly; Atlas without a key makes no call and Kora's decision stands; the Deriv fallback is never more than Watch | `::test_missing_or_failing_providers_fail_safe` |

### Where each item stands

| Status | Items |
|---|---|
| **Verified, already existed** | analysis-only boundary; fail-closed decisions; human-only approval scoped to a version; kill switch; finished bars only; rejected candidates kept; backups with a daily restore test |
| **Implemented and tested here** | authorship and blind reviews, required reviews, pause with position warnings kept (S1); as-of inputs, replay isolation, parent IDs, outcome vocabulary (S2); per-leg execution ledger, signed fill error, ambiguity bounds (S3); preregistration, fingerprints, protected holdout, incubator, multiple-testing control (S4); XAUUSD 4H/1H/15m study run (S5); random reject sampling, blind adjudication, weighted metrics, cause classification, feedback links and corrections (S6); Today, workspace, research, costs and knowledge surfaces, review cadences, load benchmark, UI audit (S7); release figures, VPS guide, backfill, mobile pass (X1–X4); final traces and boundary checks (S8) |
| **Awaiting outside evidence** | S3.12 real matched fills (needs Kora running on your PC with real deals); S6.11 Atlas paired evidence (the key is in your `.env`; needs Kora running on the PC, then your blind checks); S5 forward results for frozen candidates (needs time) |
| **Blocked on you** | S6.08 approval of a Notion workspace / Google Sheet and the data scope |
| **Deferred (not in this brief)** | a VPS purchase; moving research into its own process (only if the benchmark on your PC shows scan slippage); a paid data source |

### Readiness verdict per capability

| Capability | Verdict | Why |
|---|---|---|
| Analysis, decisions and alerts | **Ready** | fail-closed, traced end to end, boundary tests pass |
| Live use of any setup | **Not ready, by design** | no scope has a fresh sim-1.0 forward record that passes the gates and your approval; built-in setups average about −0.10R after costs |
| XAUUSD 4H/1H/15m components | **Not ready** | the study found no component that survives the multiple-testing correction; results are development evidence only |
| Execution-quality reporting | **Ready to collect, no results yet** | works on fixtures; real numbers need your deals |
| Atlas as a reviewer | **Shadow only** | no real reviews yet; veto stays off until the blind checks show it catches real errors at an acceptable cost |
| Feedback mirrors (Notion/Sheets) | **Off** | waiting for your approval |
| Release figures (US) | **Ready, limited** | BLS covers US CPI, jobs and PPI only; tested with fixtures, not yet live from your PC |
| Running on your PC vs a VPS | **Stay on the PC for now** | the benchmark found no capacity limit; Data health → Uptime gives a verdict after 14 days |

No claim here says Kora is more profitable, that a provider sync worked, or that live evidence is adequate: none of that
has been measured yet.

### Commands to run on your PC (Git Bash)

```bash
py -3.13 scripts/backup_kora.py --now
```
```bash
py -3.13 scripts/doctor.py
```
```bash
py -3.13 scripts/backup_kora.py --drill
```
```bash
py -3.13 scripts/bench_load.py
```
```bash
py -3.13 scripts/backfill_history.py XAUUSD XAGUSD V75 BOOM1000 CRASH1000 --tf M5 --tf M15
```
```bash
py -3.13 scripts/rerun_sim.py
```
```bash
py -3.13 scripts/feedback_sync.py --plan
```
Restore, if ever needed: `py -3.13 scripts/backup_kora.py --restore <snapshot> --to <empty folder>`.

### Settings and access (names only, values stay in `.env`)

- `OPENAI_API_KEY` (optional `KORA_ATLAS_MODEL`): already in your `.env`; Atlas runs in shadow, capped at $0.10 a day / $1 a month.
- Approvals page → **Pause at a drawdown** (`governance.drawdown_pause_pct`, default 0 = off): new, from the review (A29).
- `BLS_API_KEY` (optional, free): raises the BLS limit from 25 to 500 requests a day. Without it Kora uses at most 12.
- `NOTION_TOKEN`, `KORA_NOTION_DB`, `KORA_SHEET_ID`, `GOOGLE_SHEETS_TOKEN`: only after you approve the workspace and scope.
- Settings → Atlas: `reject_sample_rate` (default 0.10, max 0.5) and `reject_max_day` (default 4).

### Next evidence review

- **First Sunday audit after the update:** Data health → Reviews (weekly checks), Incidents, Execution quality (are your
  deals matching?), Agents → Blind checks once Atlas is on.
- **After 14 days:** Data health → Uptime verdict (PC vs VPS).
- **Each frozen candidate's registered review date** (Research → Frozen candidates): stop or continue on the
  preregistered rule, never on a peek.
- **Monthly:** restore drill and storage growth (Reviews → monthly).
