"""Statistics that don't pretend trades are independent (K07-c, K07-d). Pure Python.

Trades from the same day (or the same move) share news, volatility and often the same swing, so treating them as
independent overstates the evidence. These helpers cluster by day:

* cluster_stats    - mean with a cluster-robust (CR0) standard error, its 95% interval and the effective sample size
* block_bootstrap_p - one-sided P(mean <= 0) resampling whole days instead of single trades
* walk_forward      - train/test splits with a purge (drop training trades whose life reaches the test window) and
                      an embargo (skip bars right after a test window before training resumes)
"""
from __future__ import annotations

import math
import random


def _t975(df: int) -> float:
    table = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18, 15: 2.13,
             20: 2.09, 25: 2.06, 30: 2.04, 40: 2.02, 60: 2.00, 120: 1.98}
    if df <= 0:
        return float("inf")
    for k in sorted(table):
        if df <= k:
            return table[k]
    return 1.96


def day_key(t) -> str:
    return str(t or "")[:10]


def clusters(rs: list[float], keys: list) -> dict:
    out: dict = {}
    for r, k in zip(rs, keys):
        out.setdefault(day_key(k), []).append(r)
    return out


def cluster_stats(rs: list[float], keys: list) -> dict:
    """Mean, cluster-robust SE (by day), 95% interval with clusters-1 degrees of freedom, and effective n."""
    n = len(rs)
    if n < 2:
        return {"n": n, "clusters": len(set(map(day_key, keys))), "mean": rs[0] if rs else None, "se": None, "lo": None,
                "hi": None, "n_eff": float(n)}
    mean = sum(rs) / n
    cl = clusters(rs, keys)
    g = len(cl)
    sd2 = sum((x - mean) ** 2 for x in rs) / (n - 1)
    if g < 2:
        return {"n": n, "clusters": g, "mean": mean, "se": None, "lo": None, "hi": None, "n_eff": 1.0}
    meat = sum(sum(x - mean for x in v) ** 2 for v in cl.values())
    se = math.sqrt(meat * g / (g - 1)) / n          # small-sample factor g/(g-1)
    t = _t975(g - 1)
    n_eff = (sd2 / se ** 2) if se > 0 else float(n)
    return {"n": n, "clusters": g, "mean": mean, "se": se, "lo": mean - t * se, "hi": mean + t * se,
            "n_eff": round(max(1.0, min(float(n), n_eff)), 1)}


def block_bootstrap_p(rs: list[float], keys: list, n: int = 2000, seed: int = 7) -> float:
    """P(mean <= 0), resampling whole days with replacement."""
    blocks = list(clusters(rs, keys).values())
    if len(rs) < 2 or len(blocks) < 2:
        return 1.0
    rnd = random.Random(seed)
    m = len(blocks)
    bad = 0
    for _ in range(n):
        s = c = 0
        for _ in range(m):
            b = blocks[rnd.randrange(m)]
            s += sum(b)
            c += len(b)
        if s <= 0:
            bad += 1
    return (bad + 1) / (n + 1)


def walk_forward(n: int, folds: int, start: int = 0, purge: int = 0, embargo: int = 0, min_train: int = 0) -> list[dict]:
    """Anchored walk-forward over bar indexes [start, n). Each fold tests one slice; training uses every earlier bar
    except the last `purge` bars before the test (their trades would still be open inside it) and the `embargo` bars
    right after any earlier test slice. Returns [{train: [(a, b), ...], test: (a, b)}]."""
    span = n - start
    if folds < 1 or span <= 0:
        return []
    size = span // (folds + 1)
    out = []
    for f in range(1, folds + 1):
        t0 = start + size * f
        t1 = n if f == folds else t0 + size
        segs, a = [], start
        for g in range(1, f):                       # earlier test slices are training now, minus the embargo after each
            g0 = start + size * g
            g1 = g0 + size
            segs.append((a, g1))
            a = g1 + embargo
        segs.append((a, t0 - purge))
        segs = [(x, min(y, t0 - purge)) for x, y in segs]      # the slice right before this test is purged too
        segs = [(x, y) for x, y in segs if y > x]
        merged = []
        for x, y in segs:
            if merged and x <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], y))
            else:
                merged.append((x, y))
        if sum(y - x for x, y in merged) >= min_train:
            out.append({"train": merged, "test": (t0, t1)})
    return out


def purged_cut(cut: int, purge: int) -> int:
    """End of the in-sample window when the test starts at `cut`: trades opened in the last `purge` bars would still
    be running inside the test window, so they're left out."""
    return max(0, cut - max(0, purge))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the regularized incomplete beta (Numerical Recipes, Lentz's method)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > tiny else tiny)
        c = 1 + aa / c if abs(1 + aa / c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > tiny else tiny)
        c = 1 + aa / c if abs(1 + aa / c) > tiny else tiny
        de = d * c
        h *= de
        if abs(de - 1) < 1e-12:
            break
    return h


def _ibeta(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


def t_sf(t: float, df: float) -> float:
    """P(T > t) for Student's t with df degrees of freedom."""
    if df <= 0:
        return 1.0
    p_two = _ibeta(df / 2, 0.5, df / (df + t * t))
    return p_two / 2 if t > 0 else 1 - p_two / 2


def cluster_t_p(rs: list[float], keys: list) -> float:
    """One-sided P(mean <= 0) from the day-clustered t statistic with (days - 1) degrees of freedom."""
    cs = cluster_stats(rs, keys)
    if not cs.get("se") or cs["clusters"] < 2:
        return 1.0
    return t_sf(cs["mean"] / cs["se"], cs["clusters"] - 1)


def conservative_p(rs: list[float], keys: list) -> float:
    """The larger of the day-block bootstrap p and the clustered t-test p. The bootstrap alone is too optimistic on
    small samples (it has no fat t tails); the t-test alone assumes near-normal outcomes. Use the worse of the two."""
    return max(block_bootstrap_p(rs, keys), cluster_t_p(rs, keys))
