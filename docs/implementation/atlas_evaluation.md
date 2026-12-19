# Step 6: is Atlas worth it?

Atlas is measured on cases that **you judged blind**, plus resolved outcomes. Agreement between Kora and Atlas is never
used as a quality signal, and a win or a loss never decides which review was right.

Code: `src/agents/evaluation.py`. Tests: `tests/test_atlas_eval.py`. Page: **Agents → Blind checks**, and
`/agents/judge/<review_id>` for the blind form.

## What happens to each setup

1. **Kora's view first (S6.01).** Her deterministic assessment is written to `agent_assessments` before Atlas is called.
   `agent_reviews.kora_logged_at` is always earlier than `atlas_done_at`.
2. **Who gets reviewed (S6.02).**
   - Every setup that is eligible for your review (p = 1).
   - A **preselected random sample of rejected setups**: watch, blocked and not eligible, at `atlas.reject_sample_rate`
     (default 10%), capped at `atlas.reject_max_day` (default 4) a day.
   - The pick is a keyed hash of the signal id (salt in kv `atlas_sample_salt`). It is made once, before any review, and
     stored in `agent_selection` with its probability. It can't be re-rolled or edited.
   - Closed markets, missing data, expired and invalidated setups are not in the population.
   - A selected case skipped because of the daily cap or an Atlas outage stays on record, so the sample's coverage is
     shown honestly.
   - The old "best A/B plans on your watchlist" sample still runs. It is a hand-picked sample, so it is shown apart and
     never weighted.
3. **Blind check (S6.03).**
   - You see Reviewer A and Reviewer B, shuffled per case, with names, models and give-away wording removed, and no
     outcome.
   - Each finding gets one class: factual error, missing evidence, timing, valid disagreement, unsupported objection.
   - You also tick whether the other reviewer raised it, and whether it was critical. If you already knew the outcome,
     you tick that too.
   - The policy's own labels and reason texts (for example "Watch only", "Not approved for this market") show as
     `[decision]`, because only Kora's write-up contains them.
   - Writing style can still hint at the author. The blinding removes the obvious tells, not every one.
   - The mapping back to Kora and Atlas happens after your verdict is saved. Neither agent may adjudicate.
4. **Cause (S6.09).**
   - When a reviewed setup's forward plan resolves, the daily job records why it turned out as it did. This step is free
     and runs without an Atlas key.
   - Causes are checked in this order: data problem → cost mismatch → your deviation from the plan → changed conditions
     → ordinary variability. If none fits, the cause is **unresolved**, never a guess.
   - **Ordinary variability** needs at least 20 earlier results for that setup, and a losing streak with at least a 5%
     chance at its win rate.

## Metrics (S6.04)

All metrics are per adjudicated case.

**What is counted:**
- **Material errors caught:** Kora's factual, evidence or timing errors that Atlas raised.
- **False objections:** objections the adjudicator found unsupported.
- **Missed critical issues.**
- **Unresolved share.**
- **Net:** catches minus false objections.

**How it is weighted:**
- Each case is weighted by 1 ÷ its chance of being picked, so a reject sampled at 10% stands for ten rejects.
- The 95% ranges come from a **day-clustered bootstrap**: cases on the same day move together.
- The numbers are paired because both reviews are judged on the same case.

**Also shown:** coverage, eligibility changes (veto), median and p90 latency, cost per review and cost per real catch.

Under 20 weighted cases the verdict reads "not enough data". `GET /api/atlas/evaluation?by=setup|code|selection`
gives the JSON.

## Routing (S6.05)

`routing_proposals()` proposes narrowing what goes to Atlas where it adds nothing: at least 10 cases with no real
catches, or a net value at or below zero.
- A person accepts or rejects each proposal with a reason, as a new row in `agent_routing_proposals`.
- Nothing changes routing by itself.
- Agreement never widens routing and never raises a decision, score or confidence (tested).

## Retraining gate (S6.10)

`retrain_gate()` allows a retrain only when all five checks hold:
1. A recurring failure: 5+ cases on 3+ days sharing one cause other than variability or unresolved.
2. A simpler baseline that the candidate beats.
3. A preregistered evaluation plan (Step 4).
4. A 95% lower bound of the benefit after costs above zero.
5. Measurable rollback criteria.

A trigger of "loss" or a single case is refused outright. Every request is kept in `retrain_requests`.

The weekly context-model refit (`refine.retrain`) is a schedule, not a reaction to losses. Its model still turns on only
past its own lift gates.

## Feedback links (S6.06, S6.07)

- **Links:** `fb_items` gains candidate, rule version, decision, incident, reviewer, hypothesis and resolution links,
  alongside the existing experiment link.
  - A note typed while the hub or feed is down is captured unlinked and linked later with `store.link()`.
  - Each link is a revision.
- **Corrections:** the raw note never changes. `store.correct()` adds `note@vN` revisions, and mirrors receive the
  latest correction.
- **Mirrors:** Notion and Sheets rows carry the links.
  - `outbox.restore()` rebuilds a wiped mirror from the local ledger with no duplicates.
  - Reconnects retry with backoff. Upserts are keyed on the capture ID.
  - A mirror edit against an old version is queued as a conflict.
  - Mirror edits can change only triage fields, never a link or a decision.
- **Never mirrored:** API keys and tokens, account, ticket and deal numbers, results from a held-out window, and
  reserved-window ids. These are scrubbed from notes too.
- **S6.08:** connecting your real workspace and sheet is still waiting on your approval.

## What isn't proven

Real numbers need two things: Atlas running with `OPENAI_API_KEY`, and blind checks from you (S6.11). Until then, every
figure on the panel says "not enough data".
