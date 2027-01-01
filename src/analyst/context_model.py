"""Context filter ("meta-labelling") for Kora's setups.

A setup's rules say *where* a trade is; this model asks whether the
*conditions* around it - trend agreement, volatility, how stretched price is,
the session, the RR on offer - are the kind in which that setup has tended to
work. It is a small L2-regularised logistic regression written in plain
Python (no numpy), trained on every historical setup Kora replays plus every
live plan she has forward-tested.

It only switches itself on when it earns it: trained on the first 70% of the
samples in time order, it must lift the average R of the trades it would have
kept on the last 30% (n >= MIN_KEPT) by at least MIN_LIFT. Otherwise it stays
in shadow mode - it still scores setups for the record, but changes nothing.

Every feature is causal: computed from bars up to and including the signal bar.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from src.analyst.technical import trend_score

KEY = "context_model"
FEATURES = [
    "trend_agree", "htf_agree", "adx", "volatility", "squeeze", "stretch", "rsi_side",
    "rr1", "stop_atr", "rule_score", "limit_entry", "asia", "london", "new_york",
]
LABELS = {
    "trend_agree": "trend on the entry timeframe agrees", "htf_agree": "higher timeframe agrees",
    "adx": "trend strength (ADX)", "volatility": "volatility is high", "squeeze": "Bollinger width is wide",
    "stretch": "price is stretched from the 50 EMA", "rsi_side": "RSI already leans the trade's way",
    "rr1": "RR to TP1", "stop_atr": "stop is wide in ATRs", "rule_score": "the setup's own rule score",
    "limit_entry": "limit entry", "asia": "Asian session", "london": "London session", "new_york": "New York session",
}
TRAIN_FRAC = 0.70
MIN_KEPT = 30
MIN_LIFT = 0.05
MIN_SAMPLES = 150
MIN_T = 1.5          # kept-vs-dropped difference must be this many standard errors - one model per instrument means many tries
L2 = 0.05
MAX_SAMPLES = 8000   # most recent; keeps the weekly fit to well under a minute in pure Python


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def features(f, i: int, htf: dict, cand: dict) -> list[float]:
    """Feature vector for a candidate detected at bar i of Features `f`."""
    s = 1 if cand["direction"] == "long" else -1
    a = f.atr[i] or 0.0
    ts = trend_score(f, i) or 0.0
    e50, rsi = f.ema50[i], f.rsi[i]
    try:
        hour = datetime.fromisoformat(str(f.c[i]["time"]).replace("Z", "+00:00")).astimezone(timezone.utc).hour
    except ValueError:
        hour = -1
    return [
        round(s * ts, 4),
        round(s * float(htf.get("trend_score") or 0.0), 4),
        round((f.adx[i] or 20.0) / 50.0, 4),
        round((f.atr_pct[i] if f.atr_pct[i] is not None else 50.0) / 100.0, 4),
        round((f.bbw_pct[i] if f.bbw_pct[i] is not None else 50.0) / 100.0, 4),
        round(_clip(s * (f.close[i] - e50) / a, -5, 5) / 5.0, 4) if (e50 is not None and a) else 0.0,
        round(s * ((rsi if rsi is not None else 50.0) - 50.0) / 50.0, 4),
        round(_clip(float(cand.get("rr1") or 0.0), 0, 5) / 5.0, 4),
        round(_clip(float(cand.get("risk_atr") or 1.0), 0, 5) / 5.0, 4),
        round(float(cand.get("score") or 50) / 100.0, 4),
        1.0 if cand.get("entry_type") == "limit" else 0.0,
        1.0 if 0 <= hour < 7 else 0.0,
        1.0 if 7 <= hour < 12 else 0.0,
        1.0 if 12 <= hour < 17 else 0.0,
    ]


# --- the model -------------------------------------------------------------
def _sig(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-_clip(z, -30, 30)))


def _scaler(X):
    k = len(X[0])
    mu = [sum(x[j] for x in X) / len(X) for j in range(k)]
    sd = [math.sqrt(sum((x[j] - mu[j]) ** 2 for x in X) / len(X)) or 1.0 for j in range(k)]
    return mu, sd


def _fit(X, y, l2=L2, iters=250, lr=0.5):
    """Batch gradient descent on standardised features. Returns (w, b, mu, sd)."""
    mu, sd = _scaler(X)
    Z = [[(x[j] - mu[j]) / sd[j] for j in range(len(x))] for x in X]
    k, n = len(Z[0]), len(Z)
    w, b = [0.0] * k, math.log((sum(y) + 1) / (n - sum(y) + 1))
    for _ in range(iters):
        gw, gb = [0.0] * k, 0.0
        for z, t in zip(Z, y):
            e = _sig(b + sum(wj * zj for wj, zj in zip(w, z))) - t
            gb += e
            for j in range(k):
                gw[j] += e * z[j]
        b -= lr * gb / n
        w = [wj - lr * (gj / n + l2 * wj) for wj, gj in zip(w, gw)]
    return w, b, mu, sd


def _p(m: dict, x: list[float]) -> float:
    return _sig(m["b"] + sum(w * (v - mu) / sd for w, v, mu, sd in zip(m["w"], x, m["mu"], m["sd"])))


def expected_r(p: float, rr1: float) -> float:
    return p * rr1 - (1 - p)


def fit_one(samples: list[dict]) -> dict:
    """samples: [{time, x, r, rr1}] (replayed + forward-tested). Returns one model dict."""
    rows = sorted((s for s in samples if s.get("x") and len(s["x"]) == len(FEATURES) and s.get("r") is not None),
                  key=lambda s: str(s["time"]))[-MAX_SAMPLES:]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if len(rows) < MIN_SAMPLES:
        return {"enabled": False, "trained_at": now, "n": len(rows), "features": FEATURES,
                "note": f"Only {len(rows)} samples - needs {MIN_SAMPLES} before the context filter can be tested."}
    cut = int(len(rows) * TRAIN_FRAC)
    tr, te = rows[:cut], rows[cut:]
    w, b, mu, sd = _fit([s["x"] for s in tr], [1 if s["r"] > 0 else 0 for s in tr])
    probe = {"w": w, "b": b, "mu": mu, "sd": sd}
    probs_te = [_p(probe, s["x"]) for s in te]
    from src.analyst.context_reports import calibration_report
    calib = calibration_report(probs_te, [1 if s["r"] > 0 else 0 for s in te],
                               base_rate=sum(1 for s in tr if s["r"] > 0) / len(tr))      # K10-c, out of sample
    try:                                  # which features carry the out-of-sample fit? (shuffle one at a time)
        from src.governance.overfit import permutation_importance
        imp = [{"feature": r["feature"], "importance": round(r["importance"], 4)} for r in
               permutation_importance(lambda x: _p(probe, x), [s["x"] for s in te], [1 if s["r"] > 0 else 0 for s in te], FEATURES)]
    except Exception:
        imp = []
    keep = [expected_r(p, float(s.get("rr1") or 1)) > 0 for p, s in zip(probs_te, te)]
    kept = [s for s, k in zip(te, keep) if k]
    dropped = [s for s, k in zip(te, keep) if not k]
    base = sum(s["r"] for s in te) / len(te)
    kept_avg = sum(s["r"] for s in kept) / len(kept) if kept else None
    drop_avg = sum(s["r"] for s in dropped) / len(dropped) if dropped else None
    lift = (kept_avg - base) if kept_avg is not None else None
    t = _welch_t([s["r"] for s in kept], [s["r"] for s in dropped])
    enabled = len(kept) >= MIN_KEPT and lift is not None and lift >= MIN_LIFT and t >= MIN_T
    # refit on everything for live use (the test above is what decides whether it is trusted)
    w, b, mu, sd = _fit([s["x"] for s in rows], [1 if s["r"] > 0 else 0 for s in rows])
    base_p = sum(1 for s in rows if s["r"] > 0) / len(rows)
    test = {"n": len(te), "base_avg": round(base, 3), "kept_n": len(kept),
            "kept_avg": None if kept_avg is None else round(kept_avg, 3),
            "dropped_n": len(dropped), "dropped_avg": None if drop_avg is None else round(drop_avg, 3),
            "lift": None if lift is None else round(lift, 3), "t": round(t, 2)}
    if enabled:
        note = (f"Context filter ON: on the most recent {len(te)} setups it would have kept {len(kept)} "
                f"averaging {kept_avg:+.2f}R vs {base:+.2f}R for all of them ({lift:+.2f}R lift).")
    else:
        note = (f"Context filter in shadow mode: on the latest {len(te)} setups the trades it would keep averaged "
                + (f"{kept_avg:+.2f}R vs {base:+.2f}R" if kept_avg is not None else "nothing")
                + f" - not a reliable enough lift (needs +{MIN_LIFT:.2f}R on {MIN_KEPT}+ trades, clearly better than"
                " the ones it would skip) to change your setups yet.")
    return {"enabled": enabled, "trained_at": now, "n": len(rows), "features": FEATURES, "w": [round(v, 5) for v in w],
            "b": round(b, 5), "mu": [round(v, 6) for v in mu], "sd": [round(v, 6) for v in sd],
            "base_p": round(base_p, 4), "test": test, "note": note, "calibration": calib, "importance": imp}


def _welch_t(a: list[float], b: list[float]) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((v - ma) ** 2 for v in a) / (len(a) - 1)
    vb = sum((v - mb) ** 2 for v in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return (ma - mb) / se if se else 0.0


def train(samples: list[dict]) -> dict:
    """One pooled model plus one per instrument (markets differ: a Crash index and EURUSD do not
    reward the same conditions). Each switches itself on only if it passes its own test."""
    store = {"global": fit_one(samples), "by_code": {},
             "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": len(samples)}
    for code in sorted({s.get("code") for s in samples if s.get("code")}):
        store["by_code"][code] = fit_one([s for s in samples if s.get("code") == code])
    on = [c for c, m in store["by_code"].items() if m.get("enabled")]
    g = store["global"]
    store["note"] = (("Context filter ON for " + ", ".join(on) + ". " if on else "")
                     + ("Pooled model ON. " if g.get("enabled") else "")
                     + (g["note"] if not on and not g.get("enabled") else
                        f"Trained on {len(samples)} historical + forward-tested setups."))
    return store


def model_for(store: dict | None, code: str | None) -> dict | None:
    """The instrument's own model if it earned its place, else the pooled one (possibly shadow)."""
    if not store:
        return None
    if "global" not in store:      # a single model dict
        return store
    own = (store.get("by_code") or {}).get(code or "")
    if own and own.get("enabled"):
        return own
    return store.get("global")


def judge(model: dict | None, x: list[float] | None, rr1: float, code: str | None = None) -> dict | None:
    """Verdict on one candidate: win odds, expected R, the conditions helping and hurting it,
    and the confidence adjustment to apply (0 unless the model has earned it)."""
    model = model_for(model, code)
    if not model or not model.get("w") or not x or len(x) != len(model["w"]):
        return None
    p = _p(model, x)
    base = model.get("base_p") or 0.5
    contrib = sorted(((w * (v - mu) / sd, name) for w, v, mu, sd, name
                      in zip(model["w"], x, model["mu"], model["sd"], FEATURES)), reverse=True)
    helps = [LABELS[nm] for c, nm in contrib if c > 0.08][:2]
    hurts = [LABELS[nm] for c, nm in reversed(contrib) if c < -0.08][:2]
    er = expected_r(p, rr1)
    verdict = "favourable" if p >= base + 0.05 else "unfavourable" if p <= base - 0.05 else "typical"
    adj = round(_clip((p - base) * 60, -12, 12)) if model.get("enabled") else 0
    return {"p": round(p, 3), "base_p": base, "exp_r": round(er, 2), "verdict": verdict, "helps": helps,
            "hurts": hurts, "adj": adj, "live": bool(model.get("enabled"))}


def describe(j: dict | None) -> str | None:
    if not j:
        return None
    s = (f"Context {j['verdict']}: {j['p']:.0%} win odds in conditions like these "
         f"(typical {j['base_p']:.0%}), ≈{j['exp_r']:+.2f}R")
    if j["helps"]:
        s += " · helped by " + ", ".join(j["helps"])
    if j["hurts"]:
        s += " · held back by " + ", ".join(j["hurts"])
    return s + ("" if j["live"] else " (shadow mode - not changing confidence)")


def load(conn) -> dict | None:
    from src.store.db import kv_get
    return kv_get(conn, KEY)


def forward_samples(conn) -> list[dict]:
    """Resolved live plans that carry a stored feature vector."""
    import json
    try:
        rows = conn.execute("SELECT created_at, context, result_r, rr1 FROM kora_plans "
                            "WHERE status IN ('won','lost','expired') AND context IS NOT NULL").fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            x = json.loads(r[1])
        except (TypeError, ValueError):
            continue
        out.append({"time": r[0], "x": x, "r": r[2], "rr1": r[3]})
    return out
