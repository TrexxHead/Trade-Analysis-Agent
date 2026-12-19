# Research protection, evaluation and the Incubator (Step 4)

Code: `src/governance/protect.py`, `src/governance/evaluate.py`, `src/governance/incubator.py`.
Tests: `tests/test_research_protect.py`.

## Two identifiers (S4.04)

- **Fingerprint `fp-…`:** what the strategy is.
  - It covers the canonical rules, parameters, features, timing, horizon, instrument scope, risk, execution
    assumptions and code versions.
  - Names, notes, colours and ids are dropped, and unordered rule lists are sorted. Renaming or re-ordering therefore
    keeps the fingerprint.
  - Any edit gives a new fingerprint linked to its parent (`parent_fp`), with its own evidence.
  - Trial counts are taken across the whole lineage, so renaming or re-saving can't reset them.
- **Run ID `run-…`:** the fingerprint plus the dataset manifest, the evaluation window, the environment and the seed.
  New observations add runs to a frozen strategy.

## Preregistration and trials (S4.01–S4.03)

**`register()` refuses to start until all of these are written down:**
- the hypothesis, baseline and economic rationale;
- the family and parent;
- the budget, primary metric and minimum meaningful effect;
- eligible regimes and risk constraints;
- the sample design and stopping rule;
- the review date and failure criteria.

**What enforces it:**
- `access()` to a reserved window requires a preregistration.
- Kora's lab registers its search plan once per plan version, and records every run as a trial.

**Trial history:**
- Every trial is kept: started, completed, failed, abandoned and interrupted, with feature choices and the variant it
  came from.
- `abandoned()` lists tests past their review date with no recorded outcome.

**Reopening a failure:**
- This applies to a failed hypothesis, an identical one, or a near copy (≥ 85% of canonical fields equal, with numbers
  within 10% counting as equal).
- It needs `reopen = {"kind": "new_evidence" | "named_change", "detail": …}`.

## Chronological validation, and when selection stops (S4.05)

| Where | Development | Validation | Final | Purge / gap |
|---|---|---|---|---|
| Lab (`autopilot.search`) | first 50% (after a 210-bar warm-up) | 50–75% | last 25% holdout | the last `max_hold` bars before each boundary are dropped, so no open trade crosses it (`tests/test_research_science.py::test_walk_forward_purge_and_embargo`) |
| Research presets (`research.evaluate`) | first 60% | — | last 40%, touched once | the same purge |
| Forward record (P1 evidence) | — | — | every signal after the version was frozen | none needed: genuinely prospective |
| Reserved final windows | — | — | declared before discovery, evaluator-only | inspected = development history |

**When selection stops:**
- **Lab parameters and the birth threshold:** chosen on discovery and validation only. `BIRTH_CONF` and `MIN_HOLDOUT_N`
  are fixed in code and part of the lab's preregistered search plan. Changing them is a new plan version.
- **Context model:** supervised training uses a 70/30 time split. It is retrained weekly (`refine.retrain`), and that
  is a model refit. Fixed-rule evaluation windows are labelled separately from refits.
- **Calibration:** confidence shrinkage stops at `trained_at`. Results after it are out-of-sample for that calibration.
- **Irregular events (news):** split by calendar time, never by row count.
- **Gaps:** the purge equals the longest holding period (the information horizon of a label).

## Reserved final windows (S4.06, S4.12)

- **Reserving:** `reserve()` is for you or the evaluator only. It can commit the release cohort as a hash.
- **Opening:** only the evaluator identity can open a window. Kora, Atlas, the lab, research, the dashboard, exports,
  chat, Telegram, Sheets and Notion are all refused.
- **Atomic access:** each `access()` is one `BEGIN IMMEDIATE` transaction. With simultaneous workers, exactly one gets the
  fresh look. An attempt that never completed stays in the log as interrupted.
- **Recovery:** `recover()` needs you and a reason. It lets the same job finish once and returns no results.
- **Freshness:** after the first look, the window and every window that overlaps it (same market, any timeframe or
  source) are development history for every strategy. A new fingerprint can't make them fresh, and neither can a window
  reserved after the strategy was frozen.
- **Unknown prior access:** use `prospective_window()`, which only accepts data that doesn't exist yet.
- **Exclusion:** `exclude_reserved()` / `guarded()` remove reserved observations from the lab, the weekly research and
  `scripts/research.py`.
- **Isolation limits (stated, not hidden):**
  - The windows live in the same SQLite file, so protection is enforced in code, not by a separate store.
  - A script that reads candles directly from MT5 or Deriv bypasses the filter.
  - Results computed before a window was reserved can't be un-seen.

## Evaluation (S4.08)

**`metrics()` reports:**
- net expectancy per opportunity (a no-fill counts as 0R) and per filled trade;
- no-fills, kept apart from unresolved or missing outcomes (which are excluded, never zero);
- coverage, fill rate, turnover, win rate, and average win and loss;
- worst trade, 5th percentile and CVaR 5%;
- maximum drawdown;
- the mean excluding the best trade, the best day and the best cluster;
- the severe-cost mean, and splits by direction and regime;
- cash, kept separate from R.

**Controls:**
- `control_compare()` compares against a predeclared simple rule or a matched control.
- `random_entry_control()` uses the shared simulator with the same stop and target geometry.

## Uncertainty (S4.09)

**Blocks:**
- `aligned_blocks()` lays calendar blocks (default 1 week) end to end.
- A block where the rule could have traded but didn't is an active 0.
- A block with missing data is excluded, never counted as zero.

**`block_bootstrap()`:**
- It is a circular block bootstrap of the per-trade mean.
- It reports the seed, block length, distinct blocks and blocks excluded as missing.
- It re-runs with half and double the block length and reports the Monte Carlo error.
- Its assumptions are stated: approximate stationarity, an artificial circular endpoint, and "N resamples are a
  sensitivity exercise, not N new observations".

**When it's marked unreliable:**
- fewer than 12 usable blocks;
- fewer than 6 blocks with trades;
- the result moves by more than 0.10 when the block length is halved or doubled.

## Statistical plan for repeated comparisons and interim looks (S4.10)

- **Within one lab run:** every holdout test in the run counts in the confidence haircut. A holdout seen before counts
  as another trial (K07, `autopilot.judge`). On random-walk data the whole search births nothing
  (`test_null_battery_births_nothing_and_registers_everything`).
- **Related experiments** (a family, its variants and reopened versions):
  - Holm step-down (`holm`) controls the family-wise error when a decision rests on any one of them.
  - Benjamini–Hochberg (`bh`, q = 0.10) is used only to rank exploratory ideas for further testing, never to qualify.
- **Interim looks at a forward record:** the number of looks is declared in the preregistration (`stopping`). Each look
  gets α / planned looks (`interim_alpha`). An unplanned look is refused until the plan is amended, and the amendment is
  a new preregistration.
- **Null data:** the whole lab search runs on random-walk candles in the test suite. A per-search haircut that let noise
  through is caught by the run-wide haircut (`test_noise_that_slipped_a_per_search_haircut_is_caught_run_wide`).

## Claims never promote (S4.11)

`judge_claims()` can flag problems in a results summary, but it never qualifies anything. That holds whether the
summary is yours, Kora's or an outside source's. These fixtures are all refused:
- 20+20 trades;
- 30 outcomes at +0.15R;
- three positive windows;
- 60% positive neighbours;
- a 99.9% resample rate;
- the illustrative TSLA summary: 9 unseen trades, +10.4R, 100% positive resamples and 17% robustness against a 60%
  requirement. It is flagged as both small sample and failed robustness.
- the second TSLA summary: +4.35R, 93% positive resamples, and missing gate details.

No trade history is invented for any fixture. The Playbook no longer suggests Live on a result count. The lab flags a
strategy for your review only when its fresh sim-1.0 record passes every P1 check.

## The Incubator (S4.07, S4.13)

`/playbook?view=incubator` groups every Playbook entry (old identifiers and your Live/Training/Off choices are kept):

| Group | Meaning |
|---|---|
| Frozen observation | Too few independent outcomes, and nothing else failed. Checks that can't run yet are listed as unknown. |
| Blocked: investigation | Quarantined, or a check other than sample size failed. The exact reasons are shown, and waiting alone can't clear it. |
| Waiting for your review | Qualified, waiting for you on Approvals. |
| Approved by you | Approved for this frozen version on this market. Any change needs a fresh review. |
| Archived | Retired. |

**Each row also shows:**
- the first eligible event after the freeze;
- mature outcomes and distinct setups (shadow intents and their paper outcomes are counted once);
- unresolved and no-fill counts;
- regimes seen, the 95% range and the next review.

There is no progress bar, and the "earned live status" wording is gone.
