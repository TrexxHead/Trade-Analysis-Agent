# XAUUSD multi-timeframe study (Step 5): research only

**Bottom line:**
- The 4H/1H trend + 15m pullback family **loses money** on a year of XAUUSD data after conservative costs.
- None of the eleven preregistered components survives correction for testing eleven things.
- Nothing here changes any live setting, and no variant is promoted.
- Model D, your 5 AM range, is also slightly negative on this data.

Code: `src/analyst/mtf_study.py`. Runner: `scripts/xau_mtf_study.py`. Raw numbers: `docs/research/xau_mtf_study.json`.
Tests: `tests/test_mtf_study.py`.

## 1. What was frozen first (S5.01)

| Comparator | Status |
|---|---|
| Kora's built-in `trend_pullback` | It runs on H1 with D1/H4 context and is frozen by its module hash. It is not a 4H/1H/15m rule. |
| Model D `xau_daily_5am` (5 AM New York 4H range, 15m retest) | Unchanged. Run on the same 15m data as a separately versioned comparator. |
| **Gap** | There is no single coded "4H → 1H → 15m" trend rule today. The 15m step exists only in your manual reading and in `ltf.py`'s precision entries, so the study **defines** the family (B0) rather than reproducing an existing one. |

## 2. The family and its definitions (S5.02, S5.03)

**Trend (closed bars only):**
- Long when, on both 4H and 1H, EMA20 is above EMA50 and EMA20 is rising over 3 bars. Short mirrors it.
- Neutral when the EMA20 slope is under 0.02 ATR a bar, or there's no clear ordering.
- Conflicting when 4H and 1H disagree.
- ADX(14) on 1H is a strength label (≥ 25 counts as strong), never a direction.
- Mean reversion is a separate study and isn't mixed in.

**15m entry:**
- **Retracement:** a bar within 0.25 ATR of EMA20, after being ≥ 0.5 ATR beyond it in the trend direction in the last
  8 bars.
- **Trigger:** within 8 bars, a close back beyond EMA20 that also breaks the previous bar's extreme.
- **Invalidation:** a close through EMA50.
- **State lost:** the 4H/1H trend stops agreeing.
- **Late:** a trigger more than 0.6 ATR beyond EMA20 isn't taken.
- **B0 trade:** market at the next 15m open on sim-1.0. Stop at the 10-bar extreme with a 0.1 ATR buffer, target 2R,
  32-bar limit. Conservative costs: 1.5 × the 0.35 spread, plus 0.05 ATR stop slippage.

**Features**, each tested alone against B0:
- RSI(14) at the touch.
- A **range-activity proxy** (true range / ATR at the trigger). It is labelled as a proxy, not volume.

**VWAP is disabled.** The Deriv feed has no comparable volume, and a proxy wouldn't be standard VWAP.

## 3. Data

| | |
|---|---|
| Source | Deriv public feed, `frxXAUUSD` |
| Range | 19 Dec 2025 – 18 Dec 2026: 4H 1,538 bars, 1H 5,789, 15m 23,150; 5m 25,295 (only 11 Aug – 18 Dec 2026) |
| Prior access | **Unknown.** Kora's earlier research has seen this market's history, so these results are development evidence only. A real test needs a prospective window (data that doesn't exist yet). |

## 4. Results (run 19 Dec 2026)

**Parents:** 852. Of these, 378 were invalidated, 271 late, 30 lost their state and 28 expired, so **145 triggered**.

| B0 baseline | Value |
|---|---|
| Net R per trade | **−0.173R** (145 trades, win rate 32%) |
| Under severe costs | −0.289R |
| First half / second half | −0.236R / −0.110R |
| Without its best day | −0.203R |
| Worst trade / max drawdown | −2.72R / 37.7R |
| Long / short | 59 at −0.309R / 86 at −0.079R |
| ADX strong / weak | 90 at −0.179R / 55 at −0.162R |

**Components**, each paired with B0 on the same opportunities. A filtered-out opportunity counts as 0R. The range is
day-clustered. Holm correction is across the 11 comparisons (the planned budget was 12).

| Component | n | Mean difference vs B0 | 95% range | p (better) | Survives Holm? |
|---|---|---|---|---|---|
| ADX ≥ 25 filter | 145 | +0.061R | −0.072 to +0.195 | 0.182 | no |
| RSI at the touch | 145 | +0.153R | −0.057 to +0.362 | 0.076 | no |
| Range-activity proxy | 145 | +0.206R | +0.039 to +0.373 | 0.012 | no |
| 5m confirmation (paired) | 51 | −0.059R | −0.315 to +0.197 | 0.691 | no |
| ATR stop, 2R | 145 | −0.002R | −0.130 to +0.127 | 0.511 | no |
| Hybrid stop, 2R | 145 | −0.050R | −0.123 to +0.023 | 0.919 | no |
| Structural stop, 1.5R | 145 | −0.001R | −0.102 to +0.100 | 0.549 | no |
| Structural stop, 3R | 145 | +0.027R | −0.098 to +0.153 | 0.333 | no |
| Time exit at 16 bars | 145 | +0.106R | +0.009 to +0.202 | 0.017 | no |
| 50% partial at 1R, then breakeven | 145 | +0.073R | −0.059 to +0.205 | 0.136 | no |
| Chandelier trail, 2 ATR | 145 | +0.248R | +0.062 to +0.433 | 0.005 | no (needed ≤ 0.0045) |

**5m confirmation detail:**
- 51 parents had 5m data. 42 filled and 9 didn't (6 avoided losses, 3 missed winners). 94 parents had no 5m data
  (they fall before August).
- Mean latency was 11 minutes, and cost changed by −0.009R.
- MFE fell by 0.27R and MAE rose by 0.06R: the confirmation entered later and gave up the move.

**Partials:** at a 0.01-lot position (your current size), a 50% partial is **impossible**. It needs at least 0.02 lots.

**Model D** (unchanged): **69 trades at −0.054R** on sim-1.0 over the same 15m data. The earlier +0.11R figure came from
a different period and the old fill model.

## 5. What this means

- B0 is not an edge. It loses in both halves of the year and under severe costs, and its median trade is a loss.
- The best-looking pieces are exits that cut losers early: the trail (+0.25R) and the 16-bar time exit (+0.11R). They
  are the right kind of idea for your stated weakness (staying in too long). But neither survives the correction, and
  even B0 plus the trail would be only about +0.07R a trade, before any proof.
- The activity proxy and RSI filters improve things only by skipping trades. On this sample that is not
  distinguishable from luck.
- 5m confirmation does not help on the four months it can be tested: it trades later and gives up more of the move.
- Shorts lost less than longs. Gold went from 4,318 up to 5,595, then fell to 3,655, ending about 15% lower. So the
  short side mostly reflects the second half's decline, not a stable property of the rule.

## 6. Next, if you want to continue (all research only)

1. **Combinations:** test "B0 + chandelier trail + 16-bar time exit" as one preregistered combination. Only components
   tested alone come first, and that has now been done.
2. **Prospective window:** reserve one (`protect.prospective_window`) so the next 3 months of gold give a genuinely
   unseen test.
3. **Deeper 5m data:** Kora's store grows every day it runs, and `scripts/backfill_history.py` fills what Deriv still
   has. Re-run the 5m comparison when there are 6+ months.

## 7. Other markets (S5.08, S5.09)

- **XAGUSD with gold:** `linked_exposure()` sums same-direction risk across gold, silver and platinum for portfolio
  stress (policy `CORRELATED`).
- **Boom, Crash and V75** are studied separately:
  - Jump-driven rules are compared with `synthetic_controls()`, which uses matched drift-direction and
    holding-period random entries.
  - Spike countdowns and institutional narratives are refused (`check_synthetic_features`).
- **No automatic new universes:** crypto exchanges, equities and corporate signals are not adopted. `admit_venue()`
  never admits on its own. It lists the missing contract, fee and feed evidence, and the decision stays yours.
