# K00: repository audit (Dec 2026)

**Scope:**

- The branch `claude/nifty-cerf-oqqv2t` at `d804147`.
- The independent audit and master implementation prompt supplied by the user.
- Read-only inspection, plus the full test suite.

**Not included:** runtime numbers from the user's PC (scan p50/p95, DB size, candle coverage, real duplicate counts).
This container has no MT5 and no copy of his databases. `scripts/kora_audit.py` measures them on the PC without
printing secrets or account numbers.

## Baseline

| Item | Value |
|---|---|
| Tests at `d804147` | **134 passed** (the consultant's audit said 112; it was probably counted at an older commit) |
| Dashboard routes | 57 at `d804147` (the audit said 56); 61 after Stage 1 (`/governance`, `/api/governance`, `/api/decisions`, `/healthz`) |
| Python in `src/` + `scripts/` | ~18.3k lines at baseline, ~20.5k after Stage 1 |
| Catalog instruments | 24 (`config/instruments.yaml`) |
| Dependencies | pure Python; no numpy, pandas or scikit-learn |

## Runtime baseline from the user's PC (18 Dec 2026, `scripts/kora_audit.py`)

| Item | Value |
|---|---|
| `trades.db` / `candles.db` | 216 MB / 16 MB; integrity ok |
| Biggest tables | analyses 21,739 rows (30-day retention); paper_trades 1,765; kora_plans 804 |
| Scan time | 6.1 s (only 1 cycle measured after the update) |
| Forward outcomes | 685 legacy, **0 on sim-1.0** (expected: the new record starts now) |
| Duplicate plans | 12 groups: the same idea logged again when the ATR-based key shifted. **Fixed:** a near-identical open or recent plan blocks a repeat. |
| Governance | 7 legacy playbook entries migrated to SHADOW; decisions recorded (NO_SETUP 6, NOT_ELIGIBLE 2, DATA_UNAVAILABLE 1) |
| Candle depth (local store) | XAUUSD/XAGUSD H1 about 2 years; M15 about 10 months; M5 about 3 months. V75 H1/M15/M5 deep. **BOOM1000/CRASH1000 shallow:** H1 about 1 month, M5 about 2–3 weeks; H4/D1 limited for all markets. |
| Backups | The first snapshot verified ok. Unencrypted, because the key in `.env` was invalid; that is now a clear error. Snapshots were uncompressed at the time, about 9 GB at full retention; now compressed. |

The local Boom/Crash M5 store is far shallower than the lab's holdout counts imply, so the lab must fetch extra
history at run time. Whether that history is consistent is a K06 item.

## Findings, by severity

| # | Finding | Where | Severity | Status |
|---|---|---|---|---|
| F1 | **A live order path existed**: `decide_proposal.py --approve --live` called the executor, which used MetaApi / Deriv order calls | `scripts/decide_proposal.py`, `src/strategy/execution.py`, `src/ingest/{metatrader,deriv}.py` | Critical | **Fixed** (ADR-001) |
| F2 | **Automatic promotion to live alerts**: `playbook.proposal()` and autopilot `auto_promote` (default on) | `src/analyst/playbook.py`, `autopilot.py` | Critical | **Fixed** (ADR-002) |
| F3 | **The forward resolver that drove promotion charged no spread, slippage or gap** | `calibration.resolve_plan` | High | **Fixed for new plans** (sim-1.0). Legacy rows are excluded from evidence. |
| F4 | **At least 5 incompatible fill models** (calibration replay, resolve_plan, `rules.simulate`, `smc.simulate`, paper) | several | High | **Partial**: the shared engine exists; repointing is K02 |
| F5 | The engine labelled anything at ≥ 55% confidence "Actionable", regardless of approval or live data | `src/analyst/engine.py`, `service.py` | High | **Fixed**: the verdict now follows the gate decision |
| F6 | The engine evaluates the **forming** bar (`i = n−1`). Strategy signals use the closed bar but stamp `created_at` with the forming bar's open | `engine.analyse_instrument`, `strategy_watch` | Medium | **Fixed (K06-a, Dec 18)**: `ingest/quality.closed_bars` splits off the forming bar; the engine and strategy watch evaluate finished bars only, and the forming bar is used for the live price. |
| F7 | "Full size unlocks at $X" text amounted to deposit advice | `small_account.py`, `briefing.py` | Medium | **Fixed**: now "too big for your cap at a normal stop" |
| F8 | No backups, restore tests or external liveness check | — | Medium | **Fixed** (ADR-005) |
| F9 | Alerts could repeat across restarts; there was no stable signal identity | `service.py` | Medium | **Fixed**: `gov_signals` reuse and the `alerted` flag |
| F10 | Precision (lower-TF) entries were offered with no validation of their own | `small_account.py` | Medium | **Contained**: always WATCH (`VARIANT_UNVALIDATED`) |
| F11 | The risk-step advice in growth mode (+0.25% steps) still exists | `small_account.py` | Low | Open. Suggest-only and never automatic, but policy review is due. |
| F12 | The economic calendar has no "actual" figures | `fundamentals` | Low | Open (roadmap). The gate treats a stale calendar as a blocker for non-synthetics. |
| F13 | Some dashboard APIs accept form posts (`get_json(force=True)`) | `src/dashboard/app.py` | Low | `/api/governance` is JSON-only. The others are unchanged and protected by `DASHBOARD_PASSWORD` plus SameSite=Lax cookies. |

## Source inventory

This inventory is sanitized: it lists names only, with no hosts, tokens or account numbers.

**Market data:**

- **MT5:** quotes, positions, balance and history. Read-only, Windows only, imported lazily.
- **Deriv public WebSocket:** prices and candles only.
- **sim:** sandbox only, and labelled on every screen.
- **MetaApi:** optional legacy, imported lazily.

**Context:**

- ForexFactory calendar: forecast and previous figures only.
- Research universe proxies, such as the USD basket.

**Outputs:**

- Telegram (polling, configured chat only), ntfy, SMTP email and webhooks.
- The optional heartbeat ping (new).

**Storage:**

- `data/trades.db`: kv, plans, analyses, journal, `gov_*`.
- `data/candles.db`.
- `backups/` (new, gitignored).

## Risk register

| Risk | Likelihood | Impact | Mitigation / owner |
|---|---|---|---|
| A long silence with no qualified setups leads the user to switch to unapproved ideas | High | Medium | WATCH ideas stay visible with reasons, and progress (n/30) shows on Approvals. The user decides. |
| Forming-bar evaluation produces signals that vanish when the bar closes (F6) | Medium | Medium | K06. Decisions expire quickly; `known_at` is recorded. |
| Legacy engines (F4) are still shown in Research and the Lab | Medium | Medium | Labelled as legacy and never feed qualification; K02 repoints them |
| The t-interval overstates confidence for clustered signals | Medium | Medium | Noted on every report. Block bootstrap planned (Stage 3). |
| PC asleep or offline means no scans and no alerts | Medium | Medium | Health "down"/"degraded" and the outbound heartbeat. A VPS is optional. |
| Encrypted backup key lost | Low | High | The key prints once (`--new-key`). Keep it in a password manager; without it, encrypted backups can't be restored. |
| Someone with file access edits the SQLite file directly | Low | Medium | Triggers stop app-level edits, and snapshot hashes reveal tampering |
| Policy thresholds are mis-tuned (too strict or too loose) | Medium | Medium | They are in `policy.py`, versioned (`P1-2026.12`), and settings can only tighten them |

## Plan (Stage 1, done in this change)

1. K01: remove execution, add fail-closed decisions, and allow only human approval.
2. K02: add the shared simulator for forward resolution.
3. K03: add the append-only ledger.
4. K04: add backups, restore, health and the heartbeat.
5. Add the Approvals page, decision chips, and read-only Telegram `/status`.

**Next:**

- Finish K02: repoint calibration, `rules`, `smc`, the autopilot and paper to sim-1.0.
- K06: data reliability.
- K05: Notion / Sheets, only after the user approves the accounts and data scope.
