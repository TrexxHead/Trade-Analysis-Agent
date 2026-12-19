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
By state: OPEN 5 · BLOCKED 2 · AWAITING EVIDENCE 2 · VERIFIED 86
Verified (effective, stale proofs excluded): 86/95 (90.5%)
Structure OK: no missing IDs, cycles, false completions or stale proofs.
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
- [ ] Inventory actual services, databases, providers, agent responsibilities and versions. Trace a full decision and feedback cycle. *(S0.03, S0.04)*
- [ ] Record current tests, operating costs, scan delay, storage growth, data coverage and recovery status. Label unknowns. *(S0.05)*
- [ ] Build the requirement map, dependency order, blocker register and evidence index. *(S0.07)*

**S1 | Governance**
- [ ] Verify authorship separation, blind reviews, unavailable reviewers and deterministic control of all output channels. *(S1.02–S1.05, S1.08)*
- [ ] Test approval scope, pause persistence, restart, queued alerts and continued position warnings. *(S1.09–S1.12)*

**S2 | Data**
- [ ] Prove as-of correctness, closed-bar handling, delayed feeds, revisions, timezone boundaries and future-data isolation. *(S2.01–S2.07)*
- [ ] Verify stable parent IDs, deduplication and separate handling of unavailable, unfilled and unresolved outcomes. *(S2.08–S2.10)*

**S3 | Execution**
- [ ] Reconcile simulator outputs on identical inputs. Test spread, currency conversion, partials, gaps and missing quotes. *(S3.01–S3.03, S3.11)*
- [ ] Verify signed fill errors, deal linkage, cost attribution and reporting. Record actual matched coverage separately from fixtures. *(S3.04–S3.10, S3.12)*

**S4 | Research**
- [ ] Verify fingerprints, failed-trial history, protected holdout access and prevention of repeat inspection. *(S4.01–S4.06, S4.12)*
- [ ] Test incubation versus failed validation, uncertainty reporting, version changes and human approval boundaries. *(S4.07–S4.11, S4.13)*

**S5 | Experiments**
- [ ] Freeze the baseline, common candidate cohort, costs, trial budget and evaluation plan before comparisons. *(S5.01–S5.03, S5.06)*
- [ ] Report timing, filter and exit comparisons including missed opportunities, unsupported feeds, negative results and pending forward evidence. *(S5.04, S5.05, S5.07–S5.09)*

**S6 | Agents and feedback**
- [ ] Compare blinded reviews, verified objections, errors, latency and costs on paired cases. *(S6.01–S6.05, S6.11)*
- [ ] Test both external inboxes, duplicate prevention, conflict handling, outages and restore. Verify each destination separately. *(S6.06–S6.08)*

**S7 | Product and infrastructure**
- [ ] Verify desktop and mobile flows, alert consistency, clear blockers and distinction between actual and hypothetical positions. *(S7.01–S7.06)*
- [ ] Measure resource contention, backup recovery, scan delay and ongoing costs under simultaneous workloads. *(S7.07–S7.09)*

**S8 | Final reconciliation**
- [ ] Trace a successful and a blocked case end to end. Confirm the read-only boundary, migration safety and rollback. *(S8.01, S8.02)*
- [ ] Reconcile every requirement, pending dependency, failed test and postponed item. Independently rerun critical tests against the final revision. *(S8.03, S8.05)*
- [ ] Deliver operating instructions, cost comparison, evidence index, remaining work, review triggers and a clear readiness verdict per capability. *(S8.04)*

## Blocker register

| ID | Missing prerequisite | Affected tasks | Risk | Safe interim behaviour | What unblocks it | Recommended remedy (owner, effort, cost) | Proof to clear |
|---|---|---|---|---|---|---|---|
| B-01 | `Kora-Feedback-Review.md` (161 review IDs) was not supplied | S0.08 | Ideas in the review may be unmapped | Work from the brief alone; the reconciliation stays visible and open | You send the file | You: attach it in chat (1 min, free) | Every ID mapped, excluded with a scope reason, or deferred |
| B-02 | OpenAI key not yet in `.env` | S6.11 | No real Atlas evidence | Atlas unavailable means Kora's decision stands; reviews are recorded as unavailable | `OPENAI_API_KEY` in `.env`, then `doctor.py` | You: 5 min; spend capped at $0.10 a day / $1 a month | doctor section 4 passes; first real shadow review appears on the Agents page |
| B-03 | Notion / Sheets accounts and data scope not approved | S6.08 | Mirrors stay off | The durable local queue and Knowledge page keep everything | Your approval of the workspace, sheet and scope | You choose; both free tiers suffice | Each destination reconciled exactly once by capture ID |
| B-04 | Real deals for execution matching | S3.12 | Fill-error figures are fixture-only until real deals exist | The report says "no matched trades yet"; no fill claims | Kora running on your PC after the update | None beyond running it | Matched share and counts on Data health from real deals |
| B-05 | Forward outcomes take time | S5.07, S6.11, the incubator | No candidate can qualify faster | Frozen candidates collect prospective results; nothing is promoted | Time | None | Scheduled review dates in the registry |

## Evidence index

| Evidence | What it proves | Path |
|---|---|---|
| Tracker checker tests | missing ID, cycle, false completion, stale proof are all caught | `tests/test_tracker.py` |
| Decision traces | the path from bars to backup, eligible and blocked | `docs/implementation/traces/*.json`, `tests/test_trace.py` |
| Test isolation | tests can't write into `data/trades.db` | `tests/conftest.py`, `tests/test_trace.py` |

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
