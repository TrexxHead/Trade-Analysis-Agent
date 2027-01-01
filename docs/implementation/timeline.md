# What did Kora know, and when? (Step 2)

This page sets the time rules every module follows. The tests are in `tests/test_timeline.py`.

## Time conventions (S2.07)

| Thing | Convention |
|---|---|
| Storage | Always UTC, ISO 8601 with offset (`2026-12-16T10:35:00+00:00`). |
| Candle `time` | The bar's **open** time in UTC. A bar is finished at `time + timeframe`. A D1 bar opens at 00:00 UTC. |
| New York | `zoneinfo("America/New_York")` (Windows needs the `tzdata` package). It is used for the gold 05:00 4H zone, the NY opening box, the 17:00 cut-off and the forex day. US daylight saving starts on the 2nd Sunday of March and ends on the 1st Sunday of November. In 2026 that is 8 March 07:00 UTC and 1 November 06:00 UTC. |
| Jamaica | A fixed UTC-5 with no daylight saving. It equals New York in winter and is one hour behind New York in summer. Screens show Jamaica time to the user. Rules that are defined in New York time stay in New York time. |
| Briefs and quiet hours | Local times in the user's settings (Jamaica). |
| Weekend / closures | Learned per market from its own H1 candles (`src/ingest/sessions.py`), never assumed. |

## The as-of rules (S2.01–S2.06)

1. **A bar is used only after it finishes.** `quality.closed_bars(bars, tf, now)` removes **every** bar not finished at
   `now`, including future bars handed to it in a replay. Before Step 2 it only removed the last bar. The bar that is
   forming at `now` is returned separately. It is never treated as a finished value.
2. **Multi-timeframe views use each timeframe's own last finished bar.** At 10:35 UTC the last finished bars are M5
   10:25–10:30, M15 10:15–10:30, H1 09:00–10:00, H4 04:00–08:00 and D1 the previous day. `asof.mtf(...)` builds that view.
   `asof.provisional(...)` exposes the forming bar under a different name (`H1_forming`) so it can't be mistaken for a
   finished bar.
3. **Changing the future changes nothing.** Analysis and decisions computed at 10:35 are byte-identical when every
   later quote is rewritten (tested).
4. **Provenance.** Each stored candle records when it was first stored (`ingested_at`) and when it was first seen
   finished (`available_at`). A finished bar the provider later changes keeps the change in `candle_revisions` and
   increments `revision`. A forming bar updating in place is not a revision.
5. **Replay with what was known.** `candles.load_as_of(src, code, tf, t)` returns only bars that were available by
   `t`, with any later revisions undone. It labels the result: `reconstructed` and `excluded_late` count, and
   `revisions_undone`. Older rows without `available_at` use a stated assumption (`assume_delay_s` after close), and the
   result says so.
6. **Backfill is labelled.** History fetched after the fact gets `available_at` = the time it was fetched. So a replay
   before that time does not see it unless the caller asks for the stated assumption.
7. **Providers are never mixed.** Each provider (`src` = `mt5`, `deriv`, `sim`) has its own rows. The as-of loader reads
   one provider.
8. **Swings are causal.** A swing high/low exists only once its confirming bars have closed.

## Parents and outcomes (S2.08–S2.10)

- **Parent IDs.** A new signal that re-finds a recent idea gets that idea's `parent_id`. To count as the same idea it
  needs the same setup and market, the same side, a stop within 0.5 ATR, and the earlier signal seen within 6 hours.
  The evidence report counts `n_parents`. Qualification uses `min(n, n_parents)`, so one move re-detected on M5, M15 and
  H1 counts once.
- **Outcome vocabulary** (`src/governance/outcomes.py`). Every record has exactly one label:

  | Label | Meaning |
  |---|---|
  | trigger | Setup seen, not eligible |
  | eligible | Eligible for review |
  | no_fill | Limit never filled |
  | cancelled | Cancelled before a fill |
  | expired_unfilled | Validity ran out with no fill |
  | open | Filled and still running |
  | resolved | Hit the stop, the target or the time limit |
  | ambiguous | Resolved, but the stop and target were in the same bar (taken stop-first) |
  | censored | The candles stopped before the trade finished |

  Only resolved and ambiguous outcomes with a known cost are evidence.
- **Rejected candidates are kept.** Every candidate gets a signal row and a decision row with its reason codes, whether
  or not it was eligible. Nothing is filtered out before it is recorded.
