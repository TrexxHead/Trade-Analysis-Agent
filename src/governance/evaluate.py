"""S4.08–S4.11: how a strategy is evaluated, how uncertain that is, and why a summary can never promote anything.

Metrics (`metrics`):
* Net expectancy per OPPORTUNITY (no-fills count as 0R, a real outcome of the rule) and per FILLED trade.
* No-fills are kept apart from missing or unresolved outcomes, which are never counted as zero.
* Also: coverage, turnover, win and loss sizes, the downside tail (worst, 5th percentile, CVaR 5%), drawdown, and
  concentration (the mean with the best trade, the best day and the best cluster removed).
* Cost stress, and splits by direction, regime and time window, all in R against the same initial planned risk.
* Money (cash flow) is reported separately from R (return on risk).

Uncertainty (`aligned_blocks`, `block_bootstrap`):
* Trades are summed into calendar blocks (default 1 week) laid end to end from the first to the last eligible period.
* A block where the market was open but the rule took no trade is a genuine 0. A block with missing data (feed down,
  market closed all block) is EXCLUDED, never zero.
* The circular block bootstrap resamples blocks. Its report states the seed, the block length, the number of distinct
  blocks, a re-run with half and double the block length, and the Monte Carlo error.
* Sparse or dependent data is marked unreliable. Resamples are a sensitivity exercise, not new observations.

Multiple comparisons (`holm`, `bh`, `interim_alpha`): there is one documented plan (docs/implementation/research_protection.md).

Claims (`judge_claims`): a summary of someone's results (trade counts, a resample rate, neighbour or window
percentages) never qualifies anything on its own. Qualification needs the fresh sim-1.0 forward record to pass the
P1 evidence gate, and then your approval.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

MIN_BLOCKS, MIN_ACTIVE_BLOCKS = 12, 6       # fewer than this: inference is marked unreliable
SMALL_SAMPLE = 30                            # independent observations below which any estimate is "small sample"


def _t(x):
    d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _pct(xs, f):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * f
    lo, hi = int(k), min(len(xs) - 1, int(k) + 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


# ------------------------------------------------------------------ metrics (S4.08)
def metrics(records: list[dict], days: float | None = None) -> dict:
    """records: one per OPPORTUNITY. Each: {t, status: filled|no_fill|unresolved|missing, r (net R if filled),
    r_severe, cash, direction, regime, day, cluster}."""
    filled = [x for x in records if x.get("status") == "filled" and x.get("r") is not None]
    nofill = [x for x in records if x.get("status") == "no_fill"]
    unknown = [x for x in records if x.get("status") in ("unresolved", "missing") or
               (x.get("status") == "filled" and x.get("r") is None)]
    rs = [x["r"] for x in filled]
    opp = [x["r"] for x in filled] + [0.0] * len(nofill)        # a no-fill is the rule's real outcome: 0R
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r < 0]
    cum = peak = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    tail5 = sorted(rs)[:max(1, len(rs) // 20)] if rs else []

    def without(key):
        if not filled:
            return None
        by: dict = {}
        for x in filled:
            by.setdefault(x.get(key) or x.get("t"), []).append(x["r"])
        best = max(by, key=lambda k: sum(by[k]))
        rest = [r for k, v in by.items() if k != best for r in v]
        return _mean(rest)

    def split(key):
        out: dict = {}
        for x in filled:
            out.setdefault(x.get(key) or "unknown", []).append(x["r"])
        return {k: {"n": len(v), "mean_r": _mean(v)} for k, v in sorted(out.items())}

    sev = [x["r_severe"] for x in filled if x.get("r_severe") is not None]
    cash = [x["cash"] for x in filled if x.get("cash") is not None]
    return {
        "opportunities": len(records), "filled": len(filled), "no_fill": len(nofill), "unresolved_or_missing": len(unknown),
        "expectancy_per_opportunity": _mean(opp), "expectancy_per_fill": _mean(rs),
        "coverage": (len(filled) + len(nofill)) / len(records) if records else None,
        "fill_rate": len(filled) / (len(filled) + len(nofill)) if (filled or nofill) else None,
        "turnover_per_day": (len(filled) / days) if days else None,
        "win_rate": len(wins) / len(rs) if rs else None, "avg_win_r": _mean(wins), "avg_loss_r": _mean(losses),
        "worst_r": min(rs) if rs else None, "p5_r": _pct(rs, 0.05), "cvar5_r": _mean(tail5),
        "max_drawdown_r": round(dd, 4),
        "mean_ex_best_trade": _mean(sorted(rs)[:-1]) if len(rs) > 1 else None,
        "mean_ex_best_day": without("day"), "mean_ex_best_cluster": without("cluster"),
        "severe_cost_mean_r": _mean(sev),
        "by_direction": split("direction"), "by_regime": split("regime"),
        "cash_total": sum(cash) if cash else None,             # money, kept apart from R
        "small_sample": len(rs) < SMALL_SAMPLE,
    }


def control_compare(strategy_rs: list[float], control_rs: list[float]) -> dict:
    """Against a predeclared simple rule or a matched random / no-filter control on the same opportunities."""
    a, b = _mean(strategy_rs), _mean(control_rs)
    return {"strategy_mean": a, "control_mean": b, "difference": (a - b) if a is not None and b is not None else None,
            "n_strategy": len(strategy_rs), "n_control": len(control_rs)}


def random_entry_control(bars: list[dict], n: int, risk_atr: float, rr: float, seed: int, spread: float = 0.0) -> list[float]:
    """Matched random-entry control on the shared simulator: same geometry (stop in ATR, target in R), random bars."""
    from src.analyst import rules as R
    from src.sim import engine as E
    rnd = random.Random(seed)
    ctx = R.Ctx(bars)
    out = []
    for _ in range(n * 3):
        if len(out) >= n:
            break
        i = rnd.randrange(30, max(31, len(bars) - 60))
        a = ctx.atr[i]
        if not a:
            continue
        sign = rnd.choice((1, -1))
        e = bars[i]["close"]
        it = E.Intent("long" if sign > 0 else "short", "market", e, e - sign * risk_atr * a, e + sign * rr * risk_atr * a,
                      bars[i]["time"])
        o = E.simulate(bars, it, E.Costs(spread=spread, slip=0.05 * a))
        if o.final and o.net_r is not None:
            out.append(o.net_r)
    return out


# ------------------------------------------------------------------ uncertainty (S4.09)
def aligned_blocks(trades: list[dict], start, end, block_days: int = 7, missing: list | None = None) -> list[dict]:
    """Calendar blocks from start to end. Each: {start, n, sum_r, status: active|inactive|missing}.
    `missing` = [(from, to), ...] periods with no usable data: blocks fully inside one are excluded, never zero."""
    s, e = _t(start), _t(end)
    gaps = [(_t(a), _t(b)) for a, b in (missing or [])]
    out, cur = [], s
    while cur < e:
        nxt = min(e, cur + timedelta(days=block_days))
        inside = [t for t in trades if cur <= _t(t["t"]) < nxt]
        miss = any(a <= cur and nxt <= b for a, b in gaps)
        st = "missing" if miss and not inside else ("active" if inside else "inactive")
        out.append({"start": cur.isoformat(), "n": len(inside), "sum_r": sum(t["r"] for t in inside), "status": st})
        cur = nxt
    return out


def _cbb(blocks: list[dict], L: int, B: int, seed: int) -> list[float]:
    """Circular block bootstrap of the per-trade mean (sum R / trades), drawing runs of L consecutive blocks
    (wrapping round the end) until the resample is as long as the original. Resamples with no trades are dropped."""
    rnd = random.Random(seed)
    k, means = len(blocks), []
    for _ in range(B):
        sr = n = 0.0
        picked = 0
        while picked < k:
            j = rnd.randrange(k)
            for q in range(L):
                if picked >= k:
                    break
                b = blocks[(j + q) % k]
                sr += b["sum_r"]
                n += b["n"]
                picked += 1
        if n:
            means.append(sr / n)
    return means


def block_bootstrap(blocks: list[dict], block_len: int = 2, resamples: int = 2000, seed: int = 11) -> dict:
    """Circular block bootstrap with its documentation attached."""
    use = [b for b in blocks if b["status"] != "missing"]
    active = sum(1 for b in use if b["n"])
    notes = []
    if len(use) < MIN_BLOCKS:
        notes.append(f"only {len(use)} usable blocks (need {MIN_BLOCKS})")
    if active < MIN_ACTIVE_BLOCKS:
        notes.append(f"only {active} blocks with trades (need {MIN_ACTIVE_BLOCKS})")
    if not use or not active:
        return {"unreliable": True, "notes": notes or ["no data"], "p_mean_le_0": None}

    def run(L):
        ms = _cbb(use, max(1, L), resamples, seed)
        if not ms:
            return None
        p = sum(1 for m in ms if m <= 0) / len(ms)
        return {"block_len": L, "p_mean_le_0": p, "lo95": _pct(ms, 0.025), "hi95": _pct(ms, 0.975),
                "mc_error": math.sqrt(max(p * (1 - p), 1e-12) / len(ms))}

    base, short, long_ = run(block_len), run(max(1, block_len // 2)), run(block_len * 2)
    ps = [x["p_mean_le_0"] for x in (base, short, long_) if x]
    if ps and max(ps) - min(ps) > 0.10:
        notes.append("result moves by more than 0.10 when the block length is halved or doubled")
    return {
        **(base or {}), "seed": seed, "resamples": resamples, "distinct_blocks": len(use), "active_blocks": active,
        "excluded_missing_blocks": len(blocks) - len(use),
        "sensitivity": {"half": short, "double": long_},
        "assumptions": ["approximate stationarity of block sums over the period",
                        "circular wrap joins the last block to the first (an artificial endpoint)",
                        f"{resamples} resamples are a sensitivity exercise, not {resamples} new observations"],
        "unreliable": bool(notes), "notes": notes,
    }


# ------------------------------------------------------------------ multiple comparisons and interim looks (S4.10)
def holm(pvals: list[float], alpha: float = 0.05) -> list[bool]:
    """Holm step-down: family-wise error control for a related set of tests."""
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    m, rej = len(pvals), [False] * len(pvals)
    for rank, i in enumerate(order):
        if pvals[i] <= alpha / (m - rank):
            rej[i] = True
        else:
            break
    return rej


def bh(pvals: list[float], q: float = 0.10) -> list[bool]:
    """Benjamini-Hochberg: false discovery rate control for exploratory searches."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    kmax = 0
    for rank, i in enumerate(order, 1):
        if pvals[i] <= q * rank / m:
            kmax = rank
    rej = [False] * m
    for rank, i in enumerate(order, 1):
        if rank <= kmax:
            rej[i] = True
    return rej


def interim_alpha(look: int, planned_looks: int, alpha: float = 0.05) -> float:
    """Alpha available at each planned interim look (Bonferroni split: simple and conservative). An unplanned look is
    refused: add it to the plan first."""
    if not 1 <= look <= planned_looks:
        raise ValueError("look outside the documented plan")
    return alpha / planned_looks


# ------------------------------------------------------------------ claims never promote (S4.11)
def judge_claims(summary: dict) -> dict:
    """Judge a results SUMMARY (yours, Kora's or an outside source's). It can flag problems; it can never qualify.
    Known keys: unseen_n / n, mean_r / total_r, positive_resample_pct, robustness_pct, robustness_required_pct,
    positive_windows, windows, neighbour_pct, in_sample_n, out_sample_n, gates (dict of gate -> passed)."""
    reasons, flags = [], {"small_sample": False, "failed_robustness": False, "missing_gates": False,
                          "summary_only": True}
    n = summary.get("unseen_n", summary.get("n"))
    if summary.get("in_sample_n") is not None or summary.get("out_sample_n") is not None:
        n = summary.get("out_sample_n") or 0
    if n is None or n < SMALL_SAMPLE:
        flags["small_sample"] = True
        reasons.append(f"small sample: {n if n is not None else 'unknown'} unseen outcomes (need at least {SMALL_SAMPLE} "
                       "independent ones before any review)")
    rob, req = summary.get("robustness_pct"), summary.get("robustness_required_pct")
    if rob is not None and req is not None and rob < req:
        flags["failed_robustness"] = True
        reasons.append(f"failed robustness: {rob:g}% of nearby settings held up against the required {req:g}%")
    gates = summary.get("gates")
    if not gates or any(v is None for v in gates.values()):
        flags["missing_gates"] = True
        reasons.append("gate details missing: interval, cost stress, drawdown and tail checks can't be verified")
    elif not all(gates.values()):
        reasons.append("failed gates: " + ", ".join(k for k, v in gates.items() if not v))
    if summary.get("positive_resample_pct") is not None:
        reasons.append(f"{summary['positive_resample_pct']:g}% positive resamples is a sensitivity number, not evidence: "
                       "resamples are not new observations")
    if summary.get("positive_windows") is not None:
        reasons.append(f"{summary['positive_windows']} positive windows is not a qualification gate")
    if summary.get("neighbour_pct") is not None:
        reasons.append(f"{summary['neighbour_pct']:g}% positive neighbours is a robustness check, not a qualification")
    reasons.append("a summary has no trade-level record on the current simulator: only a fresh sim-1.0 forward record "
                   "that passes the P1 gate, plus your approval, can qualify a setup")
    return {"qualified": False, "flags": flags, "reasons": reasons, "invented_trades": 0}
