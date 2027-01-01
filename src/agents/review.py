"""Compare Kora's and Atlas's views of one setup, and (veto mode only) let Atlas downgrade an eligible setup.

The consolidated view is never more permissive than the policy decision: agreement between two models is not
evidence, so it can't upgrade anything. Atlas's only possible effect is downgrading ELIGIBLE FOR REVIEW to WATCH,
and only once you've switched veto mode on.
"""
from __future__ import annotations

from src.agents.schema import DIMENSIONS
from src.governance import policy as P

AGENT_REASON = "AGENT_OBJECTION"


def compare(kora: dict, atlas: dict | None, blind: dict | None) -> dict:
    rows = []
    for key, label in DIMENSIONS:
        k, a = kora.get(key), (atlas or {}).get(key)
        rows.append({"key": key, "label": label, "kora": k, "atlas": a,
                     "agree": None if a in (None, "unclear") or k in (None, "unclear") else k == a})
    bd = (blind or {}).get("direction")
    return {"rows": rows,
            "blind_direction": bd,
            "blind_agrees": None if bd in (None, "unclear", "neutral") or kora.get("direction") in (None, "unclear") else bd == kora["direction"],
            "verdicts": {"kora": kora.get("verdict"), "atlas": (atlas or {}).get("verdict")},
            "n_agree": sum(1 for r in rows if r["agree"]), "n_disagree": sum(1 for r in rows if r["agree"] is False)}


def consolidate(decision: dict, kora: dict, atlas: dict | None, agreement: dict) -> dict:
    """Plain reasons, in the order a trader reads them. The decision label is the policy's, unchanged."""
    out = []
    if atlas is None:
        out.append("Atlas didn't review this one; Kora's view and the policy decision stand alone.")
    else:
        if agreement.get("blind_agrees") is True:
            out.append(f"Both agents read the market {kora['direction']} (Atlas before seeing Kora's plan).")
        elif agreement.get("blind_agrees") is False:
            out.append(f"Agents disagree on direction: Kora {kora['direction']}, Atlas {agreement['blind_direction']} "
                       "on its own first read.")
        vals = {r["key"]: (r["kora"], r["atlas"]) for r in agreement["rows"]}
        if "incomplete" in vals.get("entry_readiness", ()) or "late" in vals.get("entry_readiness", ()):
            out.append("Entry conditions aren't met yet (or price has moved too far).")
        if {"insufficient", "limited"} & set(vals.get("evidence", ())):
            out.append("Not enough forward evidence for this setup on this market.")
        if {"questionable", "infeasible"} & set(vals.get("execution", ())):
            out.append("Execution (costs, size, hours or news) needs checking.")
        for o in (atlas.get("objections") or [])[:2]:
            out.append(f"Atlas: {o}")
    return {"label": decision.get("label"), "status": decision.get("status"), "reasons": out[:6],
            "summary": "No eligible entry yet." if decision.get("status") != P.ELIGIBLE_FOR_REVIEW else
                       "Eligible for your review." + (" Atlas objects." if (atlas or {}).get("verdict") == "oppose" else "")}


def classify(decision: dict, kora: dict, atlas: dict | None, blind: dict | None, agreement: dict) -> dict:
    """S1.04: one bounded reconciliation pass. Each disagreement is classified and routed:
    factual        -> source verification against Kora's own data (resolved here when the data settles it)
    methodological -> research (a question for an experiment, never a decision change)
    critical       -> blocked review when it's unresolved on an ELIGIBLE decision (applied only if you require reviews
                      or switched veto mode on; in shadow it's recorded, nothing changes)
    No private reasoning is stored: only the labels and the agents' short stated points."""
    items = []
    if not atlas:
        return {"items": [], "critical": False, "detail": None, "state": "unavailable"}
    eligible = decision.get("status") == P.ELIGIBLE_FOR_REVIEW
    dims = decision.get("dimensions") or {}
    reasons = {r.get("code") for r in decision.get("reasons") or []}

    def add(field, kind, route, resolved, note):
        items.append({"field": field, "kind": kind, "route": route, "resolved": resolved, "note": note})

    bd, kd = (blind or {}).get("direction"), kora.get("direction")
    if agreement.get("blind_agrees") is False:
        add("direction", "critical" if eligible else "methodological", "blocked_review" if eligible else "research", False,
            f"blind read {bd} vs Kora {kd}")
    vals = {r["key"]: (r["kora"], r["atlas"]) for r in agreement.get("rows") or [] if r.get("agree") is False}
    if "execution" in vals:
        acct_ok = (dims.get("account") or {}).get("state", "OK") == "OK" and not reasons & {"COST_SPREAD_HIGH", "COST_RR_TOO_LOW",
                                                                                          "COST_UNKNOWN"}
        feed_ok = (dims.get("feed") or {}).get("state", "OK") == "OK"
        if vals["execution"][1] in ("infeasible", "questionable") and acct_ok and feed_ok:
            add("execution", "factual", "source_verification", True,
                "Kora's live data shows spread, size, hours and news within policy: resolved against the data")
        else:
            add("execution", "critical" if eligible and vals["execution"][1] == "infeasible" else "factual",
                "blocked_review" if eligible and vals["execution"][1] == "infeasible" else "source_verification", False,
                f"execution: Kora {vals['execution'][0]}, Atlas {vals['execution'][1]}")
    if "entry_readiness" in vals:
        trig_ok = (dims.get("trigger") or {}).get("state", "OK") == "OK"
        add("entry_readiness", "factual", "source_verification", trig_ok,
            "trigger checks pass on Kora's data" if trig_ok else f"entry: Kora {vals['entry_readiness'][0]}, "
                                                                 f"Atlas {vals['entry_readiness'][1]}")
    if "evidence" in vals:
        add("evidence", "methodological", "research", False, f"evidence: Kora {vals['evidence'][0]}, Atlas {vals['evidence'][1]}")
    if "verdict" in vals and not any(i["kind"] == "critical" for i in items):
        add("verdict", "methodological", "research", False, f"verdict: Kora {vals['verdict'][0]}, Atlas {vals['verdict'][1]}")
    crit = [i for i in items if i["kind"] == "critical" and not i["resolved"]]
    return {"items": items, "critical": bool(crit), "detail": "; ".join(i["note"] for i in crit) or None,
            "state": "available"}


def would_veto(atlas: dict | None) -> bool:
    return bool(atlas) and atlas.get("verdict") == "oppose"


def apply_veto(conn, cand: dict, atlas: dict) -> dict:
    """Downgrade an ELIGIBLE decision to WATCH with Atlas's reason, recorded as a superseding decision."""
    from src.governance import ledger as GL
    d = cand.get("decision") or {}
    if d.get("status") != P.ELIGIBLE_FOR_REVIEW or any(r.get("code") == AGENT_REASON for r in d.get("reasons") or []):
        return d
    first = ((atlas.get("objections") or [None])[0] or atlas.get("summary") or "").rstrip(".")
    r = P.reason(AGENT_REASON, first[:140] or None)
    reasons = list(d.get("reasons") or []) + [r]
    status = P.worst(reasons, P.ELIGIBLE_FOR_REVIEW)
    from datetime import datetime, timezone
    new = {**P.versions(), **d, "evaluated_at": datetime.now(timezone.utc).isoformat(), "reasons": reasons, "status": status, "label": P.LABEL[status], "tone": P.TONE[status],
           "summary": f"{P.LABEL[status]}: {r['message']}", "actionable": status == P.ELIGIBLE_FOR_REVIEW,
           "blockers": [x["code"] for x in reasons if P.SEVERITY[x["status"]] < P.SEVERITY[P.ELIGIBLE_FOR_REVIEW]]}
    new.pop("recorded", None)
    from src.governance.decision import dimensions
    new["dimensions"] = dimensions(reasons)
    new = GL.record_decision(conn, new)
    cand["decision"] = new
    return new
