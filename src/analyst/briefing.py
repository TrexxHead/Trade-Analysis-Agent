"""Kora's scheduled briefs: plain text, sent to every configured channel
(Telegram, ntfy, email, webhook) at your PC's local time - morning and
afternoon (default 07:00 and 13:00), a night brief at the evening slot
(20:00) Monday to Friday, the weekly recap on Saturday night, and nothing on
your rest day (Sunday).

    python scripts/send_brief.py        # send one now
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

from src.analyst.config import by_code, get_settings, watchlist_codes
from src.store.db import get_trades, kv_get, kv_set, latest_analyses, list_plans


def _money(v):
    return "—" if v is None else (f"${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}")


def _signed(v):
    return "—" if v is None else (f"+${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}")


HEAT_CAP_PCT = 6.0


def _session_open(kind: str, now_utc: datetime) -> bool:
    """Gold/silver/FX liquidity is concentrated in London + New York (07-17 UTC, weekdays)."""
    if kind not in ("Metals", "Forex"):
        return True
    return now_utc.weekday() < 5 and 7 <= now_utc.hour < 17


def focus_ranking(reps: dict, wl: list, cat: dict, now_utc: datetime) -> list[tuple[float, dict, list[str]]]:
    out = []
    for code in wl:
        r = reps.get(code)
        if not r:
            continue
        score, why = float(r.get("opportunity") or 0), []
        best = r["candidates"][0] if r.get("candidates") else None
        if best and best["confidence"] >= 55:
            score += 10
            why.append(f"{best['grade']}-grade {best['setup_name'].lower()} live")
        if best and (best.get("sizing") or {}).get("tradable") is False:
            score -= 15
            why.append("not tradable at your size")
        if not _session_open((cat.get(code) or {}).get("kind", ""), now_utc):
            score -= 15
            why.append("outside London/NY liquidity")
        if (r.get("fundamentals") or {}).get("event_risk"):
            score -= 10
            why.append("red-folder news soon")
        if r["regime"]["primary"] == "Trending":
            score += 5
            why.append("trending")
        out.append((score, r, why))
    return sorted(out, key=lambda x: -x[0])


def _entry_lines(r: dict, c: dict, d: int) -> list[str]:
    sz = c.get("sizing") or {}
    lines = [f"  {c['direction'].upper()} {c['setup_name']} — rated {c.get('rating', c['confidence'] / 10)}/10 ({c['grade']}-grade, score {c['confidence']})",
             f"  Entry {c['entry']:,.{d}f} ({c['entry_type']}) · SL {c['stop']:,.{d}f} · TP1 {c['tp1']:,.{d}f} ({c['rr1']}R) · TP2 {c['tp2']:,.{d}f}"]
    if sz.get("lots") is not None:
        line = f"  Size: {sz['lots']:g} lots risks {_money(sz['risk_usd'])} ({sz['risk_pct']:.1f}%) to make {_money(sz['reward_usd'])} at TP1"
        if sz.get("margin"):
            line += f", margin {_money(sz['margin'])}"
        lines.append(line)
    if sz.get("reason"):
        lines.append(f"  {'⛔' if sz.get('tradable') is False else '⚠'} {sz['reason']}")
    if c.get("exit_rule"):
        lines.append(f"  Exit plan: {c['exit_rule']}")
    why = "; ".join(c["confluence"][:2])
    lines.append(f"  Why: {why}")
    if c["against"]:
        lines.append(f"  Watch out: {c['against'][0]}")
    return lines


def _approaches(entries: list[tuple[dict, dict]], corr: dict, equity: float | None, free_margin: float | None,
                specs: dict, risk_pct: float, max_risk_pct: float) -> list[str]:
    from src.analyst.sizing import size_plan
    tradable = [(r, c) for r, c in entries if (c.get("sizing") or {}).get("tradable") and c.get("rating", 0) >= 5.5]
    if not tradable:
        return ["• Stand aside: nothing rated 5.5+ that your account can size within your risk limits. "
                "Waiting is a position; Kora keeps watching and will alert you."]

    def plan(sel, rp):
        tot_r = tot_m = 0.0
        parts = []
        for r, c in sel:
            sz = size_plan(c, specs.get(r["code"]), equity, rp, free_margin, (c["sizing"].get("margin") or 0) / c["sizing"]["lots"]
                           if c["sizing"].get("lots") and c["sizing"].get("margin") else None, max_risk_pct)
            if not sz.get("lots"):
                continue
            tot_r += sz["risk_usd"]
            tot_m += sz.get("margin") or 0
            parts.append(f"{r['code']} {c['direction']} {sz['lots']:g} lots")
        pct = tot_r / equity * 100 if equity else 0
        return f"{', '.join(parts)} → risk {_money(tot_r)} ({pct:.1f}%){f', margin {_money(tot_m)}' if tot_m else ''}"

    def uncorrelated(sel):
        picked = []
        for r, c in sel:
            ok = True
            for r2, c2 in picked:
                v = ((corr.get("matrix") or {}).get(r["code"]) or {}).get(r2["code"])
                same = c["direction"] == c2["direction"]
                if v is not None and ((v >= 0.6 and same) or (v <= -0.6 and not same)):
                    ok = False
            if ok:
                picked.append((r, c))
        return picked

    out = [f"• Conservative: only the best entry at half risk: {plan(tradable[:1], risk_pct / 2)}"]
    bal = uncorrelated(tradable)[:2]
    if len(bal) > 1:
        out.append(f"• Balanced: the top two uncorrelated entries at {risk_pct:g}% each: {plan(bal, risk_pct)}")
    active, used = [], 0.0
    for rc in uncorrelated(tradable):
        if used + risk_pct <= HEAT_CAP_PCT:
            active.append(rc)
            used += risk_pct
    if len(active) > len(bal):
        out.append(f"• Active: every independent entry rated 5.5+ within the {HEAT_CAP_PCT:g}% heat cap: {plan(active, risk_pct)}")
    return out


def _f(v, d):
    return f"{v:,.{d}f}"


def _setup_block(r: dict, c: dict, settings: dict, prof: dict, free_margin, first: bool) -> list[str]:
    """One setup, compact: header, levels, size, the call, why/against."""
    from src.analyst import style as SY
    d = r.get("digits", 2)
    min_rr, appetite = settings.get("min_rr", 2.0), settings.get("appetite", "bold")
    sty = SY.style_of(c)
    side = "BUY" if c["direction"] in ("long", "buy") else "SELL"
    weak = any(l.get("id") == "sym_worst" and l.get("symbol") in ((by_code().get(r["code"]) or {}).get("symbol"), r["code"])
               for l in prof.get("leaks", []))
    out = [f"{'🎯' if first else '▫️'} {r['code']} {side} · {sty} ({c['timeframe']}) · {c['grade']}-grade · score {c['confidence']} · {c.get('rating', round(c['confidence'] / 10, 1))}/10",
           f"   {c['setup_name']} · hold {SY.HOLD[sty]}",
           f"   Entry {_f(c['entry'], d)} {c['entry_type']} · SL {_f(c['stop'], d)}",
           f"   TP1 {_f(c['tp1'], d)} ({c['rr1']}R) · TP2 {_f(c['tp2'], d)} ({c['rr2']}R)"
           + ("" if SY.best_rr(c) >= min_rr else f" · {min_rr:g}R {_f(SY.rr_target(c, min_rr), d)}")]
    sz = c.get("sizing") or {}
    if sz.get("lots") is not None:
        room = ""
        if sz.get("tradable") and sz.get("risk_pct"):
            by_heat = int(HEAT_CAP_PCT // max(sz["risk_pct"], 1e-9))
            by_margin = int((free_margin or 0) * 0.5 // sz["margin"]) if sz.get("margin") else by_heat
            room = f" · room for {max(min(by_heat, by_margin), 0)}"
        out.append(f"   Size {sz['lots']:g} lots · risk {_money(sz['risk_usd'])} ({sz['risk_pct']:.1f}%) · TP1 pays {_money(sz['reward_usd'])}{room}")
    if sz.get("reason"):
        out.append(f"   {'⛔' if sz.get('tradable') is False else '⚠'} {sz['reason']}")
    out.append(f"   Kora's call: {SY.call(c, min_rr, appetite, weak)}")
    out.append(f"   Why: {'; '.join(c['confluence'][:2])}")
    if c.get("against"):
        out.append(f"   Against: {c['against'][0]}")
    if c.get("exit_rule"):
        out.append(f"   Exit: {c['exit_rule']}")
    ev = (r.get("fundamentals") or {}).get("event_risk")
    if ev:
        out.append(f"   ⚠ {ev['text']}")
    return out


def _corr_lines(entries, corr) -> list[str]:
    out = []
    for i, (r1, c1) in enumerate(entries):
        for r2, c2 in entries[i + 1:]:
            v = ((corr.get("matrix") or {}).get(r1["code"]) or {}).get(r2["code"])
            same = c1["direction"] == c2["direction"]
            if v is None:
                continue
            if (v >= 0.6 and same) or (v <= -0.6 and not same):
                out.append(f"• {r1['code']} + {r2['code']}: correlated ({v:+.2f}), effectively one bet. Take the better one or halve both.")
            elif abs(v) >= 0.3:
                out.append(f"• {r1['code']} + {r2['code']}: partly related ({v:+.2f}), fine together at reduced size.")
    if any(r["code"].startswith(("BOOM", "CRASH")) for r, _ in entries):
        out.append("• Boom/Crash: longs on Boom and shorts on Crash ride the spikes; the other side can gap through a stop.")
    return out


# ---------------------------------------------------------------------------
# The briefs
#
#   Mon-Sat  07:00  Morning brief    - what to take today, live first, then demo
#   Mon-Sat  13:00  Afternoon brief  - same, for the London/NY overlap
#   Mon-Fri  20:00  Night brief      - the day in 3 lines, orders for overnight/tomorrow
#   Sat      20:00  Weekly recap     - the week's numbers and the data to plan next week
#   Sunday          nothing (rest and planning day; `rest_days` in settings)
#
# Daily briefs are about action: setups with every detail you need to place
# (or skip) the order. Strategy research, habits and Kora's own progress move
# to the weekly recap, and only appear there when something changed.
# ---------------------------------------------------------------------------
TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
SESSIONS_UTC = [("Asia", 0, 7), ("London", 7, 16), ("New York", 12, 21)]
MAX_LIVE, MAX_DEMO, MAX_WATCH = 3, 4, 6


def rest_day(conn, now: datetime) -> bool:
    return now.weekday() in set(get_settings(conn).get("rest_days", [6]) or [])


def market_open(kind: str, now_utc: datetime) -> bool:
    """Synthetics and crypto trade 24/7; FX, metals and indices close Friday 21:00 to Sunday 22:00 UTC."""
    if kind in ("Synthetics", "Crypto", "Custom"):
        return True
    wd, h = now_utc.weekday(), now_utc.hour
    return not (wd == 5 or (wd == 6 and h < 22) or (wd == 4 and h >= 21))


def kind_for(now: datetime) -> str:
    if now.hour < 12:
        return "morning"
    if now.hour < 18:
        return "afternoon"
    return "weekly" if now.weekday() == 5 else "night"


def _side(c: dict) -> str:
    return "BUY" if c["direction"] in ("long", "buy") else "SELL"


def _hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _session_line(now: datetime) -> str:
    u = now.astimezone(timezone.utc)
    if not market_open("Forex", u):
        return "FX, gold & silver closed for the weekend · synthetics (V75, Boom, Crash) trade 24/7"
    open_now = [n for n, a, b in SESSIONS_UTC if a <= u.hour < b]
    parts = []
    for n, a, b in SESSIONS_UTC:
        if n in open_now:
            parts.append(f"{n} open until {_hm(u.replace(hour=b % 24, minute=0).astimezone(now.tzinfo))}")
        elif u.hour < a:
            parts.append(f"{n} opens {_hm(u.replace(hour=a, minute=0).astimezone(now.tzinfo))}")
    return " · ".join(parts) or "Between sessions: thin liquidity until Asia opens"


def _valid_until(c: dict, now: datetime) -> str:
    from src.analyst.calibration import LIMIT_FILL_BARS
    if c.get("entry_type") == "limit":
        t = now + timedelta(minutes=TF_MIN.get(c.get("timeframe") or "H1", 60) * LIMIT_FILL_BARS)
        return f"cancel the limit if unfilled by {t.strftime('%a %H:%M') if t.date() != now.date() else _hm(t)}"
    return "market entry - only while price is still near the entry; skip if it has run more than ⅓ of the stop away"


def _news_within(r: dict, conn, now_utc: datetime, hours: float) -> str | None:
    cat = by_code()
    ccys = set((cat.get(r["code"]) or {}).get("currencies", []))
    for e in kv_get(conn, "calendar", []) or []:
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if e.get("impact") == "High" and e.get("currency") in ccys and timedelta(0) <= t - now_utc <= timedelta(hours=hours):
            return f"{e['currency']} {e['title']} at {_hm(t.astimezone())} - be flat or have the stop in place before it"
    return None


def _evidence(conn, r: dict, c: dict) -> str:
    from src.analyst import playbook as PB
    bits = []
    f = PB.forward(conn, PB.setup_key(c), r["code"])
    if f.get("n"):
        bits.append(f"forward {f['n']} plans {f['avg_r']:+.2f}R")
    cal = c.get("calibration") or {}
    if cal.get("n"):
        bits.append(f"history {cal.get('hit_rate')}% to TP1 over {cal['n']}, {cal.get('expectancy', 0):+.2f}R")
    return " · ".join(bits) or "no record yet"


def _live_block(conn, r: dict, c: dict, settings: dict, prof: dict, now: datetime, first: bool, news_h: float) -> list[str]:
    """Everything needed to place (or skip) the order."""
    from src.analyst import style as SY
    d = r.get("digits", 2)
    min_rr, appetite = settings.get("min_rr", 2.0), settings.get("appetite", "bold")
    weak = any(l.get("id") == "sym_worst" and l.get("symbol") in ((by_code().get(r["code"]) or {}).get("symbol"), r["code"])
               for l in prof.get("leaks", []))
    sz, pr = c.get("sizing") or {}, c.get("precision") or {}
    out = [f"{'🎯' if first else '▫️'} {r['code']} {_side(c)} · {c['setup_name']} ({c.get('timeframe', 'H1')}) · "
           f"{c['grade']}-grade · score {c['confidence']} · {c.get('rating', round(c['confidence'] / 10, 1))}/10"]
    if c.get("fit") == "precision" and pr.get("possible"):
        out += [f"   Zone {_f(c['entry'], d)} · precision stop ≤ {_f(pr['stop'], d)} ({pr['tf']} confirmation)",
                f"   TP1 {_f(c['tp1'], d)} (~{pr['rr1']}R) · TP2 {_f(c['tp2'], d)}" + (f" (~{pr['rr2']}R)" if pr.get("rr2") else ""),
                f"   Size {pr['lots']:g} lot · risk ${pr['risk_usd']:,.2f} ({pr['risk_pct']:.1f}%)",
                f"   How: {pr['text'].split(': ', 1)[-1].split(' No confirmation')[0]}"]
    else:
        out += [f"   Entry {_f(c['entry'], d)} {c['entry_type']} · SL {_f(c['stop'], d)}",
                f"   TP1 {_f(c['tp1'], d)} ({c['rr1']}R) · TP2 {_f(c['tp2'], d)} ({c['rr2']}R)"
                + ("" if SY.best_rr(c) >= min_rr else f" · {min_rr:g}R at {_f(SY.rr_target(c, min_rr), d)}")]
        if sz.get("lots") is not None:
            out.append(f"   Size {sz['lots']:g} lots · risk {_money(sz['risk_usd'])} ({sz['risk_pct']:.1f}%) · TP1 pays {_money(sz['reward_usd'])}")
        if sz.get("reason") and sz.get("tradable") is not False:
            out.append(f"   ⚠ {sz['reason']}")
    sp = _spread(conn, r, c, now)
    if sp:
        out.append(f"   {sp}")
    if c.get("trigger"):
        out.append(f"   Trigger: {c['trigger']}")
    out.append(f"   Valid: {_valid_until(c, now)}")
    if c.get("invalidation"):
        out.append(f"   Cancel if: {c['invalidation']}")
    out.append(f"   Why: {'; '.join(c['confluence'][:2])}")
    if c.get("against"):
        out.append(f"   Against: {c['against'][0]}")
    if c.get("exit_rule"):
        out.append(f"   Manage: {c['exit_rule']}")
    news = _news_within(r, conn, now.astimezone(timezone.utc), news_h)
    if news:
        out.append(f"   📰 {news}")
    out.append(f"   Evidence: {_evidence(conn, r, c)}")
    out.append(f"   Kora's call: {SY.call(c, min_rr, appetite, weak)}")
    return out


def _spread(conn, r: dict, c: dict, now: datetime) -> str | None:
    """Spread now and at the hour this order is likely to fill, against the stop actually used."""
    from src.analyst import spreads as SP
    pr = c.get("precision") or {}
    cc = {**c, "stop": pr["stop"]} if c.get("fit") == "precision" and pr.get("possible") else c
    try:
        return SP.line(conn, r["code"], cc, now.astimezone(timezone.utc).hour, r.get("digits", 2))
    except Exception:
        return None


def _demo_line(conn, r: dict, c: dict, why: str, now: datetime | None = None) -> list[str]:
    d = r.get("digits", 2)
    out = [f"• {r['code']} {_side(c)} · {c['setup_name']} ({c.get('timeframe', 'H1')}, score {c['confidence']})",
           f"   Entry {_f(c['entry'], d)} {c['entry_type']} · SL {_f(c['stop'], d)} · TP1 {_f(c['tp1'], d)} ({c['rr1']}R)"]
    sp = _spread(conn, r, c, now or datetime.now(timezone.utc))
    if sp:
        out.append(f"   {sp}")
    return out + [f"   Why demo: {why}"]


def _nothing_eligible(conn) -> list[str]:
    from src.governance import policy as GP
    n = 0
    try:
        n = conn.execute("SELECT COUNT(DISTINCT scope) FROM gov_lifecycle_events WHERE to_state = 'APPROVED'").fetchone()[0]
    except Exception:
        pass
    if not n:
        return ["Nothing is eligible: no setup is approved yet. Under policy " + GP.POLICY_VERSION + " approval needs a "
                "qualified forward record on the cost-aware simulator and your OK (Governance page). A quiet day is a valid day."]
    return ["Nothing is eligible right now: no approved setup passed every check this scan. Waiting is a position."]


def _why_not(d: dict) -> str:
    """One plain line from a decision: why this isn't eligible for review (policy P1)."""
    codes = [r["code"] for r in d.get("reasons") or []]
    if "EXCEPTION_WATCH_ONLY" in codes:
        return "your experimental exception - watch / demo only, not approved"
    if any(c in codes for c in ("SIZE_MIN_LOT_EXCEEDS_CAP", "MARGIN_INSUFFICIENT")):
        return "your live account can't size it within your cap - demo only (never size up to fit)"
    if "SCOPE_NOT_APPROVED" in codes:
        return "not approved - shadow tracking; a demo fill adds real execution data"
    first = next((r for r in d.get("reasons") or [] if r["status"] == d.get("status")), None)
    return (first or {}).get("message", d.get("label", "not eligible")).rstrip(".")


def _classify(conn, reps: dict, wl: list, now_utc: datetime):
    """Split today's setups by their policy decision: ELIGIBLE FOR REVIEW (live account), watch / demo
    (not approved, or blocked by a gate that a demo fill doesn't care about), and the rest. The decision
    is the one the service attached at scan time - the same one Telegram alerts and the hub show."""
    from src.governance import gate as GATE
    from src.governance import policy as GP
    cat = by_code()
    ranked = focus_ranking(reps, wl, cat, now_utc)
    from src.ingest import sessions as SS
    hours = kv_get(conn, SS.KEY, {}) or {}
    closed = {r["code"] for _, r, _ in ranked
              if not SS.market_open(r["code"], (cat.get(r["code"]) or {}).get("kind", ""), now_utc, hours)}
    allc = [(r, c) for _, r, _ in ranked for c in (r.get("candidates") or [])[:3]
            if c["confidence"] >= 45 and r["code"] not in closed]
    env = None
    live, demo, seen = [], [], set()
    for r, c in sorted(allc, key=lambda rc: (rc[1].get("fit") == "precision", -rc[1].get("rating", 0))):
        key = (r["code"], c["direction"])
        if key in seen:
            continue
        if not c.get("decision"):
            env = env or GATE.Env.load(conn)
        d = GATE.decision_for_candidate(conn, r, c, env)
        if d.get("actionable"):
            live.append((r, c))
            seen.add(key)
        elif d.get("status") in (GP.WATCH, GP.WAIT_FOR_CONFIRMATION, GP.NOT_ELIGIBLE) and c["confidence"] >= 50 \
                and not set(d.get("blockers") or []) & {"SCOPE_OFF", "SCOPE_QUARANTINED", "SCOPE_RETIRED", "MARKET_CLOSED",
                                                        "PRICE_THROUGH_STOP", "GEOMETRY_INVALID", "KILL_SWITCH"}:
            demo.append((r, c, _why_not(d)))
            seen.add(key)
    # Kora-made strategies firing now (never approved by being Kora-made)
    from src.analyst import playbook as PB
    from src.analyst import strategy_watch as SW
    pstore = kv_get(conn, PB.KEY, {}) or {}
    for e in (kv_get(conn, SW.STATE, {}) or {}).values():
        sig = e.get("signal")
        if not sig or not str(e.get("strategy", "")).startswith("kora_") or e["code"] in closed:
            continue
        st = PB.status(conn, f"my:{e['strategy']}", e["code"], pstore)
        if st == "off" or (e["code"], sig["direction"]) in seen:
            continue
        r = reps.get(e["code"]) or {"code": e["code"], "digits": 5 if (sig.get("entry") or 0) < 10 else 2}
        c = {"direction": sig["direction"], "setup_name": f"{e['name']} (Kora-made)", "timeframe": e.get("tf"),
             "confidence": sig.get("confidence") or 50, "entry_type": "market", "entry": sig["entry"], "stop": sig["stop"],
             "tp1": sig.get("tp1") or sig["entry"], "rr1": round(abs((sig.get("tp1") or sig["entry"]) - sig["entry"]) /
                                                                   (abs(sig["entry"] - sig["stop"]) or 1), 1)}
        demo.append((r, c, "a strategy I invented and passed on a historical holdout; it's in shadow forward-testing, not approved"))
        seen.add((e["code"], sig["direction"]))
    return ranked, live[:MAX_LIVE], demo[:MAX_DEMO]


def next_brief_at(conn, now: datetime) -> datetime | None:
    """When the next brief goes out (any slot, skipping rest days)."""
    st = get_settings(conn)
    times = list((st.get("brief") or {}).get("times") or [])
    if (st.get("evening") or {}).get("enabled", True):
        times.append((st.get("evening") or {}).get("time", "20:00"))
    rest = set(st.get("rest_days", [6]) or [])
    for day in range(8):
        dd = now + timedelta(days=day)
        if dd.weekday() in rest:
            continue
        slots = []
        for t in times:
            try:
                hh, mm = (int(x) for x in str(t).split(":"))
            except ValueError:
                continue
            slot = dd.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if slot > now + timedelta(minutes=10):
                slots.append(slot)
        if slots:
            return min(slots)
    return None


def _by_label(t: datetime | None, now: datetime) -> str:
    if not t:
        return "the next brief"
    if t.date() == now.date():
        return _hm(t)
    return ("tomorrow " if t.date() == (now + timedelta(days=1)).date() else t.strftime("%a ")) + _hm(t)


def _a(tf: str) -> str:
    """'an H1', 'an M15', 'a D1'."""
    return ("an " if tf[:1] in "HMS" else "a ") + tf


def if_then(r: dict, by: str) -> str | None:
    """One conditional line per market: what price has to do, by when, and what that sets up."""
    d, tf, code = r.get("digits", 2), r.get("exec_tf", "H1"), r["code"]
    lv = r.get("key_levels") or []
    above = sorted((x for x in lv if x["distance_atr"] > 0), key=lambda x: x["distance_atr"])
    below = sorted((x for x in lv if x["distance_atr"] < 0), key=lambda x: -x["distance_atr"])
    best = next((c for c in r.get("candidates") or [] if 45 <= c["confidence"] < 55), None)

    def L(x):
        return f"{_f(x['price'], d)} ({x['tf']} {x['kind']}, {abs(x['distance_atr']):.1f} ATR)"
    if best:
        trig = (best.get("trigger") or "the trigger prints").rstrip(".")
        return (f"• {code}: if price reaches {_f(best['entry'], d)} and {trig[0].lower() + trig[1:]} by {by} → "
                f"{best['setup_name']} {_side(best)} becomes a setup (score now {best['confidence']}). "
                f"{_a(tf)[0].upper() + _a(tf)[1:]} close beyond {_f(best['stop'], d)} kills it.")
    bias = r.get("bias", "Neutral")
    if bias == "Bullish" and below:
        tgt = f" toward {_f(above[0]['price'], d)}" if above else ""
        nxt = f" toward {_f(below[1]['price'], d)}" if len(below) > 1 else ""
        return (f"• {code}: if it dips into {L(below[0])} and prints {_a(tf)} rejection by {by} → pullback BUY{tgt}. "
                f"{_a(tf)[0].upper() + _a(tf)[1:]} close below it flips the idea to a sell{nxt}.")
    if bias == "Bearish" and above:
        tgt = f" toward {_f(below[0]['price'], d)}" if below else ""
        nxt = f" toward {_f(above[1]['price'], d)}" if len(above) > 1 else ""
        return (f"• {code}: if it rallies into {L(above[0])} and prints {_a(tf)} rejection by {by} → rally SELL{tgt}. "
                f"{_a(tf)[0].upper() + _a(tf)[1:]} close above it flips the idea to a buy{nxt}.")
    if above and below:
        return (f"• {code}: range {_f(below[0]['price'], d)}–{_f(above[0]['price'], d)}. {_a(tf)[0].upper() + _a(tf)[1:]} close outside either edge "
                f"by {by} sets the direction (enter on the retest); inside it, fade the edges or wait.")
    one = (above or below or [None])[0]
    if one:
        side = "above" if one in above else "below"
        return (f"• {code}: if it closes {_a(tf)} candle {side} {L(one)} by {by} → breakout, look for the retest "
                f"{'BUY' if side == 'above' else 'SELL'}; a rejection there is the fade.")
    return None


def _watch_lines(ranked, live_codes: set, demo_codes: set, now_utc: datetime | None = None,
                 by: str = "the next brief", hours: dict | None = None) -> tuple[list[str], list[str]]:
    from src.ingest import sessions as SS
    near, quiet = [], []
    cat = by_code()
    for _, r, why in ranked:
        if r["code"] in live_codes or r["code"] in demo_codes:
            continue
        if now_utc and not SS.market_open(r["code"], (cat.get(r["code"]) or {}).get("kind", ""), now_utc, hours):
            quiet.append(f"{r['code']} (closed)")
            continue
        line = if_then(r, by)
        (near.append(line) if line else quiet.append(r["code"]))
    return near[:MAX_WATCH], quiet


def _positions_lines(conn) -> list[str]:
    from src.store import accounts as AC
    st_all = kv_get(conn, "position_watch", {}) or {}
    out = []
    for p in AC.all_positions(conn):
        last = (st_all.get(str(p.get("id"))) or {}).get("last") or {}
        pl = (p.get("profit") or 0) + (p.get("swap") or 0)
        tag = " (demo)" if p.get("acct_kind") == "demo" else ""
        out.append(f"• {p.get('code') or p.get('symbol')} {p.get('direction', '').upper()} {p.get('volume')}{tag} · {_signed(pl)}"
                   + (f" · {last['r']:+.1f}R" if last.get("r") is not None else "")
                   + f" · next: {last.get('action', 'HOLD').title()}"
                   + (f" - {last['reasons'][0]}" if last.get("reasons") else "")
                   + ("" if p.get("stop_loss") else " · ⛔ NO STOP"))
    return out


def _news_lines(conn, wl: list, start: datetime, end: datetime) -> list[str]:
    cat = by_code()
    ccys = {x for c in wl for x in (cat.get(c) or {}).get("currencies", [])}
    out = []
    for e in sorted(kv_get(conn, "calendar", []) or [], key=lambda e: e.get("time", "")):
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if e.get("impact") == "High" and e.get("currency") in ccys and start <= t <= end:
            lt = t.astimezone(start.tzinfo)
            day = "" if lt.date() == start.date() else lt.strftime("%a ")
            out.append(f"• {day}{_hm(lt)} {e['currency']} {e['title']} (fcst {e.get('forecast') or '—'}, prev {e.get('previous') or '—'})")
    return out


def _gold_zone(conn, wl: list) -> str | None:
    if "XAUUSD" not in wl:
        return None
    try:
        from src.analyst import smc
        from src.analyst import strategy_fixes as F
        from src.store import candles as CS
        src = (kv_get(conn, "heartbeat") or {}).get("source") or "deriv"
        c = CS.load(src, "XAUUSD", "M15", 200)
        z = smc.zone_today(c[:-1], F.GOLD_DAILY["params"]) if len(c) > 40 else None
        return (z or {}).get("text")
    except Exception:
        return None


def _header(conn, now: datetime, title: str, icon: str, settings: dict, reps: dict) -> list[str]:
    from src.analyst import small_account as SA
    acct = kv_get(conn, "account", {}) or {}
    positions = kv_get(conn, "positions", []) or []
    equity = acct.get("equity")
    risk_pct, max_risk = settings.get("risk_pct", 1.0), settings.get("max_risk_pct", 3.0)
    lines = [f"{icon} KORA · {title}", f"{now.strftime('%A')} {now.day} {now.strftime('%B %Y')} · {_hm(now)}",
             f"🕒 {_session_line(now)}"]
    if acct.get("login"):
        open_pl = sum(p.get("profit", 0) + p.get("swap", 0) for p in positions)
        lines.append(f"💼 Live {_money(equity)} · {len(positions)} open ({_signed(open_pl)}) · "
                     f"{risk_pct:g}% = {_money(equity * risk_pct / 100 if equity else None)} a trade (ceiling {max_risk:g}%)")
        lad = SA.ladder(reps, kv_get(conn, "symbol_specs", {}) or {}, equity, max_risk)
        ll = SA.ladder_line(lad)
        if ll:
            lines.append(ll)
    else:
        lines.append("💼 No MT5 account connected - setups are rated but not sized.")
    from src.store import accounts as AC
    for x in AC.extras(conn, max_age_h=24):
        a = x.get("account") or {}
        lines.append(f"🧪 Demo {_money(a.get('equity'))} · {len(x['positions'])} open ({_signed(x['open_pl'])})")
    return lines


def build(conn, now: datetime | None = None, kind: str | None = None, save: bool = False) -> str:
    """Morning / afternoon / night brief, or the weekly recap (Saturday night). `save` records the
    weekly snapshot the next recap diffs against - only the brief that is actually sent should."""
    return compose(conn, now, kind, save)[0]


def _item(r: dict, c: dict, account: str) -> dict:
    pr = c.get("precision") or {}
    stop = pr["stop"] if account == "live" and c.get("fit") == "precision" and pr.get("possible") else c["stop"]
    return {"code": r["code"], "direction": "long" if c["direction"] in ("long", "buy") else "short", "entry": c["entry"],
            "stop": stop, "tp1": c["tp1"], "entry_type": c.get("entry_type", "limit"), "setup": c.get("setup"),
            "setup_name": c.get("setup_name"), "tf": c.get("timeframe", "H1"), "account": account}


def compose(conn, now: datetime | None = None, kind: str | None = None, save: bool = False) -> tuple[str, list[dict]]:
    """(text, suggestions) - the suggestions are what the one-tap follow-through buttons log against."""
    now = now or datetime.now().astimezone()
    kind = kind or kind_for(now)
    if kind == "weekly":
        return build_weekly(conn, now, save), []
    from src.analyst import growth
    from src.analyst import small_account as SA
    now_utc = now.astimezone(timezone.utc)
    settings = get_settings(conn)
    wl = watchlist_codes(settings)
    reps = latest_analyses(conn)
    corr = kv_get(conn, "correlations", {}) or {}
    trades = get_trades(conn)
    prof = growth.profile(conn, trades)
    title, icon = {"morning": ("Morning brief", "☀️"), "afternoon": ("Afternoon brief", "🌤"),
                   "night": ("Night brief", "🌙")}[kind]
    lines = _header(conn, now, title, icon, settings, reps)
    acct = kv_get(conn, "account", {}) or {}

    if kind == "night":
        lines += ["", "📊 TODAY"] + _today_lines(conn, now, trades)
        mv = moves_lines(conn, wl, now)
        if mv:
            lines += ["", "🧭 WHERE TODAY'S MOVES CAME FROM"] + mv

    ranked, live, demo = _classify(conn, reps, wl, now_utc)
    items = [_item(r, c, "live") for r, c in live] + [_item(r, c, "demo") for r, c, _ in demo]
    news_h = 16 if kind == "night" else 8
    lines += ["", "⚡ ELIGIBLE FOR REVIEW · live account" + (" · tonight & tomorrow" if kind == "night" else "")
              + " (your call - not an instruction)"]
    if live:
        for i, (r, c) in enumerate(live):
            if i:
                lines.append("")
            lines += _live_block(conn, r, c, settings, prof, now, i == 0, news_h)
        if len(live) > 1:
            lines += _corr_lines(live, corr)
            tot = sum(((c.get("precision") or {}).get("risk_pct") if c.get("fit") == "precision" else (c.get("sizing") or {}).get("risk_pct")) or 0
                      for _, c in live)
            lines.append(f"• All of them = {tot:.1f}% risk (cap {HEAT_CAP_PCT:g}%)." + (" Over the cap - take the top one or two." if tot > HEAT_CAP_PCT else ""))
    else:
        lines += _nothing_eligible(conn)

    if demo:
        lines += ["", "🧪 WATCH · demo / paper only (not eligible for your live account)"]
        for r, c, why in demo:
            lines += _demo_line(conn, r, c, why, now)

    by = _by_label(next_brief_at(conn, now), now)
    from src.ingest import sessions as SS
    near, quiet = _watch_lines(ranked, {r["code"] for r, _ in live}, {r["code"] for r, _, _ in demo}, now_utc, by,
                               kv_get(conn, SS.KEY, {}) or {})
    if near or quiet:
        lines += ["", f"⏳ WATCH · if price does this by {by}"] + near
        if quiet:
            lines.append(f"• Quiet: {', '.join(quiet)}")
    missing = [c for c in wl if c not in reps]
    if missing:
        lines.append(f"• Not analysed yet: {', '.join(missing)} (is the Kora service running?)")

    if kind == "morning":
        z = _gold_zone(conn, wl)
        if z:
            lines += ["", "🥇 GOLD · 5 AM zone", z]

    pos = _positions_lines(conn)
    if pos:
        lines += ["", "📍 OPEN POSITIONS" + (" · overnight" if kind == "night" else "")] + pos
        if kind == "night":
            lines.append("• Overnight: stops in place, no new risk into thin Asia liquidity unless it's a set-and-forget limit above.")

    end = (now + timedelta(days=1)).replace(hour=17, minute=0) if kind == "night" else now + timedelta(hours=news_h)
    news = _news_lines(conn, wl, now_utc, end.astimezone(timezone.utc))
    lines += ["", "📰 NEWS · " + ("tomorrow" if kind == "night" else f"until {_hm(end)}")] + (news or ["• Nothing high-impact for your instruments"])

    if kind == "morning" and acct.get("equity"):
        ra = SA.risk_advice(trades, acct.get("equity"), settings.get("risk_pct", 1.0))
        if ra["action"] != "hold":
            lines += ["", f"⚖️ RISK · {ra['text']}"]
    if kind == "night":
        from src.analyst import playbook as PB
        n = len(PB.suggestions(conn))
        if n:
            lines += ["", f"📋 {n} playbook change{'s' if n != 1 else ''} waiting for your OK (Playbook page)."]
    if items:
        lines += ["", "👆 Took one? Tap live / demo / skip under this brief - I'll learn which of my calls you trust."]
    if os.environ.get("DASHBOARD_PUBLIC_URL"):
        lines += ["", os.environ["DASHBOARD_PUBLIC_URL"]]
    lines += ["", "Analysis only — your decision, your execution."]
    return "\n".join(lines), items


def send(conn, kind: str | None = None, now: datetime | None = None, photo=None, save: bool = False) -> tuple[bool, str]:
    """Build, send to every channel, record the suggestions and attach the one-tap follow-through buttons."""
    from src.analyst import follow as FW
    from src.analyst import notify
    text, items = compose(conn, now, kind, save)
    if not notify.channels():
        return False, text
    ok = notify.send(text, title=text.splitlines()[0], html=notify.text_to_html(text), photo=photo)
    if ok and items:
        rows = FW.record(conn, kind or kind_for(now or datetime.now().astimezone()), items, now)
        notify.send_buttons("Did you take any of these?", FW.keyboard(rows))
    return ok, text


def moves_lines(conn, wl: list, now: datetime) -> list[str]:
    """Where today's moves came from: size, the session that did the work, the biggest hour and what
    was on the calendar around it, and the dollar's part for USD-priced markets."""
    from src.store import candles as CS
    cat = by_code()
    src = (kv_get(conn, "heartbeat") or {}).get("source") or "deriv"
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    cal = [e for e in kv_get(conn, "calendar", []) or [] if e.get("impact") in ("High", "Medium")]

    def today(code):
        for s_ in (src, "mt5", "deriv"):
            try:
                c = [x for x in CS.load(s_, code, "H1", 60) if datetime.fromisoformat(x["time"]) >= start]
            except Exception:
                c = []
            if c:
                return c
        return []
    usd = today("USDIDX")
    usd_chg = (usd[-1]["close"] / usd[0]["open"] - 1) * 100 if len(usd) >= 2 else None
    out = []
    for code in wl:
        c = today(code)
        if len(c) < 3:
            continue
        meta = cat.get(code) or {}
        chg = (c[-1]["close"] / c[0]["open"] - 1) * 100
        rng = (max(x["high"] for x in c) / min(x["low"] for x in c) - 1) * 100
        by_s = {}
        for x in c:
            h = datetime.fromisoformat(x["time"]).astimezone(timezone.utc).hour
            sname = "Asia" if h < 7 else "London" if h < 12 else "New York" if h < 21 else "late NY"
            by_s[sname] = by_s.get(sname, 0.0) + (x["close"] - x["open"]) / c[0]["open"] * 100
        big = max(c, key=lambda x: x["high"] - x["low"])
        bt = datetime.fromisoformat(big["time"]).astimezone(timezone.utc)
        bits = [f"{code} {chg:+.2f}% (range {rng:.1f}%)"]
        same = [kv for kv in by_s.items() if kv[1] * chg > 0]
        if same and abs(chg) >= 0.05:
            main = max(same, key=lambda kv: abs(kv[1]))
            part = f"{main[0]} did the work ({main[1]:+.2f}%)"
            back = [kv for kv in by_s.items() if kv[1] * chg < 0 and abs(kv[1]) >= 0.25 * abs(main[1])]
            if back:
                b = max(back, key=lambda kv: abs(kv[1]))
                part += f", {b[0]} gave back {abs(b[1]):.2f}%"
            bits.append(part)
        else:
            moves = ", ".join(f"{k} {v:+.2f}%" for k, v in by_s.items() if abs(v) >= 0.1)
            bits.append("flat on the day" + (f" - {moves}, cancelling out" if moves else ""))
        if meta.get("kind") == "Synthetics" or not meta.get("currencies"):
            if code.startswith(("BOOM", "CRASH")):
                med = sorted(x["high"] - x["low"] for x in c)[len(c) // 2] or 1e-12
                spikes = sum(1 for x in c if x["high"] - x["low"] > 4 * med)
                bits.append((f"{spikes} spike hour{'s' if spikes != 1 else ''}" if spikes else "no spikes") + " - synthetic, no news drivers")
            else:
                bits.append("synthetic - no news drivers, pure volatility")
        else:
            ccys = set(meta.get("currencies") or [])
            near = [e for e in cal if e.get("currency") in ccys and _near(e.get("time"), bt)]
            bits.append(f"biggest hour {_hm(bt.astimezone(now.tzinfo))}" + (f", around {near[0]['currency']} {near[0]['title']}" if near else ""))
            if usd_chg is not None and "USD" in ccys and code != "USDIDX":
                bits.append(f"dollar basket {usd_chg:+.2f}%")
        out.append("• " + " · ".join(bits))
    return out[:6]


def _near(t: str | None, bar_open: datetime) -> bool:
    """An event that printed in the hour bar, or up to 30 minutes before it opened."""
    try:
        dt = (datetime.fromisoformat(t) - bar_open).total_seconds()
    except (TypeError, ValueError):
        return False
    return -1800 <= dt < 3600


def _today_lines(conn, now: datetime, trades: list[dict]) -> list[str]:
    from src.store import accounts as AC
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    reg = AC.registry(conn)
    today = [t for t in trades if t["close_time"] >= start and not str(t["id"]).startswith("sim:")]
    out = []
    for lab, ts in (("Live", [t for t in today if AC.kind(reg, t.get("account_id")) != "demo"]),
                    ("Demo", [t for t in today if AC.kind(reg, t.get("account_id")) == "demo"])):
        if ts:
            out.append(f"• {lab}: {len(ts)} closed · {sum(1 for t in ts if t['pnl'] > 0)} won · {_signed(sum(t['pnl'] for t in ts))}")
    plans = [p for p in list_plans(conn, limit=3000) if (p.get("resolved_at") or "") >= start and p.get("result_r") is not None]
    if plans:
        best = max(plans, key=lambda p: p["result_r"])
        out.append(f"• My plans: {len(plans)} resolved, {sum(1 for p in plans if p['result_r'] > 0)} won, "
                   f"{sum(p['result_r'] for p in plans) / len(plans):+.2f}R avg · best {best['code']} {best['setup_name']} {best['result_r']:+.1f}R")
    from src.analyst import follow as FW
    st = FW.stats(conn, since=start)
    if st["n"]:
        out.append(f"• My suggestions today: {st['n']} - you took {st['took_live']} live, {st['took_demo']} demo, skipped {st['skipped']}"
                   + (f", {st['unanswered']} not logged yet" if st["unanswered"] else ""))
    return out or ["• No trades closed and none of my plans resolved today."]


# --- the weekly recap ------------------------------------------------------
WEEK_SNAP = "weekly_snapshot"


def _week_bounds(now: datetime) -> tuple[datetime, datetime]:
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday, now


def _stats(ts: list[dict]) -> str:
    if not ts:
        return "no trades"
    net = sum(t["pnl"] for t in ts)
    wins = sum(1 for t in ts if t["pnl"] > 0)
    return f"{len(ts)} trades · {wins / len(ts):.0%} won · {_signed(net)}"


def _week_candles(conn, code: str) -> list[dict]:
    from src.store import candles as CS
    src = (kv_get(conn, "heartbeat") or {}).get("source") or "deriv"
    for s in (src, "mt5", "deriv"):
        try:
            c = CS.load(s, code, "D1", 30)
        except Exception:
            c = []
        if c:
            return c
    return []


def build_weekly(conn, now: datetime | None = None, save: bool = False) -> str:
    from src.analyst import growth
    from src.analyst import playbook as PB
    from src.analyst import small_account as SA
    from src.store import accounts as AC
    now = now or datetime.now().astimezone()
    settings = get_settings(conn)
    wl = watchlist_codes(settings)
    reps = latest_analyses(conn)
    mon, _ = _week_bounds(now)
    start = mon.astimezone(timezone.utc).isoformat()
    trades = get_trades(conn)
    reg = AC.registry(conn)
    wk = [t for t in trades if t["close_time"] >= start and not str(t["id"]).startswith("sim:")]
    live_t = [t for t in wk if AC.kind(reg, t.get("account_id")) != "demo"]
    demo_t = [t for t in wk if AC.kind(reg, t.get("account_id")) == "demo"]
    acct = kv_get(conn, "account", {}) or {}
    snap = kv_get(conn, WEEK_SNAP) or {}
    lines = [f"📅 KORA · Weekly recap", f"Week of {mon.day} {mon.strftime('%b')} – {now.day} {now.strftime('%b %Y')}",
             "For your Sunday audit: what happened, what changed, and the data to plan next week."]

    # ---- numbers
    lines += ["", "📊 THE WEEK IN NUMBERS", f"• Live: {_stats(live_t)}", f"• Demo: {_stats(demo_t)}"]
    eq = acct.get("equity")
    if eq:
        net = sum(t["pnl"] for t in live_t)
        start_eq = eq - net
        lines.append(f"• Live equity {_money(start_eq)} → {_money(eq)} ({(eq / start_eq - 1) * 100 if start_eq else 0:+.1f}%)")
        ll = SA.ladder_line(SA.ladder(reps, kv_get(conn, "symbol_specs", {}) or {}, eq, settings.get("max_risk_pct", 3.0)))
        if ll:
            lines.append("• " + ll)
        ra = SA.risk_advice(trades, eq, settings.get("risk_pct", 1.0))
        lines.append(f"• Risk next week: {ra['text']}")
    plans = [p for p in list_plans(conn, limit=5000) if (p.get("resolved_at") or "") >= start and p.get("result_r") is not None]
    if plans:
        lines.append(f"• My plans: {len(plans)} resolved · {sum(1 for p in plans if p['result_r'] > 0)} won · "
                     f"{sum(p['result_r'] for p in plans) / len(plans):+.2f}R avg")

    # ---- what worked
    def table(rows: dict, unit: str) -> list[str]:
        good = sorted(((k, v) for k, v in rows.items() if len(v) >= 2), key=lambda kv: -sum(kv[1]) / len(kv[1]))
        out = []
        if good:
            k, v = good[0]
            out.append(f"• Best {unit}: {k} ({len(v)}, {sum(v) / len(v):+.2f} avg)")
            if len(good) > 1 and sum(good[-1][1]) < 0:
                k, v = good[-1]
                out.append(f"• Worst {unit}: {k} ({len(v)}, {sum(v) / len(v):+.2f} avg)")
        return out
    worked = []
    by_setup, by_code_r = {}, {}
    for p in plans:
        by_setup.setdefault(p["setup_name"] or p["setup"], []).append(p["result_r"])
        by_code_r.setdefault(p["code"], []).append(p["result_r"])
    worked += [x.replace("avg)", "R avg)") for x in table(by_setup, "setup")]
    worked += [x.replace("avg)", "R avg)") for x in table(by_code_r, "market for my plans")]
    by_sym, by_sess = {}, {}
    for t in live_t + demo_t:
        by_sym.setdefault(t["symbol"], []).append(t["pnl"])
        try:
            by_sess.setdefault(growth._session(datetime.fromisoformat(t["open_time"])), []).append(t["pnl"])
        except (ValueError, KeyError, StopIteration):
            pass
    worked += [x.replace("avg)", "$ avg)") for x in table(by_sym, "market for you")]
    worked += [x.replace("avg)", "$ avg)") for x in table(by_sess, "session for you")]
    from src.analyst import follow as FW
    fs = FW.summary(FW.stats(conn, since=start))
    if fs:
        lines += ["", "🎯 FOLLOW-THROUGH · my suggestions vs what you did", f"• {fs}"]
    try:
        from src.analyst.coach import weekly_adherence
        adh = weekly_adherence(conn, live_t + demo_t, start)        # K11-b
    except Exception:
        adh = []
    if adh:
        lines += ["", "🧭 YOUR PROCESS THIS WEEK"] + adh
    lines += ["", "✅ WHAT WORKED · ❌ WHAT DIDN'T"] + (worked or ["• Not enough closed trades or resolved plans this week to compare."])
    lines += _atlas_weekly(conn, start)

    # ---- changes only
    changes = []
    from src.analyst import autopilot as AP
    runs = [r for r in ((kv_get(conn, AP.KEY_LOG, {}) or {}).get("runs") or []) if (r.get("at") or "") >= start]
    def names(k):   # older run logs stored only counts
        return [x for r in runs for x in (r.get(k) if isinstance(r.get(k), list) else [])]
    born, grad, ret, prom = names("born"), names("graduated"), names("retired"), names("promoted")
    if runs:
        changes.append(f"Lab: {sum(r.get('tried', 0) for r in runs)} ideas tested in {len(runs)} runs · {len(born)} new, {len(grad)} graduated, {len(ret)} retired")
    changes += [f"New strategy in training: {b}" for b in born[:3]] + [f"Graduated: {g}" for g in grad[:3]]
    changes += [f"Retired: {x}" for x in ret[:3]] + [f"Playbook: {x}" for x in prom[:3]]
    live_now = sorted(f"{e['name']} on {e['code']}" for e in PB.entries(conn) if e.get("status") == "live")
    added = [x for x in live_now if x not in (snap.get("live") or live_now)]
    dropped = [x for x in (snap.get("live") or []) if x not in live_now]
    changes += [f"Now live: {x}" for x in added[:4]] + [f"No longer live: {x}" for x in dropped[:4]]
    sug = PB.suggestions(conn)
    if sug:
        changes.append(f"{len(sug)} playbook change{'s' if len(sug) != 1 else ''} waiting for your OK: "
                       + "; ".join(f"{s['name']} on {s['code']} → {s['to']}" for s in sug[:3]))
    if changes:
        lines += ["", "📋 PLAYBOOK & LAB · what changed"] + [f"• {x}" for x in changes]

    research = kv_get(conn, "research") or {}
    proven = sorted(f"{code}: {fam.lower()}" for code in wl
                    for fam in {x["family"] for x in ((research.get("instruments") or {}).get(code) or {}).get("rows", []) if x.get("promoted")})
    new_p = [x for x in proven if x not in (snap.get("proven") or [])]
    lost_p = [x for x in (snap.get("proven") or []) if x not in proven]
    if new_p or lost_p:
        lines += ["", "🧪 STRATEGIES & PROVEN EDGES · changes"] + [f"• Newly proven: {x}" for x in new_p[:5]] + [f"• No longer holding up: {x}" for x in lost_p[:5]]

    prof = growth.profile(conn, trades)
    leaks = {l["id"]: l["text"] for l in prof.get("leaks", [])}
    strengths = {l["id"]: l["text"] for l in prof.get("strengths", [])}
    new_l = [t for k, t in leaks.items() if k not in (snap.get("leaks") or [])]
    gone_l = [k for k in (snap.get("leaks") or []) if k not in leaks]
    new_s = [t for k, t in strengths.items() if k not in (snap.get("strengths") or [])]
    better = [f"New leak: {x}" for x in new_l[:2]] + [f"Fixed: a habit I used to flag ({k}) is gone" for k in gone_l[:2]] + [f"New strength: {x}" for x in new_s[:2]]
    adv = growth.advice_lines(conn, trades)
    if better:
        if adv.get("focus"):
            better.append(f"Focus for next week: {adv['focus']}")
        lines += ["", "📈 1% BETTER · this week"] + [f"• {x}" for x in better]

    kp = growth.kora_progress(conn)
    kora = []
    a = kp["last30"]
    if a["n"] and snap.get("kora_avg_r") is not None and abs((a["avg_r"] or 0) - snap["kora_avg_r"]) >= 0.05:
        kora.append(f"My last {a['n']} plans: {a['avg_r']:+.2f}R avg (was {snap['kora_avg_r']:+.2f}R last week)")
    kora += [f"I {c}" for c in kp.get("changes", [])[:2]]
    from src.analyst import context_model as CM
    cm = CM.load(conn) or {}
    if cm.get("note") and cm.get("note") != snap.get("ctx_note"):
        kora.append(cm["note"])
    if kora:
        lines += ["", "🤖 KORA'S PROGRESS · changes"] + [f"• {x}" for x in kora]

    # ---- planning data
    plan = []
    for code in wl:
        r = reps.get(code)
        if not r:
            continue
        d = r.get("digits", 2)
        c = _week_candles(conn, code)
        wk_c = [x for x in c if x["time"] >= start]
        rng = (f"week H {_f(max(x['high'] for x in wk_c), d)} / L {_f(min(x['low'] for x in wk_c), d)} · "
               f"open {_f(wk_c[0]['open'], d)} → close {_f(wk_c[-1]['close'], d)}") if wk_c else f"last {_f(r['price'], d)}"
        rd = r.get("reads") or {}
        bias = " · ".join(f"{tf} {(rd.get(tf) or {}).get('direction', '—')}" for tf in ("D1", "H4") if rd.get(tf))
        lv = sorted(r.get("key_levels") or [], key=lambda x: abs(x["distance_atr"]))[:2]
        lvs = ", ".join(f"{x['kind']} {_f(x['price'], d)} ({x['tf']})" for x in lv)
        plan.append(f"• {code}: {rng} · {bias}" + (f" · levels {lvs}" if lvs else ""))
    if plan:
        lines += ["", "🗓 NEXT WEEK · the map"] + plan

    nxt_mon = mon + timedelta(days=7)
    cal = _news_lines(conn, wl, nxt_mon.astimezone(timezone.utc) - timedelta(hours=6), (nxt_mon + timedelta(days=5)).astimezone(timezone.utc))
    lines += ["", "📰 NEXT WEEK · high-impact news"] + (cal or ["• Next week's calendar isn't published yet (it usually appears over the weekend) - I'll include it Monday morning."])

    look = []
    for code in wl:
        r = reps.get(code)
        if not r:
            continue
        rd = r.get("reads") or {}
        d1, h4 = (rd.get("D1") or {}).get("direction"), (rd.get("H4") or {}).get("direction")
        d = r.get("digits", 2)
        if d1 and d1 == h4 and d1 in ("up", "down"):
            side = "pullback buys" if d1 == "up" else "rally sells"
            zone = next((x for x in sorted(r.get("key_levels") or [], key=lambda x: abs(x["distance_atr"]))
                         if x["kind"] == ("support" if d1 == "up" else "resistance")), None)
            look.append(f"• {code}: D1 and H4 both {d1} - look for {side}" + (f" into {_f(zone['price'], d)} ({zone['tf']} {zone['kind']})" if zone else ""))
        elif d1 and h4 and d1 != h4:
            look.append(f"• {code}: D1 {d1}, H4 {h4} - conflicted; range plays only, or wait for H4 to rejoin D1")
    ents = [e for e in PB.entries(conn) if e.get("status") == "live"]
    if ents:
        look.append("• Live in your playbook: " + "; ".join(f"{e['name']} ({e['code']})" for e in ents[:6]))
    if look:
        lines += ["", "🔎 SETUPS TO LOOK FOR · Sunday prep"] + look

    lines += ["", "No briefs tomorrow - rest, audit, plan. See you Monday morning."]
    if save:
        kv_set(conn, WEEK_SNAP, {"at": now.isoformat(), "live": live_now, "proven": proven, "leaks": list(leaks), "strengths": list(strengths),
                                 "kora_avg_r": a["avg_r"] if a["n"] else snap.get("kora_avg_r"), "ctx_note": cm.get("note")})
    return "\n".join(lines)


def due(conn, now: datetime | None = None) -> str | None:
    """Return the scheduled time ('HH:MM') whose brief should go out now, if any."""
    s = get_settings(conn)
    b = s.get("brief") or {}
    if not b.get("enabled", True):
        return None
    now = now or datetime.now().astimezone()
    if rest_day(conn, now):
        return None
    sent = kv_get(conn, "brief_sent", {}) or {}
    today = now.date().isoformat()
    for t in b.get("times") or []:
        try:
            hh, mm = (int(x) for x in t.split(":"))
        except ValueError:
            continue
        slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot <= now <= slot + timedelta(minutes=30) and t not in sent.get(today, []):
            if b.get("weekdays_only") and now.weekday() >= 5:
                continue
            return t
    return None


def mark_sent(conn, slot: str, now: datetime | None = None) -> None:
    from src.store.db import kv_set
    now = now or datetime.now().astimezone()
    sent = kv_get(conn, "brief_sent", {}) or {}
    today = now.date().isoformat()
    kv_set(conn, "brief_sent", {today: sorted(set(sent.get(today, [])) | {slot})})


def focus_snapshot(conn, candles_by_code: dict | None = None) -> list[bytes] | None:
    """Chart of the brief's #1 live-account setup (or, failing that, its first demo setup)."""
    from src.analyst import snapshot
    settings = get_settings(conn)
    if not (settings.get("notify") or {}).get("snapshots", True):
        return None
    reps = latest_analyses(conn)
    _, live, demo = _classify(conn, reps, watchlist_codes(settings), datetime.now(timezone.utc))
    pick = live[0] if live else next(((r, c) for r, c, _ in demo if c.get("setup") and r.get("candidates")), None)
    if not pick:
        return None
    rep, cand = pick
    return snapshot.photos_for(rep, cand, (candles_by_code or {}).get(rep["code"]), settings)


def evening_due(conn, now: datetime | None = None) -> str | None:
    """'night' (Mon-Fri) or 'weekly' (Saturday) when the evening slot is due; None on rest days."""
    from src.analyst import evening
    now = now or datetime.now().astimezone()
    if rest_day(conn, now) or not evening.due(conn, now):
        return None
    return "weekly" if now.weekday() == 5 else "night"


def _atlas_weekly(conn, start: str) -> list[str]:
    """Atlas's weekly council, if it ran this week: the headline, three findings and one question. Its view, not Kora's."""
    try:
        from src.agents import ledger as AL
        n = AL.last_note(conn, "weekly")
    except Exception:
        return []
    if not n or (n.get("at") or "") < start:
        return []
    p = n.get("payload") or {}
    if not p.get("findings") and not p.get("concerns"):
        return []
    out = ["", "🧠 ATLAS'S WEEKLY REVIEW (independent reviewer)", f"• {p.get('headline') or ''}"]
    out += [f"• {x}" for x in (p.get("findings") or [])[:3]]
    out += [f"⚠ {x}" for x in (p.get("concerns") or [])[:1]]
    out += [f"❓ {x}" for x in (p.get("questions_for_jowayne") or [])[:1]]
    return out
