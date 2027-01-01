# Kora's agent council: Kora and Atlas

Kora now has two agents with different jobs:

| | Kora | Atlas |
|---|---|---|
| Runs on | Her own engine (pure Python), plus Claude for chat | The OpenAI API (default `gpt-6-luna`, the cheapest current model) |
| Job | Market surveillance, setups, plans, briefs, coaching | Independent review, research critique, risk challenge |
| Cost per setup | Nothing: her view comes straight from the engine and the policy decision | About $0.001 for a two-pass review |
| Can trade? | No | No |
| Can approve or loosen anything? | No | No |

You keep the final say. Neither agent can place, change or close a trade, approve a strategy, or turn a gate off.

## How a review works

1. Kora's scan finds a setup and the policy decides its status (Eligible, Watch, Wait, Not eligible...).
2. **Kora's view** is built from her engine with no model call: direction, entry readiness, evidence and execution,
   from her plan, the decision's reasons and the forward record.
3. **Atlas's blind read:** Atlas gets the facts (finished candles on H4/H1/M15, raw indicator values, spread,
   trading hours, news), but **not** Kora's direction, setup, score or reasons. It says which direction the facts favour
   and whether there's a clean entry.
4. **Atlas's review:** Atlas now sees Kora's plan, the policy decision, the forward evidence and its own first read.
   It assesses her plan and says what, if anything, it changed its mind about.
5. The two views are compared field by field and stored, append-only, before the outcome is known.

Every answer is a fixed label (bullish / bearish, ready / incomplete / late / invalid, sufficient / limited /
insufficient, feasible / questionable / infeasible, support / caution / oppose). Atlas may not invent probabilities;
any that slip into its text are removed.

## Which setups Atlas reviews

- Every setup that is **eligible for your review** (live account).
- Plus up to **6 a day** of the best A/B plans on your watchlist, even though they aren't eligible. Nothing is
  approved yet, so without these Atlas would never build a record. Kora logs those plans and resolves them on real
  candles, which is what the scorecard needs.
- Never: markets that are closed, data that's unavailable, expired or invalidated setups.
- One review per setup, ever.

## Scheduled work

| Job | When | What |
|---|---|---|
| Daily review | 21:30 your time | Today's decisions, blocks, plans, outcomes and incidents (computed in Python). Atlas interprets them and proposes at most 2 experiments. |
| Weekly council | Saturday 19:30, before the weekly recap | The week's results by market and setup, lifecycle changes, your process summary (counts only), and Atlas's own scorecard. Its headline, findings, one concern and one question go into the Saturday recap. |
| Research critique | When the lab births a strategy, or on demand | A sceptical look at the evidence: multiple testing, sample size, holdout reuse, costs, regime. |

Each proposed experiment has an **Open experiment** button that puts it in the experiment registry (Research page).
Opening one never changes a strategy.

## Shadow and veto

- **Shadow (default).** Atlas's reviews are recorded and scored and change nothing. They appear on the Agents page only.
- **Veto (your switch, with a reason).** When Atlas opposes a setup that's eligible for your live account, it's shown as
  **Watch only** with Atlas's reason (`AGENT_OBJECTION`), recorded as a superseding decision. Atlas can never upgrade
  anything. If Atlas can't run (no key, over the cap, OpenAI down), Kora's decision stands, labelled "Atlas didn't
  review this one". Today's cards show the second opinion in veto mode.

Switch to veto only once **Does Atlas help?** on the Agents page shows enough resolved reviews (20, with 8 that Atlas
opposed) and that the setups it opposed did worse than the rest. Two AIs agreeing is not evidence; resolved outcomes are.

## Cost control ("as free as possible")

- All scanning, indicators, statistics and Kora's side of every review are deterministic Python: free.
- Atlas uses the cheapest current model by default. At $0.10 per million input tokens and $0.50 per million output
  tokens, a two-pass setup review costs about $0.001 and a daily review about $0.001.
- Every call is estimated before it's made and refused if it could pass your **daily cap ($0.10)** or **monthly cap
  ($1.00)**. Both are on the Agents page. Actual cost is logged from OpenAI's own token counts.
- After a key, credit or model error Atlas pauses for 6 hours instead of retrying every scan.
- OpenAI API usage is billed separately from ChatGPT Plus. OpenAI's pricing page lists no free tier.

## What Atlas sees and never sees

Sent: prices and candles, raw indicator values, spread, trading hours, high-impact news times, Kora's plan and
reasons, the policy decision, forward-evidence statistics, risk as a percentage, and your journal process **counts**
for the weekly council.

Never sent: your account number, server, balance or equity in money, position values, journal notes, names, emails or
keys. A test (`tests/test_agents.py`) checks that an account number, server name and balance stored in Kora's database
don't appear in anything sent to Atlas. Requests are sent with `store: false`.

## Setup on your PC

1. Put your key in `.env` (never in chat): `OPENAI_API_KEY=...`
2. Optional: choose a model with `KORA_ATLAS_MODEL=` (it must be one your key can use).
3. Restart Kora, then run `py -3.13 scripts/doctor.py`. Section 4 makes one tiny test call.
4. The Agents page shows Atlas's status, spend and every review.

## Code

`src/agents/`: `providers.py` (OpenAI Responses API over the standard library; a fake for tests), `budget.py`,
`ledger.py` (append-only tables `agent_runs`, `agent_assessments`, `agent_reviews`, `agent_notes`), `schema.py`,
`context.py`, `atlas.py`, `review.py`, `orchestrator.py`, `scorecard.py`. Tests: `tests/test_agents.py`. No test
reaches the network.
