"""One assessment format for both agents, so their views can be compared field by field.

Every field is a fixed label, never a number. Agents may not invent probabilities or confidence figures (a
non-negotiable); `clean()` removes any that slip into the text. Kora's side is built from her engine's report and
the policy decision, with no model call, so her view costs nothing.
"""
from __future__ import annotations

import re

DIRECTIONS = ("bullish", "bearish", "neutral", "unclear")
READINESS = ("ready", "incomplete", "late", "invalid", "unclear")
EVIDENCE = ("sufficient", "limited", "insufficient", "unclear")
EXECUTION = ("feasible", "questionable", "infeasible", "unclear")
VERDICTS = ("support", "caution", "oppose")
DIMENSIONS = (("direction", "Direction"), ("entry_readiness", "Entry readiness"), ("evidence", "Historical evidence"),
              ("execution", "Execution feasibility"))

_LIST = {"type": "array", "items": {"type": "string"}}
_PROPS = {
    "direction": {"type": "string", "enum": list(DIRECTIONS)},
    "entry_readiness": {"type": "string", "enum": list(READINESS)},
    "evidence": {"type": "string", "enum": list(EVIDENCE)},
    "execution": {"type": "string", "enum": list(EXECUTION)},
    "verdict": {"type": "string", "enum": list(VERDICTS)},
    "key_points": _LIST, "objections": _LIST, "missing_evidence": _LIST,
    "summary": {"type": "string"},
}
ASSESSMENT = {"type": "object", "additionalProperties": False, "required": list(_PROPS), "properties": _PROPS}
REVIEW = {"type": "object", "additionalProperties": False, "required": list(_PROPS) + ["changes"],
          "properties": {**_PROPS, "changes": _LIST}}
NOTE = {"type": "object", "additionalProperties": False,
        "required": ["headline", "findings", "concerns", "experiments", "questions_for_jowayne"],
        "properties": {"headline": {"type": "string"}, "findings": _LIST, "concerns": _LIST,
                       "experiments": {"type": "array", "items": {
                           "type": "object", "additionalProperties": False, "required": ["hypothesis", "test", "market"],
                           "properties": {"hypothesis": {"type": "string"}, "test": {"type": "string"},
                                          "market": {"type": "string"}}}},
                       "questions_for_jowayne": _LIST}}

_PROB = re.compile(r"(\b\d{1,3}(?:\.\d+)?\s?%\s*(?:chance|probab\w*|likel\w*|confiden\w*|certain\w*|odds))|"
                   r"((?:chance|probab\w*|likelihood|confidence|odds)\b[^.;]{0,25}?\b\d{1,3}(?:\.\d+)?\s?%)", re.I)
REDACTED = "[figure removed: agents may not invent probabilities]"


def scrub(text) -> str:
    return _PROB.sub(REDACTED, str(text or ""))[:400]


def _enum(v, allowed, default="unclear"):
    v = str(v or "").strip().lower()
    return v if v in allowed else default


def clean(obj: dict | None, review: bool = False) -> dict | None:
    """Validate a model's reply. Unknown labels become 'unclear' (verdict: 'caution'); lists keep 5 items."""
    if not isinstance(obj, dict):
        return None
    out = {"direction": _enum(obj.get("direction"), DIRECTIONS),
           "entry_readiness": _enum(obj.get("entry_readiness"), READINESS),
           "evidence": _enum(obj.get("evidence"), EVIDENCE),
           "execution": _enum(obj.get("execution"), EXECUTION),
           "verdict": _enum(obj.get("verdict"), VERDICTS, "caution"),
           "summary": scrub(obj.get("summary"))}
    for k in ("key_points", "objections", "missing_evidence") + (("changes",) if review else ()):
        v = obj.get(k) or []
        out[k] = [scrub(x) for x in (v if isinstance(v, list) else [v]) if str(x).strip()][:5]
    return out


def clean_note(obj: dict | None) -> dict | None:
    if not isinstance(obj, dict):
        return None
    ex = []
    for e in (obj.get("experiments") or [])[:4]:
        if isinstance(e, dict) and str(e.get("hypothesis", "")).strip():
            ex.append({"hypothesis": scrub(e["hypothesis"]), "test": scrub(e.get("test")), "market": scrub(e.get("market"))[:20]})
    return {"headline": scrub(obj.get("headline"))[:200],
            **{k: [scrub(x) for x in (obj.get(k) or []) if str(x).strip()][:6] for k in ("findings", "concerns", "questions_for_jowayne")},
            "experiments": ex}


# ---------------------------------------------------------------- Kora's view, straight from her engine (no model call)
_READY = {"ELIGIBLE_FOR_REVIEW": "ready", "WAIT_FOR_CONFIRMATION": "incomplete", "EXPIRED": "late", "INVALIDATED": "invalid"}
_EXEC_BAD = {"COST_SPREAD_HIGH", "COST_RR_TOO_LOW", "SIZE_MIN_LOT_EXCEEDS_CAP", "MARGIN_INSUFFICIENT"}
_EXEC_UNKNOWN = {"COST_UNKNOWN", "SIZE_UNKNOWN", "CONTRACT_UNKNOWN", "ACCOUNT_UNKNOWN", "ACCOUNT_STALE"}


def kora_view(rep: dict, cand: dict, decision: dict, evidence: dict | None) -> dict:
    codes = {r["code"] for r in decision.get("reasons") or []}
    st = decision.get("status")
    ready = _READY.get(st) or ("late" if "LATE_ENTRY" in codes else "incomplete" if "CONFIRMATION_INCOMPLETE" in codes
                               else "unclear" if st == "DATA_UNAVAILABLE" else "ready")
    ev = evidence or {}
    if ev.get("qualifies"):
        evid = "sufficient"
    elif (ev.get("n") or 0) >= 15:
        evid = "limited"
    else:
        evid = "insufficient"
    execution = "infeasible" if codes & _EXEC_BAD else "questionable" if codes & _EXEC_UNKNOWN else "feasible"
    if st == "ELIGIBLE_FOR_REVIEW":
        verdict = "support"
    elif ready in ("invalid", "late") or execution == "infeasible":
        verdict = "oppose"
    else:
        verdict = "caution"
    d = (cand.get("direction") or "").lower()
    blocking = [r["message"].rstrip(".") for r in decision.get("reasons") or [] if r.get("status") == st][:3]
    return {
        "direction": "bullish" if d in ("long", "buy") else "bearish" if d in ("short", "sell") else "unclear",
        "entry_readiness": ready, "evidence": evid, "execution": execution, "verdict": verdict,
        "key_points": [str(x) for x in (cand.get("confluence") or [])][:5],
        "objections": [str(x) for x in (cand.get("objections") or cand.get("against") or [])][:5],
        "missing_evidence": list(ev.get("failed") or [])[:3],
        "summary": (f"{cand.get('setup_name') or cand.get('setup')}: {decision.get('label', st)}"
                    + (f" - {'; '.join(blocking)}" if blocking else "")),
        "source": "engine",
    }
