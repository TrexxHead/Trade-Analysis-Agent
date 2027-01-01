# Execution: simulator, fills and what your broker actually gave you (Step 3)

## S3.01: every fill model in the code, and what it is used for

| Consumer | Fill model | Used as evidence? |
|---|---|---|
| `src/governance/forward.py` (Kora's forward plans, strategy signals) | sim-1.0 (`engine.scenarios`) | **Yes.** This is the P1 evidence basis (conservative scenario). |
| `src/analyst/calibration.py` `simulate` | sim-1.0 | Calibration and research only |
| `src/analyst/rules.py` `simulate` / `simulate_outcome` (builder, lab, research presets) | sim-1.0 | Research only; the lab's holdout gates births |
| `src/analyst/smc.py` `simulate_outcome` (entry models A–D) | sim-1.0 | Research only |
| `src/analyst/paper.py` `manage_rules` (rule paper trades) | sim-1.0 via `rules.simulate` | Practice |
| `src/analyst/paper.py` `process` (tp1 / tp2_be / quick1r paper account) | **Quote-sampled**: the latest quote each cycle; stops fill exactly; touches between cycles are missed | **No.** Labelled "practice, not evidence" on the Lab page and in auto-tune notes. Auto-tune may still switch a setup **off** from it (a protective demotion only). |
| `calibration.simulate_legacy`, `rules.simulate_legacy`, `smc.simulate_legacy` (`engine="legacy"`) | The old models | No. Kept only for before/after comparison; results show "Legacy result". |
| `src/backtest/engine.py` (scripts `run_backtest.py`, `tune_strategy.py`, `backtest_live.py`) | The original scripts-only backtester | No. Every report it writes carries `"engine": "legacy engine (not sim-1.0; not P1 evidence)"`. |

`tests/test_sim_consumers.py` checks that the sim-1.0 consumers give the identical fill, exit and net R on a fixed input,
including the forward resolver (S3.11).

## S3.02: the intrabar order can't be known

A bar that touched both the stop and the target is resolved **stop first** (the conservative result, the evidence
basis) and flagged `ambiguous`. `engine.bounds()` also runs the **target first** alternative. The forward resolver
stores it as `net_r_alt`. The evidence report shows `ambiguous_n` and the mean under the alternative bound beside the
conservative mean. The alternative is never used to qualify.

## S3.03: what the simulator models and what it doesn't

| Item | sim-1.0 | Test |
|---|---|---|
| Executable bid/ask from the mid plus spread | Modelled | `test_sim_engine` |
| Delayed availability (known only after the signal bar closes; first fill on the next bar) | Modelled | `test_sim_consumers::test_market_intent_identical_in_every_consumer` |
| Unfilled limits (touch within N bars or "unfilled", never a win or loss) | Modelled | `test_sim_engine` |
| Gaps through the stop (filled at the open) | Modelled | `test_execution::test_gap_through_stop_is_measured_not_assumed` |
| Stop slippage | Assumed, by scenario: 0 / 0.05 / 0.25 ATR | `test_sim_engine` |
| Spread | Observed at signal × 1.0 / 1.5 / 3.0 by scenario | `test_sim_engine` |
| Partial exits (scale-out) | Modelled (`scale_frac`) | `test_sim_engine` |
| Overshoot past the stop | Optional (`overshoot_frac`) | `test_sim_engine` |
| Commission | Modelled if passed (`Costs.commission`) | `test_sim_consumers::test_commission_is_charged_in_r` |
| Same-bar stop and target | Stop first, flagged, with the alternative bound | `test_execution::test_ambiguous_bar_reports_both_bounds` |
| Swaps / financing | **Not modelled** (0). Measured from your deals in the execution ledger (`swap`). | — |
| Contract specs / tick value / currency conversion | Not in the simulator (it works in R). Used by the execution ledger from the broker's own spec. | `test_execution` |
| Queue position for limits, real slippage distribution | **Not modelled.** Measured against your real deals (S3.06–S3.08). | — |
| Historical spreads where none were archived | **Unknown.** The result is flagged `cost_known = False` and excluded from evidence. | `test_governance` |

## S3.04–S3.10: the per-leg execution ledger (`src/governance/execution.py`)

- **Source:** your read-only MT5 deal history only. The service builds legs after it links your trades to Kora's
  signals. No fill is ever invented.
- **One row per deal** (entry, partial exit, exit, close-by, reversal) in the append-only `exec_legs` table.
  - Each row keeps the intent and parent IDs, the side, the policy and engine versions, and the benchmark quote at the
    decision.
  - It keeps the expected, paper and actual prices, fees, swap, currency and tick value, and the planned price and
    cash risk.
  - It records how the deal was matched and how confident the match is.
- **Identifiers:** ticket, order and position numbers are never stored. A keyed hash (HMAC-SHA256, salt in this PC's
  database) de-duplicates them, so the same deal recorded twice stays one leg.
- **Matching:**
  1. A link you confirmed by hand is used first (`exact`).
  2. Otherwise Kora uses a heuristic: same market and side, within 12 h, price within 0.6 of the stop distance. It's
     accepted only if exactly one idea (parent) fits.
  3. Two ideas that both fit go to `review`.
  4. A setup for the other account (demo vs live) is an `account mismatch`, and the leg stays `unmatched`.
  5. A reversal deal is always `review`, because its volume can't be split reliably.
- **Signed adverse error** = side × (actual − expected).
  - **Expected:**
    - limit entry: the limit price;
    - market entry: the quote at the decision;
    - stop exit (broker reason SL): the planned stop;
    - target exit (reason TP): the planned target;
    - manual close: none, so the error is unknown, not zero.
  - **Money** = price error / tick size × tick value × volume. If the deal's currency differs from the account's and
    there is no conversion rate, the money value is unknown.
  - **R** = money / the intent's planned cash risk, or unknown if the planned risk is missing.
  - **Per-unit R** = price error / planned risk distance. This is what is compared with the simulator's allowance.
- **No double counting:** per intent, each leg's money error is added once. Entries and exits are averaged at their
  own VWAP.
- **Delay (S3.07):** if the decision time, delivery time and quote at delivery are all known, the cost of waiting
  (delay) is separated from the broker's fill (execution). Otherwise the report shows one **combined implementation
  shortfall**, labelled as combined.
- **Report (S3.08, Data health page):**
  - Segments are market × entry/exit × account × session.
  - Each segment shows legs, matched share, review/unmatched counts, missing expected prices, missing planned risk,
    and the median adverse error.
  - p90 is shown only with ≥ 20 measured legs, and p95 with ≥ 50. Below that the value is marked low support.
  - Each segment also shows the simulator's allowance and any recalibration beside it.
- **Investigations and recalibration (S3.09):**
  - A segment is investigated (append-only `exec_investigations`, one per segment and calibration version) when all of
    these hold:
    - at least 20 measured legs;
    - p90 beats the allowance by at least 0.05R;
    - p90 is at least 25% above the allowance.
  - A recalibration is a new version in `exec_calibrations`. The original stays beside it.
  - Kora may only make an assumption more conservative. Lowering one needs you.
- **S3.12, real coverage:** AWAITING EVIDENCE. It needs your PC's MT5 deal history. Fixtures never count as real coverage
  (`report()["fixture"]` is False only for real deals, and the fixtures live in tests).
