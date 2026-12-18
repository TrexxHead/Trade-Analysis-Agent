"""Five-part confidence (K10-a). Pure Python.

One number hides too much. Every candidate carries five separate answers instead, each in plain words:

1. Observation quality - is the picture trustworthy? (finished bars, feed, data quality, missing features)
2. Historical evidence - what the forward record on the current simulator says (n, effective n, 95% range)
3. Predictive probability - a win probability ONLY if the context model is calibrated out of sample; otherwise
   None with the reason. Never invented, never an LLM number.
4. Suitability - does it fit you and your account (fit / precision / unfit, tradable at your risk, style)
5. Decision - what the fail-closed policy decided

The engine's old 0-100 "confidence" stays, but it is labelled for what it is: a replay-calibrated setup score.
It is not a probability and nothing here turns it into one.
"""
from __future__ import annotations

SCORE_LABEL = "Setup score"
SCORE_HELP = ("Rule score shrunk toward the replayed hit rate of this setup on this market. A ranking aid, "
              "not a probability of winning.")


def _tone(good: bool | None) -> str:
    return "g" if good else ("m" if good is None else "a")


def observation(rep: dict, env=None, decision: dict | None = None) -> dict:
    issues = []
    for r in (decision or {}).get("reasons") or []:         # the gate's own data checks come first
        if str(r.get("code", "")).startswith("DATA_"):
            issues.append(("bad: " if r.get("code") != "DATA_FALLBACK_FEED" else "") + r.get("message", r["code"]))
    if rep.get("bar_closed") is False:
        issues.append("last bar still forming")
    if getattr(env, "feed_fallback", False) and not any("fallback" in i.lower() for i in issues):
        issues.append("backup feed (Deriv) in use")
    q = rep.get("data_quality") or {}
    if q.get("grade") in ("watch", "bad"):
        issues.append(f"candle quality {q['grade']}" + (f": {q['issues'][0]}" if q.get("issues") else ""))
    grade = "bad" if any(i.startswith("bad") or "quality bad" in i for i in issues) else ("watch" if issues else "good")
    issues = [i.removeprefix("bad: ") for i in issues]
    checked = "no candle problems found" if q else "candle quality not checked this cycle"
    text = f"Finished bars, primary feed, {checked}" if not issues else "; ".join(dict.fromkeys(i.rstrip(". ") for i in issues))
    return {"key": "observation", "title": "Observation quality", "value": grade, "text": text, "tone": _tone(grade == "good")}


def evidence_part(ev: dict | None) -> dict:
    if not ev or not ev.get("n"):
        legacy = (ev or {}).get("legacy_incompatible")
        return {"key": "evidence", "title": "Historical evidence", "value": "none",
                "text": "No forward outcomes on the current simulator yet" + (f" ({legacy} older results don't count)" if legacy else ""),
                "tone": "m"}
    return {"key": "evidence", "title": "Historical evidence", "value": "qualifies" if ev.get("qualifies") else "not enough",
            "text": ev.get("label") or "", "tone": _tone(bool(ev.get("qualifies"))),
            "n": ev.get("n"), "n_eff": ev.get("n_eff"), "lo": ev.get("ci95_lo_gate"), "hi": ev.get("ci95_hi")}


def probability(cand: dict, model: dict | None) -> dict:
    """A probability only when the model's out-of-sample calibration earned it - and still only a label."""
    cal = (model or {}).get("calibration") or {}
    p = (cand.get("context") or {}).get("p")
    if not model:
        why = "No context model trained yet"
    elif not cal.get("calibrated"):
        why = "Context model isn't calibrated out of sample" + (f" (skill {cal['skill']:+.1%} on {cal['n']} held-out setups)"
                                                                  if cal.get("n") else "")
    elif p is None:
        why = "No feature vector for this setup"
    else:
        return {"key": "probability", "title": "Predictive probability", "value": round(float(p), 3),
                "text": f"Model win probability {float(p):.0%} (calibrated on {cal['n']} held-out setups; a label only, never a gate)",
                "tone": "m"}
    return {"key": "probability", "title": "Predictive probability", "value": None, "text": why + ", so none is shown.", "tone": "m"}


def suitability(cand: dict) -> dict:
    fit = cand.get("fit")
    sz = cand.get("sizing") or {}
    if fit == "unfit" or sz.get("tradable") is False:
        txt = "Doesn't fit your account at your risk ceiling" + (f": {sz['reason']}" if sz.get("reason") else "")
        return {"key": "suitability", "title": "Suitability", "value": "unfit", "text": txt, "tone": "a"}
    if fit == "precision":
        return {"key": "suitability", "title": "Suitability", "value": "precision",
                "text": "Fits only with the tighter precision entry", "tone": "a"}
    if fit == "full":
        return {"key": "suitability", "title": "Suitability", "value": "fits", "text": "Fits your account at your risk setting", "tone": "g"}
    return {"key": "suitability", "title": "Suitability", "value": None, "text": "Account fit not known (no account data)", "tone": "m"}


def decision_part(d: dict | None) -> dict:
    if not d:
        return {"key": "decision", "title": "Decision", "value": None, "text": "Not evaluated", "tone": "m"}
    why = next((r.get("message") for r in d.get("reasons") or []), None)
    return {"key": "decision", "title": "Decision", "value": d.get("label") or d.get("status"),
            "text": (d.get("label") or d.get("status") or "") + (f": {why}" if why else ""), "tone": d.get("tone") or "m"}


def parts(rep: dict, cand: dict, ev: dict | None, model: dict | None, env=None) -> dict:
    return {"score": {"label": SCORE_LABEL, "value": cand.get("confidence"), "help": SCORE_HELP},
            "parts": [observation(rep, env, cand.get("decision")), evidence_part(ev), probability(cand, model), suitability(cand),
                      decision_part(cand.get("decision"))]}
