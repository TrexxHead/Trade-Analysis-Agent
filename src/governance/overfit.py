"""How much of a backtest is luck from trying many ideas? Three honest checks, pure Python.

deflated_sharpe  Bailey & Lopez de Prado (2014). The best of N tried ideas will look good by chance. The deflated
                 Sharpe ratio (DSR) is the probability that a result's true per-trade Sharpe is above what the best
                 of N unskilled ideas would show, allowing for skew and fat tails. 0.95+ is the usual bar.
pbo              Probability of backtest overfitting by combinatorially symmetric cross-validation (Bailey,
                 Borwein, Lopez de Prado, Zhu 2015). Split time into S blocks; for every half/half split pick the
                 best idea on one half and see where it ranks on the other. PBO is how often the in-sample winner
                 lands in the bottom half out of sample. 0.5 means the selection process is no better than a coin.
permutation_importance  How much a model's out-of-sample log-loss worsens when one feature is shuffled. Features
                 that don't matter score about zero; negative means the model does better without it (noise).

All inputs are per-trade R values, so "Sharpe" here is per trade (mean R / sd R), not annualised.
"""
from __future__ import annotations

import math
import random
from itertools import combinations
from statistics import NormalDist

EULER = 0.5772156649015329
_N = NormalDist()


def moments(rs: list[float]) -> dict:
    n = len(rs)
    if n < 2:
        return {"n": n, "mean": rs[0] if rs else None, "sd": None, "skew": 0.0, "kurt": 3.0}
    m = sum(rs) / n
    var = sum((r - m) ** 2 for r in rs) / n
    sd = math.sqrt(var)
    if sd == 0:
        return {"n": n, "mean": m, "sd": 0.0, "skew": 0.0, "kurt": 3.0}
    skew = sum((r - m) ** 3 for r in rs) / n / sd ** 3
    kurt = sum((r - m) ** 4 for r in rs) / n / sd ** 4
    return {"n": n, "mean": m, "sd": sd, "skew": skew, "kurt": kurt}


def sharpe(rs: list[float]) -> float | None:
    mo = moments(rs)
    return None if not mo["sd"] else mo["mean"] / mo["sd"]


def expected_max_sr(n_trials: int, var_sr: float) -> float:
    """Expected best Sharpe among n_trials ideas with no skill whose Sharpe estimates vary with variance var_sr."""
    if n_trials <= 1 or var_sr <= 0:
        return 0.0
    return math.sqrt(var_sr) * ((1 - EULER) * _N.inv_cdf(1 - 1 / n_trials) + EULER * _N.inv_cdf(1 - 1 / (n_trials * math.e)))


def deflated_sharpe(rs: list[float], n_trials: int, var_sr: float | None = None) -> dict:
    """DSR for one result picked from n_trials. var_sr: variance of the Sharpe estimates across the trials; when it
    isn't known, the variance of a Sharpe estimate under no skill, 1/(n-1), is used (the conservative textbook choice
    for trials with similar sample sizes)."""
    mo = moments(rs)
    n = mo["n"]
    if n < 10 or not mo["sd"]:
        return {"dsr": None, "sr": None, "sr0": None, "n": n, "trials": n_trials, "note": "needs 10+ trades with some spread"}
    sr = mo["mean"] / mo["sd"]
    v = var_sr if var_sr and var_sr > 0 else 1.0 / (n - 1)
    sr0 = expected_max_sr(max(1, n_trials), v)
    denom = 1 - mo["skew"] * sr + (mo["kurt"] - 1) / 4 * sr ** 2
    if denom <= 0:
        return {"dsr": None, "sr": sr, "sr0": sr0, "n": n, "trials": n_trials, "note": "moments too extreme to deflate"}
    z = (sr - sr0) * math.sqrt(n - 1) / math.sqrt(denom)
    return {"dsr": _N.cdf(z), "sr": sr, "sr0": sr0, "n": n, "trials": n_trials, "skew": mo["skew"], "kurt": mo["kurt"],
            "var_sr": v}


def block_matrix(series: list[tuple[list[float], list[str]]], t_start: str, t_end: str, blocks: int = 8) -> list[list[float]]:
    """Per-idea R summed by equal time blocks between t_start and t_end (ISO strings). Rows = blocks, columns = ideas.
    An idea with no trade in a block earns 0 there, which is what standing aside earns."""
    from datetime import datetime

    def ts(t):
        return datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    a, b = ts(t_start), ts(t_end)
    width = (b - a) / blocks if b > a else 1.0
    M = [[0.0] * len(series) for _ in range(blocks)]
    for j, (rs, times) in enumerate(series):
        for r, t in zip(rs, times):
            k = int((ts(t) - a) / width)
            if 0 <= k < blocks:
                M[k][j] += r
    return M


def pbo(M: list[list[float]], max_splits: int = 70) -> dict:
    """CSCV on a blocks x ideas matrix. Needs an even number of blocks (>= 4) and 2+ ideas."""
    S, N = len(M), (len(M[0]) if M else 0)
    if S < 4 or S % 2 or N < 2:
        return {"pbo": None, "splits": 0, "ideas": N, "note": "needs an even number of time blocks (4+) and 2+ ideas"}
    splits = list(combinations(range(S), S // 2))[:max_splits]
    logits, degr = [], []
    for ins in splits:
        oos = [k for k in range(S) if k not in ins]
        is_perf = [sum(M[k][j] for k in ins) for j in range(N)]
        oos_perf = [sum(M[k][j] for k in oos) for j in range(N)]
        best = max(range(N), key=lambda j: (is_perf[j], -j))
        # relative rank of the in-sample winner out of sample, in (0, 1); ties share the average rank
        below = sum(1 for j in range(N) if oos_perf[j] < oos_perf[best])
        equal = sum(1 for j in range(N) if oos_perf[j] == oos_perf[best])
        w = (below + (equal + 1) / 2) / (N + 1)
        logits.append(math.log(w / (1 - w)))
        degr.append((is_perf[best] / len(ins), oos_perf[best] / len(oos)))
    p = sum(1 for lam in logits if lam <= 0) / len(logits)
    return {"pbo": p, "splits": len(splits), "ideas": N, "median_logit": sorted(logits)[len(logits) // 2],
            "is_mean_per_block": sum(d[0] for d in degr) / len(degr), "oos_mean_per_block": sum(d[1] for d in degr) / len(degr)}


def logloss(probs: list[float], ys: list[int]) -> float:
    eps = 1e-9
    return -sum(y * math.log(max(eps, p)) + (1 - y) * math.log(max(eps, 1 - p)) for p, y in zip(probs, ys)) / max(1, len(ys))


def permutation_importance(predict, X: list[list[float]], ys: list[int], names: list[str], repeats: int = 5,
                           seed: int = 11) -> list[dict]:
    """predict(x) -> probability. Returns features sorted by the rise in log-loss when each is shuffled."""
    if not X:
        return []
    rnd = random.Random(seed)
    base = logloss([predict(x) for x in X], ys)
    out = []
    for j, name in enumerate(names):
        rises = []
        for _ in range(repeats):
            col = [x[j] for x in X]
            rnd.shuffle(col)
            Xp = [x[:j] + [v] + x[j + 1:] for x, v in zip(X, col)]
            rises.append(logloss([predict(x) for x in Xp], ys) - base)
        out.append({"feature": name, "importance": sum(rises) / repeats})
    out.sort(key=lambda r: -r["importance"])
    return out
