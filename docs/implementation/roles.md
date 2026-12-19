# Roles: who owns what (brief Step 1)

The fourteen research functions map onto modules that already exist, so no new services or AI subscriptions are
needed. A function that was missing is now a focused module, named in the right-hand column.

| # | Function | Owner (module) | Notes |
|---|---|---|---|
| 1 | Data ingestion | `src/ingest/` (`deriv.py`, `metatrader.py`, `mt5_local.py`), `src/live/sources.py` | MT5 read-only; Deriv fallback; sim only when labelled |
| 2 | Provenance (event time, first available, revision, quality) | `src/store/candles.py`, `src/ingest/quality.py`, `src/ingest/asof.py` (S2) | as-of loader and revision log |
| 3 | Mathematics and statistics | `src/governance/robust.py`, `src/governance/evidence.py`, `src/governance/uncertainty.py` (S4) | pure Python |
| 4 | Feature engineering | `src/analyst/indicators.py`, `ta.py`, `structure.py`, `smc.py`, `context_model.FEATURES` | causal only |
| 5 | Machine learning | `src/analyst/context_model.py` | logistic meta-label, shadow until it shows lift |
| 6 | Experiment design | `src/governance/experiments.py`, `src/governance/research_protect.py` (S4) | pre-registration, budgets, holdouts |
| 7 | Strategy definitions | `src/analyst/setups.py`, `rules.py` (DSL), `strategies.py`, `library.py` | each version fingerprinted |
| 8 | Market intelligence (time-valid context) | `src/analyst/fundamentals.py`, `src/ingest/sessions.py`, `src/agents/context.py` | packets are timestamped |
| 9 | Simulation (paper fills, microstructure) | `src/sim/engine.py` (sim-1.0) | the only fill model that counts as evidence |
| 10 | Risk and portfolio exposure | `src/governance/decision.py` (exposure, correlation, limits), `policy.CORRELATED` | deterministic gates |
| 11 | Capital feasibility | `src/analyst/sizing.py`, `small_account.py`, decision `account` dimension | display only; never sizes to fit |
| 12 | Validation (isolated evaluator) | `src/governance/research_protect.py` evaluator identity + reserved windows (S4) | the only code that may read reserved windows |
| 13 | Performance attribution | `src/governance/execution.py` (S3), `registry.plan_vs_actual`, `coach.separate` | decision vs process vs outcome |
| 14 | Version registry and governance | `src/governance/lifecycle.py`, `registry.py`, `ledger.py`, `authorship.py` | approvals are human-only |

## Agents

- **Kora** leads interpretation and research. Her side of every review comes from her deterministic engine, so it's free
  and reproducible. Her chat and narratives (Claude) explain the decisions but can never change one.
- **Atlas** challenges evidence and execution assumptions. He first reads the snapshot blind, then reviews Kora's plan.
  In shadow mode nothing changes. In veto mode he can only downgrade a decision. With "require an independent review"
  switched on, a missing, failed, timed-out or expired review makes a setup watch-only. It never counts as agreement.
- **The evaluator** is plain code with no opinions. It alone may open reserved final windows, and every access is logged.
- **You** approve, pause, resume and decide. No agent, scheduled job, external note or mirror can place, modify or cancel
  an order, activate a strategy, raise capital or change risk limits.

## Authorship and who challenges whom (`src/governance/authorship.py`)

| Author / contributors | Challenger | Atlas's review counts as independent? | Separate human review |
|---|---|---|---|
| Kora (or her lab), research presets | Atlas | yes | no |
| You (`my:` strategies) | Atlas (and Kora's engine) | yes | no |
| Atlas originated or tuned it | Kora's deterministic review + you | **no** | no |
| Kora and Atlas both | you | **no** | **yes** |

When you require reviews, a review that isn't independent makes the setup `REVIEW_NOT_INDEPENDENT` (watch only)
until you look at it yourself.

## How a review is reconciled (`src/agents/review.classify`)

The pass runs once, with no loops. Each disagreement gets a label:

- **Factual** (costs, hours, size, entry distance): checked against Kora's own live data straight away. If the data
  settles it, the disagreement is marked resolved.
- **Methodological** (evidence, overall verdict): routed to research as a question for an experiment. It never changes a decision.
- **Critical** (a blind read in the opposite direction, or "infeasible" execution that the data doesn't refute, on an
  eligible setup): a blocked review. It becomes `REVIEW_CONFLICT` (watch only) only if you require reviews or switched
  veto mode on. In shadow mode it's recorded and nothing changes.

Only labels and the agents' short stated points are stored, never private reasoning.
