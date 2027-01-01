"""Forward evidence for one scope, from engine-compatible outcomes only (K01/K02).

Only outcomes resolved by the current simulator version (kora_plans.engine_version) with a known
spread count. Legacy rows (no engine_version) are reported separately as INCOMPATIBLE and are never
used to qualify anything.

The interval is a plain t-interval on per-trade net R. It assumes independent trades, which overlapping
or clustered signals violate - so it is a floor on the uncertainty, not the whole of it. Block bootstrap
and effective-n are backlog K07.
"""
from __future__ import annotations

import json
import math

from src.governance import policy as P
from src.sim.engine import ENGINE_VERSION

RESOLVED = ("won", "lost", "expired")      # legacy column vocabulary; 'expired' = engine timeout

T975 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18, 15: 2.13,
        20: 2.09, 25: 2.06, 30: 2.04, 40: 2.02, 60: 2.00, 120: 1.98}


def t975(df: int) -> float:
    if df <= 0:
        return float("inf")
    keys = sorted(T975)
    for k in keys:
        if df <= k:
            return T975[k]
    return 1.96


def stats(rs: list[float]) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0, "mean": None, "sd": None, "lo": None, "hi": None}
    m = sum(rs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in rs) / (n - 1)) if n > 1 else None
    half = t975(n - 1) * sd / math.sqrt(n) if sd is not None else None
    return {"n": n, "mean": m, "sd": sd, "lo": None if half is None else m - half, "hi": None if half is None else m + half}


def _rows(conn, setup: str, code: str) -> tuple[list[dict], int]:
    from src.governance import ledger as L
    L.ensure(conn)
    q = ("SELECT * FROM kora_plans WHERE code = ? AND (setup = ? OR setup LIKE ?) ORDER BY COALESCE(exit_time, resolved_at, created_at)")
    rows = [dict(r) for r in conn.execute(q, (code, setup, setup + ":%" if setup.startswith("my:") else setup))]
    legacy = sum(1 for r in rows if not r.get("engine_version") and r["status"] in ("won", "lost", "expired"))
    return [r for r in rows if r.get("engine_version") == ENGINE_VERSION], legacy


def _alt(r: dict):
    """S3.02: the target-first bound of an ambiguous trade (equal to net R when the trade wasn't ambiguous)."""
    if not r.get("ambiguous"):
        return r.get("net_r")
    try:
        return (json.loads(r.get("outcome_json") or "{}") or {}).get("net_r_alt")
    except ValueError:
        return None


def _parents(conn, signal_ids: list) -> dict:
    ids = [i for i in signal_ids if i]
    if not ids:
        return {}
    out = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(f"SELECT signal_id, parent_id FROM gov_signals WHERE signal_id IN ({','.join('?' * len(chunk))})",
                              chunk):
            out[r["signal_id"]] = r["parent_id"] or r["signal_id"]
    return out


def _strategy_signals(conn, setup: str, code: str) -> list[dict]:
    if not setup.startswith("my:"):
        return []
    from src.analyst import strategy_watch as SW
    from src.store.db import kv_get
    return [s for s in kv_get(conn, SW.SIGNALS, []) or []
            if f"my:{s.get('strategy')}" == setup and s.get("code") == code and s.get("engine_version") == ENGINE_VERSION]


def report(conn, scope: str) -> dict:
    from src.governance.lifecycle import split
    setup, code = split(scope)
    rows, legacy_n = _rows(conn, setup, code)
    parents = _parents(conn, [r.get("signal_id") for r in rows])
    outs = [{"t": r.get("exit_time") or r.get("resolved_at"), "net": r["net_r"], "severe": r.get("net_r_severe"),
             "cost_known": bool(r.get("cost_known")), "status": r["status"],
             "parent": parents.get(r.get("signal_id")) or r.get("signal_id") or f"plan:{r.get('id')}",
             "ambiguous": bool(r.get("ambiguous")), "alt": _alt(r)}
            for r in rows if r["status"] in RESOLVED and r.get("net_r") is not None]
    for i, s in enumerate(_strategy_signals(conn, setup, code)):
        if s.get("status") in RESOLVED and s.get("net_r") is not None:
            outs.append({"t": s.get("exit_time") or s.get("resolved_at"), "net": s["net_r"], "severe": s.get("net_r_severe"),
                         "cost_known": bool(s.get("cost_known")), "status": s["status"],
                         "parent": s.get("id") or f"mysig:{s.get('time')}:{i}",
                         "ambiguous": bool(s.get("ambiguous")), "alt": s.get("net_r_alt", s["net_r"])})
    outs.sort(key=lambda o: str(o["t"]))
    unknown_cost = sum(1 for o in outs if not o["cost_known"])
    outs = [o for o in outs if o["cost_known"]]
    rs = [o["net"] for o in outs]
    n_parents = len({o["parent"] for o in outs})
    amb = [o for o in outs if o["ambiguous"]]
    alts = [o["alt"] if o["alt"] is not None else o["net"] for o in outs]     # S2.08: one market idea re-found on several timeframes counts once
    sev = [o["severe"] for o in outs if o["severe"] is not None]
    st = stats(rs)
    from src.governance.robust import cluster_stats
    cs = cluster_stats(rs, [o["t"] for o in outs])      # K07-c: trades on the same day aren't independent
    cum = peak = dd = 0.0
    for x in rs:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    streak = 0
    for o in reversed(outs):
        if o["net"] >= 0:
            break
        streak += 1
    half = len(rs) // 2
    first, second = stats(rs[:half]), stats(rs[half:])
    unfilled = sum(1 for r in rows if r["status"] == "not_filled")
    open_ = sum(1 for r in rows if r["status"] == "open")
    rep = {
        "scope": scope, "engine_version": ENGINE_VERSION, "policy_version": P.POLICY_VERSION,
        "n": st["n"], "mean_net_r": st["mean"], "sd": st["sd"], "ci95_lo": st["lo"], "ci95_hi": st["hi"],
        "mean_severe_r": sum(sev) / len(sev) if sev else None, "max_drawdown_r": round(dd, 3),
        "worst_r": min(rs) if rs else None, "loss_streak": streak, "win_rate": (sum(1 for x in rs if x > 0) / len(rs)) if rs else None,
        "first_half_mean": first["mean"], "second_half_mean": second["mean"],
        "open": open_, "unfilled": unfilled, "excluded_unknown_cost": unknown_cost, "legacy_incompatible": legacy_n,
        "ambiguous_n": len(amb), "mean_net_r_alt": (sum(alts) / len(alts)) if alts else None,
        "n_parents": n_parents, "n_eff": cs["n_eff"], "days": cs["clusters"], "ci95_lo_clustered": cs["lo"], "ci95_hi_clustered": cs["hi"],
        "interval_note": "Two 95% ranges: one treating trades as independent, one clustering trades by day. "
                         "The gate uses whichever lower bound is worse.",
    }
    lo_gate = min([x for x in (st["lo"], cs["lo"]) if x is not None], default=None)
    rep["ci95_lo_gate"] = lo_gate
    failed = []
    n_count = min(st["n"], n_parents)
    rep["n_counted"] = n_count
    if n_count < P.REVIEW_MIN_N:
        failed.append(f"{n_count}/{P.REVIEW_MIN_N} resolved forward outcomes on the current simulator"
                      + (f" ({st['n']} results but only {n_parents} distinct setups: re-detections count once)"
                         if n_parents < st["n"] else ""))
    else:
        if lo_gate is None or lo_gate <= 0:
            failed.append(f"95% lower bound {lo_gate:+.2f}R is not above zero (trades clustered by day)"
                          if lo_gate is not None else "no interval")
        if rep["mean_severe_r"] is None or rep["mean_severe_r"] <= 0:
            failed.append("loses money under the severe cost scenario")
        if (first["mean"] or 0) <= 0 or (second["mean"] or 0) <= 0:
            failed.append("not positive in both halves of the record")
        if dd > P.MAX_DRAWDOWN_R:
            failed.append(f"max drawdown {dd:.1f}R exceeds {P.MAX_DRAWDOWN_R:g}R")
        if rs and min(rs) < P.WORST_SINGLE_R:
            failed.append(f"a single loss of {min(rs):.1f}R breaches the {P.WORST_SINGLE_R:g}R tail limit")
        if streak >= P.MAX_LOSS_STREAK:
            failed.append(f"{streak} losses in a row")
    rep["failed"] = failed
    rep["qualifies"] = not failed
    rep["label"] = label(rep)
    return rep


def label(rep: dict) -> str:
    if not rep["n"]:
        extra = f"; {rep['legacy_incompatible']} older results predate the cost-aware simulator and don't count" \
            if rep.get("legacy_incompatible") else ""
        return "No forward evidence on the current simulator yet" + extra
    lo = rep.get("ci95_lo_gate", rep["ci95_lo"])
    eff = f", effective n {rep['n_eff']:g} over {rep['days']} days" if rep.get("n_eff") is not None and rep["n_eff"] < rep["n"] else ""
    return (f"{rep['n']} forward outcomes{eff}, {rep['mean_net_r']:+.2f}R net avg"
            + (f" (95% range {lo:+.2f} to {rep['ci95_hi']:+.2f}R)" if lo is not None else "")
            + (f"; {rep['ambiguous_n']} ambiguous (target-first bound {rep['mean_net_r_alt']:+.2f}R)"
               if rep.get("ambiguous_n") and rep.get("mean_net_r_alt") is not None else "")
            + ("" if rep["qualifies"] else " - not enough to qualify"))


def compact(rep: dict) -> dict:
    keys = ("n", "mean_net_r", "ci95_lo", "ci95_hi", "mean_severe_r", "max_drawdown_r", "worst_r", "loss_streak",
            "first_half_mean", "second_half_mean", "legacy_incompatible", "engine_version", "policy_version", "failed",
            "n_parents", "ambiguous_n", "mean_net_r_alt")
    return {k: rep.get(k) for k in keys}
