"""When do setups work? Regime and calibration reports for the context model (K10-b, K10-c). Pure Python.

Regime report: every replayed / forward setup is bucketed by trend agreement, volatility and session. Each cell's
average R is shrunk toward that setup's pooled average (a cell with few trades says little on its own), and cells
under MIN_SUPPORT trades are shown as "not enough". Nothing here changes a decision.

Calibration report: does the context model's win probability mean what it says? On the held-out (most recent) 30%,
compare its Brier score with simply predicting the base win rate, and list predicted vs observed win rates per bin.
The model stays in shadow unless it beats the base rate - and even then a probability is only a label, never a gate.
"""
from __future__ import annotations

from collections import defaultdict

MIN_SUPPORT = 20
SHRINK_K = 20          # prior strength in trades: a 20-trade cell is pulled halfway to the pooled average
BINS = [(0.0, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 1.01)]


def buckets(x: list[float]) -> dict:
    """Readable regime of one feature vector (see context_model.FEATURES for the order)."""
    trend = "with the trend" if x[0] > 0.15 else ("against the trend" if x[0] < -0.15 else "no clear trend")
    vol = "high volatility" if x[3] >= 0.7 else ("low volatility" if x[3] <= 0.3 else "normal volatility")
    sess = "Asia" if x[11] else "London" if x[12] else "New York" if x[13] else "off-hours"
    return {"trend": trend, "volatility": vol, "session": sess}


def regime_report(samples: list[dict], min_support: int = MIN_SUPPORT, k: float = SHRINK_K) -> dict:
    """samples: [{x, r, code, setup}] -> {pooled: {(code, setup): ...}, cells: [...]} one row per cell per dimension."""
    pooled: dict = defaultdict(list)
    cells: dict = defaultdict(list)
    for s in samples:
        x, r = s.get("x"), s.get("r")
        if not x or r is None or len(x) < 14:
            continue
        key = (s.get("code") or "?", s.get("setup") or "?")
        pooled[key].append(r)
        for dim, val in buckets(x).items():
            cells[(key, dim, val)].append(r)
    pool = {key: {"n": len(rs), "mean": sum(rs) / len(rs)} for key, rs in pooled.items()}
    rows = []
    for (key, dim, val), rs in cells.items():
        n, m = len(rs), sum(rs) / len(rs)
        p = pool[key]["mean"]
        shrunk = (n * m + k * p) / (n + k)
        rows.append({"code": key[0], "setup": key[1], "dimension": dim, "value": val, "n": n, "raw_mean": round(m, 3),
                     "shrunk_mean": round(shrunk, 3), "pooled_mean": round(p, 3), "enough": n >= min_support,
                     "edge_vs_pooled": round(shrunk - p, 3)})
    rows.sort(key=lambda r: (r["code"], r["setup"], r["dimension"], -r["n"]))
    return {"min_support": min_support, "shrink_k": k, "n": sum(v["n"] for v in pool.values()),
            "pooled": [{"code": c, "setup": s, "n": v["n"], "mean": round(v["mean"], 3)} for (c, s), v in sorted(pool.items())],
            "cells": rows}


def calibration_report(probs: list[float], wins: list[int], base_rate: float | None = None) -> dict:
    """Brier score of the model vs the base rate, and a reliability table with counts."""
    n = len(probs)
    if n == 0:
        return {"n": 0, "calibrated": False, "note": "No held-out samples yet."}
    base = base_rate if base_rate is not None else sum(wins) / n
    brier = sum((p - w) ** 2 for p, w in zip(probs, wins)) / n
    brier_base = sum((base - w) ** 2 for w in wins) / n
    skill = 1 - brier / brier_base if brier_base > 0 else 0.0
    table = []
    for lo, hi in BINS:
        idx = [i for i, p in enumerate(probs) if lo <= p < hi]
        if idx:
            table.append({"bin": f"{lo:.0%}-{min(hi, 1):.0%}", "n": len(idx), "predicted": round(sum(probs[i] for i in idx) / len(idx), 3),
                          "observed": round(sum(wins[i] for i in idx) / len(idx), 3)})
    calibrated = n >= 150 and skill > 0.01
    note = (f"On {n} held-out setups the model's Brier score is {brier:.4f} vs {brier_base:.4f} for just predicting the "
            f"base win rate ({base:.0%}): skill {skill:+.1%}. "
            + ("It beats the base rate, but stays in shadow: its probability is shown as a label, never used to decide."
               if calibrated else "It does not reliably beat the base rate, so no probability is shown anywhere."))
    return {"n": n, "brier": round(brier, 5), "brier_base": round(brier_base, 5), "skill": round(skill, 4),
            "base_rate": round(base, 4), "table": table, "calibrated": calibrated, "note": note}
