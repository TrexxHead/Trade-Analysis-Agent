"""S7.04: the portfolio view on the Positions page ("Costs and process" tab).

Four record types are kept apart and never added together:
  actual  - closed trades on your live account (read-only MT5 history)
  demo    - closed trades on a demo account
  paper   - Kora's practice account (quote-sampled fills; practice, not evidence)
  shadow  - forward-tracked plans resolved on the simulator (hypothetical, never traded)
Plus expected vs observed costs and matching coverage (execution ledger), exposure groups across open positions and
your process adherence over the last 7 days.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KINDS = {
    "actual": "Your live account (real money)",
    "demo": "Demo account",
    "paper": "Kora's practice account (practice fills: not evidence)",
    "shadow": "Forward-tracked plans on the simulator (hypothetical: never traded)",
}


def _summ(vals: list[float], unit: str) -> dict:
    if not vals:
        return {"n": 0, "unit": unit}
    wins = sum(1 for v in vals if v > 0)
    return {"n": len(vals), "unit": unit, "total": round(sum(vals), 2), "mean": round(sum(vals) / len(vals), 3),
            "win_rate": round(wins / len(vals), 3)}


def records(conn, trades: list[dict], days: int = 90, now=None) -> dict:
    from src.store import accounts as AC
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat()
    reg = AC.registry(conn)
    live, demo, unknown = [], [], 0
    for t in trades:
        if (t.get("close_time") or "") < since:
            continue
        k = AC.kind(reg, t.get("account_id"))
        if k == "demo":
            demo.append(float(t.get("pnl") or 0))
        elif k == "live":
            live.append(float(t.get("pnl") or 0))
        else:
            unknown += 1
    paper, shadow = [], []
    try:
        paper = [float(r[0]) for r in conn.execute("SELECT r FROM paper_trades WHERE status = 'closed' AND r IS NOT NULL "
                                                   "AND closed_at >= ?", (since,))]
    except Exception:
        pass
    try:
        shadow = [float(r[0]) for r in conn.execute("SELECT net_r FROM kora_plans WHERE net_r IS NOT NULL AND resolved_at >= ?",
                                                    (since,))]
    except Exception:
        pass
    return {"days": days, "kinds": KINDS, "unlabelled": unknown,
            "rows": {"actual": _summ(live, "money"), "demo": _summ(demo, "money"),
                     "paper": _summ(paper, "R"), "shadow": _summ(shadow, "R")}}


def costs(conn, days: int = 90, now=None) -> dict:
    """Expected (the simulator's assumption) vs observed (your fills) adverse cost per leg, in R per unit of size."""
    try:
        from src.governance import execution as EX
        rep = EX.report(conn, days=days, now=now)
    except Exception as e:
        return {"error": str(e), "segments": [], "legs": 0}
    segs = []
    for s in rep["segments"]:
        exp = s["recalibrated_r"] if s["recalibrated_r"] is not None else s["assumed_r"]
        obs = s["median_r"]
        segs.append({"segment": s["segment"], "legs": s["legs"], "measured": s["measured"], "expected_r": exp,
                     "observed_median_r": obs, "observed_p90_r": s["p90_r"] if s["p90_r"] is not None else s["p90_r_low_support"],
                     "p90_low_support": s["p90_r"] is None and s["p90_r_low_support"] is not None,
                     "gap_r": None if exp is None or obs is None else round(obs - exp, 4),
                     "matched_share": s["matched_share"], "review": s["review"], "unmatched": s["unmatched"],
                     "warnings": s["warnings"]})
    return {"legs": rep["legs"], "matched_share": rep["matched_share"], "segments": segs, "empty_reason": rep.get("empty_reason")}


def exposure(positions: list[dict]) -> list[dict]:
    """Same-direction risk grouped across correlated markets (gold with silver and platinum), live and demo apart."""
    from src.analyst.mtf_study import linked_exposure
    out = []
    for kind in ("live", "demo"):
        ps = [{"code": p.get("code") or p.get("symbol"), "direction": p.get("direction"), "risk_r": 1.0}
              for p in positions if (p.get("acct_kind") or "live") == kind]
        for g in linked_exposure(ps):
            out.append({**g, "account": kind, "positions": int(g["risk_r"])})
    return sorted(out, key=lambda g: (g["account"] != "live", -g["positions"]))


def adherence(conn, trades: list[dict], now=None) -> list[str]:
    try:
        from src.analyst.coach import weekly_adherence
        since = ((now or datetime.now(timezone.utc)) - timedelta(days=7)).isoformat()
        return [x.lstrip("• ") for x in weekly_adherence(conn, [t for t in trades if (t.get("close_time") or "") >= since], since)]
    except Exception:
        return []


def view(conn, trades: list[dict], positions: list[dict], now=None) -> dict:
    return {"records": records(conn, trades, now=now), "costs": costs(conn, now=now), "exposure": exposure(positions),
            "adherence": adherence(conn, trades, now=now)}
