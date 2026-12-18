# Architecture decision records

## ADR-001: Kora has no execution path

**Status:** accepted (Dec 2026).

**Context.** The K00 audit found a live order path:

- `scripts/decide_proposal.py --approve <id> --live` called `src/strategy/execution.py`.
- That called MetaApi `create_market_*_order` and Deriv `buy` contracts.

It contradicted the project's first rule.

**Decision.**

- The order functions in `src/ingest/metatrader.py` and `src/ingest/deriv.py` are removed.
- `execute_proposal` always raises `RuntimeError` with an explanation, and `--approve` exits with code 2.
- `tests/test_no_order_paths.py` scans `src/`, `scripts/`, `mql5/` and `deploy/` for order calls
  (`order_send`, `CTrade`, `create_market_*_order`, Deriv `buy`, `place_trade` and similar). It also checks that no
  dashboard route looks like an order endpoint.

**Consequences.** Legacy proposals can still be listed or rejected. MT5 access stays read-only. Re-adding execution
would fail CI and needs a new ADR.

## ADR-002: Policy P1, fail-closed decisions and human-only approval

**Status:** accepted.

**Context.** The old playbook auto-promoted setups to "live" (30 results at ≥ +0.15R, or a research promotion), and the
autopilot applied that automatically (default on). Its evidence came from a resolver that charged no spread, slippage
or gap. The engine labelled anything at ≥ 55% confidence as "Actionable".

**Decision.**

- A pure `decide()` function returns one status plus all its reasons. The worst status wins and missing inputs fail
  closed (see README).
- Approval is per scope, made by a person in the hub, with a reason. It is bound to the rule version hash and the
  simulator version, and expires after 90 days at most.
- Kora may qualify, quarantine and demote, but never approve.
- `playbook.proposal()` never proposes "live". The autopilot's `auto_promote` defaults to off and skips "to live" moves.
- The engine verdict now says "Setup: … not yet checked", and the gate rewrites it with the decision.
- Telegram `/setups` shows the decision line; `/status` is read-only.

**Consequences.** No live-account alerts until fresh evidence qualifies and the user approves. This is deliberate.
Unapproved ideas appear only as WATCH (demo / paper) with their reasons.

## ADR-003: One shared, cost-aware simulator (`sim-1.0`)

**Status:** accepted; repointing is in progress.

**Context.** At least five fill models existed:

| Model | What it charges |
|---|---|
| Calibration replay | slippage only |
| `calibration.resolve_plan` | no costs |
| `rules.simulate` | costs, slippage, gap and spike |
| `smc.simulate` | costs and slippage |
| `paper` | bid/ask |

Their results weren't comparable.

**Decision.** `src/sim/engine.py` works as follows:

- **Inputs:** bars are mid prices; bid and ask are derived from the spread.
- **Signal timing:** a signal is known only after its bar closes, and fills start on the next bar.
- **Market orders:** fill at the next open. A gap through the stop is measured from the planned entry. An open
  beyond the target counts as unfilled.
- **Limit orders:** fill only when the limit is touched, at the limit price, within `fill_bars`.
- **Stops:** fill at the gap open or the stop level, plus slippage. If stop and target are hit on the same bar, the
  stop is assumed first and the trade is flagged `ambiguous`.
- **Timeouts:** exit at the close.
- **Measurement:** R is measured on the initial planned risk. Gross, net and cost R are recorded once each, plus
  MFE and MAE.
- **Cost scenarios:** observed, conservative (1.5× spread + 0.05 ATR) and severe (3× spread + 0.25 ATR). Only
  conservative is used as the primary result.

Every outcome carries `engine_version`. Evidence only counts outcomes with the current version.

**Consequences.** New forward plans and strategy signals are resolved by the engine. Calibration, `rules`, `smc`,
the autopilot and paper still use their own fills until K02 is finished. Their numbers are labelled legacy and never
feed qualification.

## ADR-004: Append-only decision ledger in SQLite

**Status:** accepted.

**Decision.** Three tables, with SQLite triggers:

- **`gov_lifecycle_events`:** no update and no delete. The actor must be `user` or `kora`, and a reason is required.
- **`gov_signals`:** immutable except `last_seen_at`, and no delete. A signal keeps its id while it is seen again
  within its validity, so a restart can't revive an expired signal as new.
- **`gov_decisions`:** no delete, and immutable except the `alerted` flag. Rows are deduplicated on status plus
  reason codes, with `supersedes_id`.

`kora_plans` gains nullable engine columns. Scan stats keep the last 5,000 cycles.

**Consequences.** History can be audited and can't be quietly rewritten from the app. Someone with file access can
still edit the DB, so backups with checksums (ADR-005) are the second line of defence.

## ADR-005: Local, verified, optionally encrypted backups

**Status:** accepted.

**Decision.**

- **Snapshots:** made with the SQLite online backup API, which stays consistent while Kora writes. `trades.db` is
  backed up hourly and `candles.db` daily, into `backups/`, which is gitignored.
- **Manifest:** records sha256, `integrity_check`, row counts and high-water marks.
- **Daily restore test:** restores into a scratch folder, then checks the hash, the integrity and the
  signal → decision → plan chain.
- **Retention:** 24 hourly, 7 daily, 4 weekly and 6 monthly snapshots.
- **Compression:** gzip before encryption. `trades.db` is mostly JSON (over 200 MB on the user's PC), so 41 kept
  copies would otherwise take about 9 GB. A snapshot is refused if it would leave less than 2 GB free.
- **Encryption:** optional Fernet encryption with `KORA_BACKUP_KEY`. An invalid key stops backups with a clear
  message, and they never fall back to plaintext. The message never contains the key. An offsite copy (`KORA_BACKUP_OFFSITE_DIR`, e.g. a
  OneDrive folder) is made **only when encrypted**.
- **Restore:** only into a new, empty folder, never over live data.
- **Heartbeat:** an optional outbound ping (`KORA_HEARTBEAT_URL`, e.g. a free healthchecks.io check the user creates).
  It sends no data.

**Consequences.** Recovery is tested daily. Nothing leaves the PC unless the user sets an offsite folder and a key.
