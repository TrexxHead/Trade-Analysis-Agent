"""Does Atlas actually help? Scored only on outcomes that resolved AFTER its review was recorded.

Every reviewed setup that Kora also logged as a plan is resolved on real candles (net R after costs). From those:
- mean result when Atlas said support / caution / oppose;
- the veto counterfactual: the R that vetoing every "oppose" would have removed (negative total = losses avoided);
- direction: how often Atlas's blind read matched Kora's plan direction, and how each did.

Until there are enough resolved reviews the verdict says so. Agreement between two models is not evidence.
"""
from __future__ import annotations

from src.agents import ledger as AL

MIN_N = 20
MIN_OPPOSE = 8


def rows(conn) -> list[dict]:
    from src.governance import ledger as GL
    GL.ensure(conn)          # a fresh install has no kora_plans yet: the page must still open
    AL.ensure(conn)
    q = ("SELECT r.signal_id, r.code, r.setup, r.direction, r.would_veto, r.agreement_json, r.at, a.verdict, "
         "p.net_r, p.status FROM agent_reviews r "
         "JOIN kora_plans p ON p.signal_id = r.signal_id "
         "LEFT JOIN agent_assessments a ON a.assessment_id = r.atlas_review_id "
         "WHERE r.atlas_available = 1 AND p.net_r IS NOT NULL AND p.status IN ('won', 'lost', 'expired')")
    import json
    out = []
    for r in conn.execute(q).fetchall():
        d = dict(r)
        try:
            d["agreement"] = json.loads(d.pop("agreement_json") or "{}")
        except ValueError:
            d["agreement"] = {}
        out.append(d)
    return out


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def scorecard(conn) -> dict:
    rs = rows(conn)
    by = {v: [r["net_r"] for r in rs if r["verdict"] == v] for v in ("support", "caution", "oppose")}
    veto = [r["net_r"] for r in rs if r["would_veto"]]
    agree = [r["net_r"] for r in rs if (r["agreement"] or {}).get("blind_agrees") is True]
    disagree = [r["net_r"] for r in rs if (r["agreement"] or {}).get("blind_agrees") is False]
    out = {"n": len(rs), "by_verdict": {k: {"n": len(v), "mean_r": _mean(v)} for k, v in by.items()},
           "veto": {"n": len(veto), "sum_r": sum(veto) if veto else 0.0, "mean_r": _mean(veto)},
           "blind": {"agree_n": len(agree), "agree_mean_r": _mean(agree), "disagree_n": len(disagree), "disagree_mean_r": _mean(disagree)},
           "all_mean_r": _mean([r["net_r"] for r in rs])}
    if len(rs) < MIN_N or len(veto) < MIN_OPPOSE:
        out["enough"] = False
        out["verdict"] = (f"Not enough data yet: {len(rs)} reviewed setups have resolved ({MIN_N} needed), {len(veto)} of them "
                          f"opposed by Atlas ({MIN_OPPOSE} needed). Keep Atlas in shadow mode until then.")
    else:
        out["enough"] = True
        s = out["veto"]["sum_r"]
        out["verdict"] = (f"Over {len(rs)} resolved reviews, the setups Atlas opposed made {out['veto']['mean_r']:+.2f}R on average "
                          f"versus {out['all_mean_r']:+.2f}R overall. Vetoing them would have "
                          + (f"avoided {abs(s):.1f}R of losses." if s < 0 else f"given up {s:.1f}R of profit.")
                          + " This is one sample, not proof.")
    return out
