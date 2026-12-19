"""The deterministic decision function (K01/K08).

decide(inp) takes a fully-assembled, point-in-time input (see gate.build_input) and returns a decision:
a status from policy.STATUSES, every reason that applied (hard gates listed even when a worse one wins),
the versions it was made under and when it stops being valid. It reads nothing from the database and
calls nothing external, so the same input always gives the same decision - in the hub, Telegram, the
briefs and the chat.

Hard gates run before anything is ranked. Missing information fails closed: it can make a candidate
WATCH or NOT_ELIGIBLE, never ELIGIBLE. There is no order endpoint behind any status.
"""
from __future__ import annotations

from datetime import datetime

from src.governance import policy as P

SYNTHETIC_KINDS = ("Synthetics",)
NO_CALENDAR_KINDS = ("Synthetics", "Crypto", "Custom")


def _age_s(now: datetime, iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def _side(d: str | None) -> str:
    return {"buy": "long", "sell": "short"}.get(str(d or "").lower(), str(d or "").lower())


def data_reasons(inp: dict) -> list[dict]:
    """Gates that apply to the market as a whole (with or without a candidate)."""
    gov, now, out = inp.get("gov") or {}, inp["now"], []
    if P.setting(gov, "kill_switch"):
        out.append(P.reason("KILL_SWITCH"))
    if inp.get("source") == "sim":
        out.append(P.reason("DATA_SIMULATED"))
    if inp.get("feed_fallback"):
        out.append(P.reason("DATA_FALLBACK_FEED"))
    svc = inp.get("service_age_s")
    if svc is not None and svc > P.setting(gov, "service_max_age_mult") * (inp.get("interval_s") or 900):
        out.append(P.reason("DATA_SERVICE_STALE", f"last scan {svc / 60:.0f} min ago"))
    if inp.get("market_open") is False:
        # Closed (weekend, nightly session break, daily maintenance): old quotes and bars are expected, so they are
        # not reported as a data fault. Still never actionable.
        out.append(P.reason("MARKET_CLOSED", f"reopens {inp['reopens']}" if inp.get("reopens") else None))
        return out
    q = inp.get("quote") or {}
    ferr = inp.get("feed_error")
    if not q.get("updated_at") or not (q.get("price") or q.get("bid")):
        out.append(P.reason("DATA_NO_QUOTE", f"feed says: {ferr}"[:160] if ferr else None))
    else:
        age = _age_s(now, q["updated_at"])
        if age is None or age > P.setting(gov, "max_quote_age_s") or age < -120:     # future = clock skew: distrust
            out.append(P.reason("DATA_STALE_QUOTE", f"{(age or 0) / 60:.0f} min old"))
    if inp.get("bar_abnormal"):
        out.append(P.reason("DATA_ABNORMAL_BAR", str(inp["bar_abnormal"].get("detail") or "")[:160] or None))
    tfm = inp.get("tf_minutes") or 60
    bage = _age_s(now, inp.get("bar_time"))
    if bage is None or bage > (tfm * 60) * (1 + P.setting(gov, "max_bar_age_mult")):
        why = "no candles" if bage is None else f"newest candle opened {bage / 3600:.1f} h ago"
        out.append(P.reason("DATA_STALE_BARS", (why + (f"; feed says: {ferr}" if ferr else ""))[:200]))
    return out


def candidate_reasons(inp: dict) -> list[dict]:
    gov, now, c, out = inp.get("gov") or {}, inp["now"], inp["cand"], []
    sign = 1 if c["direction"] == "long" else -1
    entry, stop, tp = float(c["entry"]), float(c["stop"]), float(c["tp1"])
    risk = abs(entry - stop)
    if risk <= 0 or sign * (tp - entry) <= 0 or sign * (entry - stop) <= 0:
        return [P.reason("GEOMETRY_INVALID")]

    # signal life
    sig = inp.get("signal") or {}
    if sig.get("valid_until") and now >= datetime.fromisoformat(sig["valid_until"]):
        out.append(P.reason("SIGNAL_EXPIRED", f"valid until {sig['valid_until'][11:16]} UTC"))

    # where price is now
    q = inp.get("quote") or {}
    bid, ask = q.get("bid"), q.get("ask")
    px = q.get("price") or ((bid + ask) / 2 if bid and ask else None)
    exit_side = (bid if sign > 0 else ask) or px
    if exit_side is not None and sign * (exit_side - stop) <= 0:
        out.append(P.reason("PRICE_THROUGH_STOP"))
    elif px is not None and c.get("entry_type", "market") == "market":
        frac = P.setting(gov, "late_entry_frac")
        if sign * (px - entry) > frac * risk:
            out.append(P.reason("LATE_ENTRY", f"{abs(px - entry) / risk:.2f} of the stop away"))

    # scope / approval
    sc = inp.get("scope") or {}
    if sc.get("playbook_off"):
        out.append(P.reason("SCOPE_OFF"))
    stt = sc.get("state")
    if stt == P.QUARANTINED:
        out.append(P.reason("SCOPE_QUARANTINED"))
    elif stt == P.RETIRED:
        out.append(P.reason("SCOPE_RETIRED"))
    elif stt == P.APPROVED and not sc.get("problems"):
        pass
    else:
        for code in (sc.get("problems") or ["SCOPE_NOT_APPROVED"]):
            out.append(P.reason(code))
        if sc.get("exception"):
            out.append(P.reason("EXCEPTION_WATCH_ONLY", f"until {str(sc['exception'])[:10]}"))
    if c.get("variant") == "precision":
        out.append(P.reason("VARIANT_UNVALIDATED"))

    # confirmation (the setup's own rule bar)
    if c.get("confirmed") is False or (c.get("confidence") is not None and c["confidence"] < (inp.get("min_rule_score") or 55)):
        out.append(P.reason("CONFIRMATION_INCOMPLETE", "rule score below the setup's own bar"))

    # costs
    spread = (ask - bid) if (bid and ask and ask >= bid) else None
    if spread is None:
        out.append(P.reason("COST_UNKNOWN"))
    else:
        if spread / risk > P.setting(gov, "max_spread_frac"):
            out.append(P.reason("COST_SPREAD_HIGH", f"spread is {spread / risk:.0%} of the stop"))
        net_rr = (abs(tp - entry) - spread) / (risk + spread)
        if net_rr < P.setting(gov, "min_net_rr"):
            out.append(P.reason("COST_RR_TOO_LOW", f"{net_rr:.2f}R after spread"))

    # size / margin (display-only sizing; Kora never adjusts size to fit)
    sz = c.get("sizing") or {}
    if sz.get("tradable") is None:
        out.append(P.reason("CONTRACT_UNKNOWN") if sz.get("missing") == "contract" else P.reason("SIZE_UNKNOWN"))
    elif sz.get("tradable") is False:
        out.append(P.reason("MARGIN_INSUFFICIENT") if "margin" in str(sz.get("reason", "")).lower()
                   else P.reason("SIZE_MIN_LOT_EXCEEDS_CAP"))

    # account identity
    acct = inp.get("account") or {}
    if not acct.get("mode"):
        out.append(P.reason("ACCOUNT_UNKNOWN"))
    else:
        if acct.get("reading_demo_only"):
            out.append(P.reason("ACCOUNT_DEMO_ONLY"))
        if acct.get("age_s") is None or acct["age_s"] > P.setting(gov, "account_max_age_s"):
            out.append(P.reason("ACCOUNT_STALE"))

    # exposure
    pos = [p for p in inp.get("positions") or [] if (p.get("acct_kind") or "live") == (acct.get("mode") or "live")]
    code = inp["code"]
    if any(p.get("code") == code for p in pos):
        out.append(P.reason("RISK_EXISTING_POSITION"))
    else:
        group = next((g for g in P.CORRELATED if code in g), set())
        if any(p.get("code") in group and _side(p.get("direction")) == c["direction"] for p in pos):
            out.append(P.reason("RISK_CORRELATED"))
    if len(pos) >= P.setting(gov, "max_open_positions"):
        out.append(P.reason("RISK_TOO_MANY_OPEN", f"{len(pos)} open"))

    # your own limits: daily cap, per-market cooldown, optional cooldown after a loss
    lim = inp.get("limits") or {}
    cap = int(P.setting(gov, "max_reviews_day"))
    if (lim.get("reviews_today") or 0) >= cap:
        out.append(P.reason("RISK_DAILY_LIMIT", f"{lim['reviews_today']}/{cap} today"))
    last = _age_s(now, lim.get("last_review_same_dir_at"))
    if last is not None and 0 <= last < P.setting(gov, "cooldown_h") * 3600:
        out.append(P.reason("RISK_COOLDOWN", f"last one {last / 3600:.1f} h ago"))
    lc = P.setting(gov, "loss_cooldown_h")
    loss = _age_s(now, lim.get("last_live_loss_at"))
    if lc > 0 and loss is not None and 0 <= loss < lc * 3600:
        out.append(P.reason("RISK_LOSS_COOLDOWN", f"{(lc * 3600 - loss) / 3600:.1f} h left"))
    ddl = P.setting(gov, "drawdown_pause_pct")
    dd = (lim.get("drawdown") or {}).get("drawdown")
    if ddl > 0 and dd is not None and dd * 100 >= ddl:
        out.append(P.reason("RISK_DRAWDOWN_PAUSE", f"{dd * 100:.1f}% below the high (your limit {ddl:g}%)"))

    # model staleness: confidence figures come from calibration that must be recent
    mage = _age_s(now, inp.get("calibrated_at"))
    if mage is None or mage > P.setting(gov, "model_max_age_days") * 86400:
        out.append(P.reason("MODEL_STALE", "never calibrated" if mage is None else f"last calibrated {mage / 86400:.0f} days ago"))

    # calendar (real markets only: synthetic prices don't react to news)
    if inp.get("kind") not in NO_CALENDAR_KINDS:
        cal = inp.get("calendar") or {}
        if cal.get("age_h") is None or cal["age_h"] > P.setting(gov, "calendar_max_age_h"):
            out.append(P.reason("CALENDAR_STALE"))
        elif cal.get("next_high_min") is not None and cal["next_high_min"] <= P.setting(gov, "news_guard_min"):
            out.append(P.reason("NEWS_IMMINENT", f"{cal.get('next_high_title', 'event')} in {cal['next_high_min']:.0f} min"))
    return out


def review_reasons(inp: dict) -> list[dict]:
    """S1: the independent-review dimension. inp["review"] comes from the agent ledger (gate.build_input):
    {"required", "mode", "present", "available", "expired", "would_veto", "conflict", "independent", "objection"}.
    Shadow mode with no requirement adds nothing. A missing, failed, timed-out or expired review is UNAVAILABLE,
    never agreement. Agreement adds nothing either: reviews can only hold a decision back."""
    rv = inp.get("review") or {}
    out = []
    usable = rv.get("present") and rv.get("available") and not rv.get("expired")
    if rv.get("mode") == "veto" and usable and rv.get("would_veto"):
        out.append(P.reason("AGENT_OBJECTION", (rv.get("objection") or "")[:140] or None))
    if rv.get("required"):
        if not usable:
            why = "not run" if not rv.get("present") else ("expired" if rv.get("expired") else (rv.get("state") or "unavailable"))
            out.append(P.reason("REVIEW_UNAVAILABLE", why))
        elif rv.get("independent") is False:
            out.append(P.reason("REVIEW_NOT_INDEPENDENT"))
    if (rv.get("required") or rv.get("mode") == "veto") and usable and rv.get("conflict") == "critical":
        out.append(P.reason("REVIEW_CONFLICT", (rv.get("conflict_detail") or "")[:140] or None))
    return out


def dimensions(reasons: list[dict]) -> dict:
    """Each dimension's own state (the most restrictive reason in it) and its reason codes. Unknown codes fail closed
    into 'control' as NOT_ELIGIBLE-or-worse, exactly as they already count in the overall status."""
    dims = {k: {"state": "OK", "codes": []} for k in P.DIMENSIONS}
    for r in reasons:
        k = P.DIMENSION_OF.get(r["code"], "control")
        d = dims[k]
        d["codes"].append(r["code"])
        if d["state"] == "OK" or P.SEVERITY[r["status"]] < P.SEVERITY[d["state"]]:
            d["state"] = r["status"]
    return dims


def derive(dims: dict, has_candidate: bool) -> str:
    """The one visible decision, from the dimensions alone."""
    states = [d["state"] for d in dims.values() if d["state"] != "OK"]
    status = min(states, key=lambda s: P.SEVERITY[s]) if states else (P.ELIGIBLE_FOR_REVIEW if has_candidate else P.NO_SETUP)
    if not has_candidate and status in (P.WATCH, P.WAIT_FOR_CONFIRMATION):
        status = P.NO_SETUP
    return status


def decide(inp: dict) -> dict:
    reasons = data_reasons(inp)
    cand = inp.get("cand")
    if cand:
        reasons += candidate_reasons(inp)
        reasons += review_reasons(inp)
    dims = dimensions(reasons)
    status = derive(dims, bool(cand))
    v = P.versions()
    sig = inp.get("signal") or {}
    first = next((r["message"] for r in reasons if r["status"] == status), None)
    summary = P.LABEL[status] + (f": {first}" if first else "")
    return {
        "status": status, "label": P.LABEL[status], "tone": P.TONE[status], "summary": summary,
        "reasons": reasons, "blockers": [r["code"] for r in reasons if P.SEVERITY[r["status"]] < P.SEVERITY[P.ELIGIBLE_FOR_REVIEW]],
        "code": inp["code"], "scope": (inp.get("scope") or {}).get("scope"), "signal_id": sig.get("signal_id"),
        "evaluated_at": inp["now"].isoformat(), "expires_at": sig.get("valid_until"),
        "account_mode": (inp.get("account") or {}).get("mode"), "data_asof": inp.get("bar_time"),
        "quote_asof": (inp.get("quote") or {}).get("updated_at"), "source": inp.get("source"),
        "policy_version": v["policy_version"], "engine_version": v["engine_version"],
        "actionable": status == P.ELIGIBLE_FOR_REVIEW, "dimensions": dims,
    }
