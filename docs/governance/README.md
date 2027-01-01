# Kora governance: Stage 1 (K00–K04)

Kora is an **analysis-only decision-support system**. This folder records how a setup becomes "eligible for
your review" on the live account, and what keeps that honest.

| Doc | What's in it |
|---|---|
| [adr.md](adr.md) | Architecture decisions ADR-001 to ADR-005 |
| [k00_audit.md](k00_audit.md) | Repository audit: findings, discrepancies, source inventory, risk register |
| [runbook_backup_restore.md](runbook_backup_restore.md) | Backups, restore drills, heartbeat, `/healthz` |

## Policy P1 (`src/governance/policy.py`, version `P1-2026.12`)

**Lifecycle per scope.** A scope is one setup on one market, e.g. `trend_pullback|XAUUSD`.

```
DISCOVERED → HISTORICAL_VALIDATION → SHADOW ⇄ QUALIFIED → APPROVED
                                       ↑          ↓            ↓
                                       └──── QUARANTINED ← ────┘      any → RETIRED (→ SHADOW to reinstate)
```

- Everything starts in **SHADOW**: Kora records its signals and resolves them forward, but nothing is sent to the live account.
- **SHADOW → QUALIFIED** is automatic (Kora) when the forward record passes every gate below. It goes back to SHADOW
  automatically when the evidence stops passing.
- **QUALIFIED → APPROVED** happens only when a **person** acts in the hub (Strategy Lab → Approvals). A reason is
  required. Approval is refused unless the evidence still passes at that moment. It is bound to the rule version hash
  and the simulator version, and expires after 90 days at most. Telegram and the chat can't approve.
- **Quarantine** (suppress) and demotion can be automatic. Kora never promotes.
- **Watch exceptions** are given by you, last at most 30 days, and only ever produce WATCH (demo / paper), never
  ELIGIBLE. Quarantined or retired setups can't get one.

**Qualification gates** (`src/governance/evidence.py`). Only outcomes from the shared simulator `sim-1.0`, with known
costs, count:

| Gate | Threshold |
|---|---|
| Resolved forward outcomes | ≥ 30 |
| 95% t-interval lower bound of net R | > 0 |
| Mean net R under the *severe* cost scenario (3× spread + 0.25 ATR slip) | > 0 |
| Both halves of the record | positive |
| Max drawdown | ≤ 10R |
| Worst single outcome | ≥ −3R |
| Current loss streak | < 8 |

These are **review gates, not proof**. The interval assumes independent trades; clustered signals make the true
interval wider. Results from before `sim-1.0` (legacy calibration and resolver) are counted and shown as
"older results don't count".

**Automatic quarantine of an APPROVED scope:** after 20 or more outcomes with a negative net mean, or a streak of 6 losses.

**Per-signal decision** (`src/governance/decision.py`). The worst status wins and every reason is listed:
`DATA_UNAVAILABLE < EXPIRED < INVALIDATED < NOT_ELIGIBLE < NO_SETUP < WATCH < WAIT_FOR_CONFIRMATION < ELIGIBLE_FOR_REVIEW`.
The gates, in order:

1. Kill switch.
2. Simulated data.
3. Service, quote and bar staleness.
4. Market closed.
5. Expiry.
6. Price through the stop.
7. Late entry.
8. Scope approval, version and engine checks, or a watch exception.
9. Unvalidated precision variant.
10. Confidence.
11. Spread unknown or too wide.
12. Net RR after costs.
13. Size: minimum lot vs risk cap, and margin.
14. Account mode, staleness and demo-only reading.
15. Existing, correlated or too many open positions.
16. News window, and a stale calendar for non-synthetics.

Settings can tighten the thresholds but never loosen them past `HARD_FLOORS`. Any exception during evaluation
gives NOT_ELIGIBLE, and a missing decision is treated as not eligible.

**What this means right now:** no scope has fresh forward evidence on `sim-1.0` yet, so **no live-account alerts will
fire** until one qualifies and you approve it. Briefs still list WATCH (demo / paper) ideas, each with its reason.

## Backlog status

| ID | Item | Status |
|---|---|---|
| K00 | Repository audit, baseline, plan | **Done**. See [k00_audit.md](k00_audit.md). Baseline: 134 tests passing. |
| K01 | Fail-closed policy, human approval, no execution | **Done**: `src/governance/*`, order paths removed (ADR-001), playbook/autopilot can't promote |
| K02 | Shared simulator | **Partly done**: `src/sim/engine.py` (sim-1.0) is used for forward resolution of new plans and strategy signals. Calibration, `rules.simulate`, `smc.simulate`, the autopilot and paper are **not repointed yet**. |
| K03 | Immutable ledger | **Done**: `gov_lifecycle_events`, `gov_signals`, `gov_decisions` (append-only triggers), engine-versioned columns on `kora_plans` |
| K04 | Backup / restore / heartbeat | **Done**: `src/ops/backup.py`, `src/ops/health.py`, `scripts/backup_kora.py`, `/healthz`, service schedule |
| K05 | Feedback + Notion / Sheets sync | Not started. Needs your approval of the workspace / account and data scope. |
| K06 | Data reliability (forming bar, gaps, clocks) | Not started. The forming-bar finding is logged in the K00 audit. |
| K07–K14 | Research science, UI destinations (Today / Workspace / Portfolio / Research / Knowledge) | Not started |

## Migration and rollback

- **Additive only.** New tables (`gov_*`) and new nullable columns on `kora_plans`. Nothing is dropped or rewritten.
- **One-time migration** (`lifecycle.migrate_legacy_playbook`, flag `fix_governance_p1_done`):
  - The kv `playbook` is copied to `playbook_backup_pre_p1` first.
  - Each legacy LIVE entry gets a SHADOW migration event saying it is *not* an approval.
  - The kv `playbook` itself is untouched.
- **Rollback:** `git revert` the governance commits (or check out the previous commit) and restart Kora. The extra
  tables and columns are ignored by the old code. To restore the old playbook state exactly, copy kv
  `playbook_backup_pre_p1` back to `playbook`. This would also bring back auto-promotion, which P1 removed on purpose.

## Test matrix

| Area | File | Tests |
|---|---|---|
| No order paths anywhere | `tests/test_no_order_paths.py` | static scan of src/scripts/mql5/deploy, executor raises, no order-like routes |
| Simulator | `tests/test_sim_engine.py` | spread once, gaps, same-bar ambiguity, limits, timeout, determinism, random-walk null (gross ≈ 0, net < 0) |
| Policy, lifecycle, ledger, release gate | `tests/test_governance.py` | every gate, hard floors, approval rules, legacy never counts, version change voids approval, quarantine, append-only triggers, end-to-end |
| Approvals UI, API, Telegram | `tests/test_governance_ui.py` | reason required, JSON only, QUALIFIED only, exceptions, `/healthz`, verdict follows the gate, `/status` read-only |
| Backups and health | `tests/test_backup.py` | roundtrip, restore refusals, tamper detection, concurrent writer, encryption, retention, health |

Run: `python3 -m pytest -q`.
