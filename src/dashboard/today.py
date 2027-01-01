"""Today board (K08): the one screen that answers "what, if anything, deserves my attention right now?".

Read-only and built only from what's already stored: the latest analysis per watched market (with its fail-closed
decisions), open positions and Kora's last advice on them, system health, the account reader, the calendar and the
feedback sync. Nothing is computed here that a decision depends on, and nothing here can place or change a trade.

The readiness checklist (K01-e) is opt-in (settings `readiness_checklist`): five yes/no questions per candidate,
answered from the decision's own reasons and your recent trades. It never changes a decision; it's a pause.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.governance import policy as P

ACTIONABLE = {P.ELIGIBLE_FOR_REVIEW}
WAITING = {P.WATCH, P.WAIT_FOR_CONFIRMATION}
REVENGE_WINDOW_H = 2          # a losing live trade closed this recently -> "take a breath" item


def _bucket(status: str | None) -> str:
    if status in ACTIONABLE:
        return "eligible"
    if status in WAITING:
        return "watch"
    if status in (P.NO_SETUP, None):
        return "none"
    return "blocked"


def _evidence(conn, scope: str | None, cache: dict) -> dict | None:
    if not scope:
        return None
    if scope not in cache:
        try:
            from src.governance import evidence as EV
            from src.governance import lifecycle as LC
            ev = EV.report(conn, scope)
            st = LC.state(conn, scope)
            ap = st.get("approval") or {}
            cache[scope] = {"label": ev.get("label"), "qualifies": ev.get("qualifies"), "n": ev.get("n"),
                            "state": st.get("state"), "version_id": ap.get("version_id"),
                            "approved_at": ap.get("at") or ap.get("created_at"), "approved_until": ap.get("expires_at")}
        except Exception as e:
            cache[scope] = {"label": f"evidence unavailable ({e})", "state": None}
    return cache[scope]


def readiness(rep: dict, cand: dict, last_loss: dict | None, now: datetime) -> list[dict]:
    """Five questions to answer before acting on anything. Each item: {key, label, ok (True/False/None), why}."""
    codes = {r.get("code") for r in (cand.get("decision") or {}).get("reasons") or []}
    out = []
    inv = cand.get("invalidation") or (f"close beyond {cand['stop']}" if cand.get("stop") is not None else None)
    out.append({"key": "invalidation", "label": "I know where this idea is wrong", "ok": bool(inv and cand.get("stop") is not None),
                "why": inv or "no stop or invalidation on the plan"})
    conf_ok = "CONFIRMATION_INCOMPLETE" not in codes and rep.get("bar_closed") is not False
    out.append({"key": "confirmation", "label": "The confirmation has printed", "ok": conf_ok,
                "why": "confirmed on a finished bar" if conf_ok else "confirmation isn't complete yet"})
    dist = cand.get("distance_atr")
    late = "LATE_ENTRY" in codes or (dist is not None and dist > 1.0)
    out.append({"key": "late", "label": "I'm not chasing it", "ok": not late,
                "why": f"price is {dist} ATR from the entry" if dist is not None else "distance unknown"})
    exp = codes & {"RISK_EXISTING_POSITION", "RISK_CORRELATED", "RISK_TOO_MANY_OPEN"}
    out.append({"key": "exposure", "label": "It doesn't stack on what I already hold", "ok": not exp,
                "why": "; ".join(P.R[c][1] for c in sorted(exp)) if exp else "no overlapping exposure"})
    rev = None
    if last_loss:
        try:
            age_h = (now - datetime.fromisoformat(last_loss["close_time"].replace("Z", "+00:00"))).total_seconds() / 3600
            if age_h < REVENGE_WINDOW_H:
                rev = f"a loss on {last_loss.get('symbol')} closed {int(age_h * 60)} min ago"
        except (KeyError, ValueError, TypeError):
            pass
    if "RISK_LOSS_COOLDOWN" in codes:
        rev = P.R["RISK_LOSS_COOLDOWN"][1]
    out.append({"key": "revenge", "label": "I'm not trying to win back a loss", "ok": rev is None,
                "why": rev or f"no losing trade in the last {REVENGE_WINDOW_H}h"})
    return out


def _last_live_loss(conn) -> dict | None:
    try:
        from src.store.db import get_trades
        trades = [t for t in get_trades(conn) if (t.get("pnl") or 0) < 0 and t.get("close_time")]
    except Exception:
        return None
    return max(trades, key=lambda t: t["close_time"], default=None)


def card(conn, rep: dict, cand: dict, cache: dict, settings: dict, last_loss, now: datetime) -> dict:
    d = cand.get("decision") or {}
    tf = cand.get("timeframe") or rep.get("exec_tf") or "H1"
    c = {"code": rep["code"], "name": rep.get("name") or rep["code"], "digits": rep.get("digits", 2), "cand": cand,
         "decision": d, "bucket": _bucket(d.get("status")), "tf": tf,
         "data_asof": rep.get("_created_at"), "bar_closed": rep.get("bar_closed"),
         "expires_at": d.get("expires_at"), "evidence": _evidence(conn, d.get("scope"), cache),
         "parts": (cand.get("confidence_parts") or {}).get("parts") or [],
         "chart": f"/charts/mtf?code={rep['code']}"}
    if settings.get("readiness_checklist"):
        c["readiness"] = readiness(rep, cand, last_loss, now)
    return c


def build(conn, now: datetime | None = None) -> dict:
    from src.analyst.briefing import _hm, if_then
    from src.ingest import sessions as SS
    from src.store.db import kv_get as _kvg
    hours = _kvg(conn, SS.KEY, {}) or {}
    from src.analyst.config import by_code, get_settings, watchlist_codes
    from src.dashboard import data as D
    from src.ops.health import health
    from src.store import accounts as AC
    from src.store.db import kv_get
    now = now or datetime.now(timezone.utc)
    s = get_settings(conn)
    cat = by_code()
    wl = watchlist_codes(s)
    reps = D.watched_analyses(conn)
    cache: dict = {}
    last_loss = _last_live_loss(conn)
    cards, markets = [], []
    counts = {"eligible": 0, "watch": 0, "blocked": 0, "none": 0}
    for code in wl:
        r = reps.get(code)
        meta = cat.get(code) or {}
        if not r:
            markets.append({"code": code, "name": meta.get("name", code), "missing": True, "chart": f"/charts?code={code}"})
            continue
        r = {**r, "name": meta.get("name", code)}
        for cand in r.get("candidates") or []:
            cd = card(conn, r, cand, cache, s, last_loss, now)
            cd["second"] = _second_opinion(conn, s, cand)
            counts[cd["bucket"]] += 1
            cards.append(cd)
        if not r.get("candidates"):
            counts["none"] += 1
        head = r.get("decision") or {}
        by = _hm((now + timedelta(hours=6)).astimezone())
        markets.append({"code": code, "name": meta.get("name", code), "bias": r.get("bias"), "conviction": r.get("confidence"),
                        "verdict": r.get("verdict"), "verdict_tone": r.get("verdict_tone") or "m",
                        "status": head.get("label"), "tone": head.get("tone") or "m", "asof": r.get("_created_at"),
                        "open": SS.market_open(code, meta.get("kind", ""), now, hours), "wait_for": (if_then(r, by) or "").lstrip("• ").removeprefix(f"{code}: ") or None,
                        "chart": f"/charts?code={code}&tf={r.get('exec_tf') or 'H1'}"})
    order = {"eligible": 0, "watch": 1, "blocked": 2, "none": 3}
    cards.sort(key=lambda c: (order[c["bucket"]], -(c["cand"].get("confidence") or 0)))
    # positions and Kora's last advice on each (advice only, never an action)
    pw = kv_get(conn, "position_watch", {}) or {}
    positions = []
    try:
        for p in AC.all_positions(conn):
            last = (pw.get(str(p.get("id"))) or {}).get("last") or {}
            act = (last.get("action") or "HOLD").upper()
            positions.append({**p, "pnl": (p.get("profit") or 0) + (p.get("swap") or 0), "advice": act,
                              "advice_why": (last.get("reasons") or [None])[0], "r": last.get("r"),
                              "review": act not in ("HOLD",) or not p.get("stop_loss"),
                              "chart": f"/charts?code={p.get('code') or p.get('symbol')}&tf=M15&pos=1"})
    except Exception:
        positions = []
    # calendar: high-impact events for your markets in the next 24h
    ccys = {x for c in wl for x in (cat.get(c) or {}).get("currencies", [])}
    cal_rows = []
    for e in sorted(kv_get(conn, "calendar", []) or [], key=lambda e: e.get("time", "")):
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if e.get("impact") == "High" and e.get("currency") in ccys and now <= t <= now + timedelta(hours=24):
            cal_rows.append({"time": e["time"], "currency": e["currency"], "title": e.get("title"),
                             "forecast": e.get("forecast"), "previous": e.get("previous")})
    # X1: high-impact releases in the last 3 hours, with the actual figure once Kora has seen it
    try:
        from src.ingest import releases as RL
        for e in RL.due_events(kv_get(conn, "calendar", []) or [], now):
            if e.get("impact") == "High" and e.get("currency") in ccys:
                cal_rows.insert(0, {"time": e["time"], "currency": e["currency"], "title": e.get("title"),
                                    "forecast": e.get("forecast"), "previous": e.get("previous"),
                                    "actual": RL.actual_for(conn, e), "released": True})
    except Exception:
        pass
    h = health(conn, now)
    acct = kv_get(conn, "account") or {}
    try:     # never the login number: only how old the figures are and whether it's the demo terminal
        f = AC.freshness(conn)
        fresh = {"age_s": f.get("age_s"), "reading_demo_only": f.get("reading_demo_only")}
    except Exception:
        fresh = {}
    interval = int(s.get("interval_minutes", 15))
    last_at = (h.get("scan") or {}).get("last_at")
    nxt = None
    if last_at:
        try:
            nxt = (datetime.fromisoformat(last_at) + timedelta(minutes=interval)).isoformat()
        except ValueError:
            nxt = None
    att = attention(conn, h, positions, cards, now)
    try:                          # your own guardrails (informational; src/analyst/guardrails.py)
        from src.analyst import guardrails as GR
        from src.store.db import get_trades
        reg = AC.registry(conn)
        guard = GR.status(s, get_trades(conn), kv_get(conn, "positions", []) or [],
                          acct.get("equity") if acct and not AC.is_demo(acct) else None,     # a demo balance is not your money
                          lambda a: AC.kind(reg, a) == "demo", now)
    except Exception:
        guard = None
    return {"now": now.isoformat(), "counts": counts, "cards": cards, "markets": markets, "positions": positions,
            "attention": att, "guardrails": guard,
            "review_positions": sum(1 for p in positions if p["review"]), "calendar": cal_rows[:8], "health": h,
            "account": {"mode": ("demo" if AC.is_demo(acct) else "live") if acct else None, "balance": acct.get("balance"),
                        "equity": acct.get("equity"), "currency": acct.get("currency"), "fresh": fresh,
                        "seen_at": (kv_get(conn, "account_seen") or {}).get("at")},
            "next_refresh": nxt, "interval": interval, "sync": D.sync_state(conn), "feedback_sync": h.get("feedback_sync"),
            "readiness_on": bool(s.get("readiness_checklist"))}


POSITION_RANK = {"CLOSE": 0, "NO_STOP": 1, "TAKE_PARTIAL": 2, "TIGHTEN": 3, "PROTECT": 4}


def attention(conn, h: dict, positions: list[dict], cards: list[dict], now: datetime) -> dict:
    """S7.01: the four things to read first - the most urgent position warning, any pause, how fresh prices are, and
    the first thing standing between you and an eligible setup. A day with nothing to do is a valid answer."""
    warn = None
    ranked = []
    for p in positions:
        act = "NO_STOP" if not p.get("stop_loss") and p.get("advice") in (None, "HOLD") else p.get("advice")
        if act in POSITION_RANK:
            ranked.append((POSITION_RANK[act], -abs(p.get("pnl") or 0), act, p))
    if ranked:
        ranked.sort(key=lambda x: (x[0], x[1]))
        _, _, act, p = ranked[0]
        warn = {"code": p.get("code") or p.get("symbol"), "action": act.replace("_", " ").title() if act != "NO_STOP" else "No stop",
                "why": p.get("advice_why") or ("This position has no stop loss." if act == "NO_STOP" else ""),
                "chart": p.get("chart"), "more": len(ranked) - 1}
    PZ_GLOBAL = "*"
    try:
        from src.governance import pause as PZ
        PZ_GLOBAL = PZ.GLOBAL
        pauses = [{"text": PZ.describe(x), "scope": x["scope"], "emergency": x["kind"] == "emergency"} for x in PZ.active(conn, now)]
    except Exception:
        pauses = []
    q = h.get("quotes") or {}
    fresh_s = q.get("freshest_s")
    feed = {"source": (h.get("feed") or {}).get("source"), "fallback": bool((h.get("feed") or {}).get("fallback")),
            "age_s": fresh_s, "state": "none" if fresh_s is None else ("fresh" if fresh_s <= 120 else
                                                                         "slow" if fresh_s <= 900 else "stale")}
    blocker = None
    if any(x["scope"] == PZ_GLOBAL for x in pauses):
        blocker = {"kind": "pause", "text": "New setup alerts are paused. Your position warnings still work."}
    elif h.get("state") == "down":
        blocker = {"kind": "system", "text": "Kora's scan has stopped, so nothing new is being judged."}
    elif feed["state"] in ("none", "stale"):
        blocker = {"kind": "feed", "text": "Prices aren't fresh, so no setup can be eligible until the feed is back."}
    elif feed["fallback"]:
        blocker = {"kind": "feed", "text": "MT5 is down and prices come from the fallback feed: setups are watch only."}
    elif not any(c["bucket"] == "eligible" for c in cards):
        for c in cards:
            rs = [r for r in (c["decision"].get("reasons") or []) if r.get("message")]
            if rs:
                blocker = {"kind": "gate", "code": c["code"], "setup": c["cand"].get("setup_name") or c["cand"].get("setup"),
                           "text": rs[0]["message"], "chart": c["chart"]}
                break
        if blocker is None:
            blocker = {"kind": "none", "text": "No setup today. That's a valid outcome: waiting is a position."}
    return {"position": warn, "pauses": pauses, "feed": feed, "blocker": blocker}


def _second_opinion(conn, settings: dict, cand: dict) -> dict | None:
    """Atlas's review of this setup, shown on the card only in veto mode (in shadow it lives on the Agents page)."""
    from src.agents import ledger as AL
    from src.agents import orchestrator as OR
    if OR.cfg(settings).get("mode") != "veto":
        return None
    try:
        rv = AL.review_for(conn, (cand.get("decision") or {}).get("signal_id"))
    except Exception:
        return None
    if not rv:
        return {"none": True}
    return {"available": bool(rv.get("atlas_available")), "rows": (rv.get("agreement") or {}).get("rows") or [],
            "verdict": (rv.get("atlas") or {}).get("verdict"), "reasons": (rv.get("consolidated") or {}).get("reasons") or [],
            "vetoed": bool(rv.get("would_veto"))}
