"""Kora's scheduled briefing: a plain-text read of your account and the board,
sent before the sessions you trade (default 07:00 and 13:00 your PC's local
time) to every configured channel (Telegram, ntfy, email, webhook).

    python scripts/send_brief.py        # send one now
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

from src.analyst.config import by_code, get_settings, watchlist_codes
from src.store.db import get_trades, kv_get, latest_analyses, list_plans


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
    lines = [f"  {c['direction'].upper()} {c['setup_name']} — rated {c.get('rating', c['confidence'] / 10)}/10 ({c['grade']}-grade, {c['confidence']}%)",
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
    out = [f"{'🎯' if first else '▫️'} {r['code']} {side} · {sty} ({c['timeframe']}) · {c['grade']}-grade {c['confidence']}% · {c.get('rating', round(c['confidence'] / 10, 1))}/10",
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


def build(conn, now: datetime | None = None) -> str:
    from src.analyst import growth
    now = now or datetime.now().astimezone()
    now_utc = now.astimezone(timezone.utc)
    settings = get_settings(conn)
    wl = watchlist_codes(settings)
    cat = by_code()
    reps = latest_analyses(conn)
    acct = kv_get(conn, "account", {}) or {}
    positions = kv_get(conn, "positions", []) or []
    specs = kv_get(conn, "symbol_specs", {}) or {}
    corr = kv_get(conn, "correlations", {}) or {}
    risk_pct, max_risk = settings.get("risk_pct", 1.0), settings.get("max_risk_pct", 3.0)
    equity, free_margin = acct.get("equity"), acct.get("free_margin")
    trades = get_trades(conn)
    prof = growth.profile(conn, trades)
    hour = now.hour
    title, icon = ("Morning brief", "☀️") if hour < 12 else ("Afternoon brief", "🌤") if hour < 18 else ("Evening brief", "🌙")
    lines = [f"{icon} KORA · {title}", f"{now.strftime('%A')} {now.day} {now.strftime('%B %Y')} · {now.strftime('%H:%M')}"]

    # ---- account
    lines += ["", "💼 ACCOUNT"]
    if acct.get("login"):
        open_pl = sum(p.get("profit", 0) + p.get("swap", 0) for p in positions)
        lines.append(f"Equity {_money(equity)} · free margin {_money(free_margin)} · {len(positions)} open ({_signed(open_pl)})")
        lines.append(f"Risk {risk_pct:g}% = {_money(equity * risk_pct / 100 if equity else None)} per trade · {settings.get('min_rr', 2.0):g}:1 minimum")
    else:
        lines.append("No MT5 account connected - setups are rated but not sized.")
    from src.store import accounts as AC
    for x in AC.extras(conn, max_age_h=24):
        a = x.get("account") or {}
        lines.append(f"Demo {x['login']}: equity {_money(a.get('equity'))} · {len(x['positions'])} open ({_signed(x['open_pl'])})")
    yday = (now_utc - timedelta(days=1)).date().isoformat()
    closed = [t for t in trades if t["close_time"][:10] in (yday, now_utc.date().isoformat())]
    if closed:
        lines.append(f"Last 24h: {len(closed)} closed · {sum(1 for t in closed if t['pnl'] > 0)} won · {_signed(sum(t['pnl'] for t in closed))}")

    # ---- setups
    ranked = focus_ranking(reps, wl, cat, now_utc)
    from src.analyst import playbook as PB
    pstore = kv_get(conn, PB.KEY, {}) or {}
    allc = sorted([(r, c) for _, r, _ in ranked for c in (r.get("candidates") or [])[:3] if c["confidence"] >= 45],
                  key=lambda rc: -rc[1].get("rating", 0))
    entries = [(r, c) for r, c in allc if PB.is_live(conn, c, r["code"], pstore)]
    training = [(r, c) for r, c in allc if (r, c) not in entries and PB.status(conn, PB.setup_key(c), r["code"], pstore) == "training"]
    lines += ["", "🎯 SETUPS · your live playbook"]
    if entries:
        for i, (r, c) in enumerate(entries[:4]):
            if i:
                lines.append("")
            lines += _setup_block(r, c, settings, prof, free_margin, i == 0)
    else:
        lines.append("Nothing from your live playbook right now. Waiting is a position; I'll alert you the moment one lines up.")
    if training:
        lines += ["", "🧪 IN TRAINING · tracked on paper, not for trading yet"]
        for r, c in training[:4]:
            f = PB.forward(conn, PB.setup_key(c), r["code"])
            lines.append(f"• {r['code']} {'BUY' if c['direction'] in ('long', 'buy') else 'SELL'} · {c['setup_name']} ({c['confidence']}%)"
                         f" · record {f['n']}/{PB.PROMOTE_N} toward promotion" + (f", {f['avg_r']:+.2f}R avg" if f["n"] else ""))

    # ---- the rest of the board, one line each
    with_setup = {r["code"] for r, _ in entries[:4]}
    board = [(r, why) for _, r, why in ranked if r["code"] not in with_setup]
    if board:
        lines += ["", "👀 WATCHLIST"]
        for r, why in board:
            d = r.get("digits", 2)
            chg = f" ({r['day_change_pct']:+.2f}%)" if r.get("day_change_pct") is not None else ""
            note = (r.get("headline") or r["verdict"]).replace("No setup · ", "")
            note = re.sub(r"\((support|resistance), ([+-][\d.]+ ATR)\)", r"\1 (\2)", note)
            flags = [w for w in why if w not in ("trending",) and "live" not in w]
            lines.append(f"• {r['code']} {_f(r['price'], d)}{chg} · {r['bias']} {r['confidence']}% · {note}"
                         + (f" · {', '.join(flags)}" if flags else ""))
    missing = [c for c in wl if c not in reps]
    if missing:
        lines.append(f"• Not analysed yet: {', '.join(missing)} (is the Kora service running?)")

    # ---- how to play it
    lines += ["", "🧭 GAME PLAN"]
    lines += _approaches(entries, corr, equity, free_margin, specs, risk_pct, max_risk)
    if settings.get("appetite", "bold") == "bold":
        top = next(((r, c) for r, c in entries if (c.get("sizing") or {}).get("tradable") and c.get("grade") == "A" and c["confidence"] >= 70), None)
        if top:
            bold_pct = min(risk_pct * 2, max_risk)
            lines.append(f"• Bold: {top[0]['code']} {top[1]['direction']} at {bold_pct:g}% risk, A-grade only, stop never moves against you. "
                         f"That's the one I'd press today.")
    if len(entries) > 1:
        tot = sum((c.get("sizing") or {}).get("risk_pct") or 0 for _, c in entries if (c.get("sizing") or {}).get("tradable"))
        lines += _corr_lines(entries[:4], corr)
        lines.append(f"• Everything at once = {tot:.1f}% risk (cap {HEAT_CAP_PCT:g}%)." + (" Over the cap, so choose." if tot > HEAT_CAP_PCT else ""))

    # ---- news
    ccys = {x for c in wl for x in (cat.get(c) or {}).get("currencies", [])}
    upcoming = []
    for e in kv_get(conn, "calendar", []) or []:
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if e.get("impact") == "High" and e.get("currency") in ccys and timedelta(0) <= t - now_utc <= timedelta(hours=18):
            upcoming.append(f"• {t.astimezone().strftime('%H:%M')} {e['currency']} {e['title']} (fcst {e.get('forecast') or '—'}, prev {e.get('previous') or '—'})")
    lines += ["", "📰 NEWS · next 18h"] + (upcoming or ["• Nothing high-impact for your instruments"])

    # ---- strategies & edges (only when there's something to say)
    from src.analyst import strategy_watch as SW
    watch = []
    for e in sorted((kv_get(conn, SW.STATE, {}) or {}).values(), key=lambda e: (e.get("signal") is None, e["name"], e["code"])):
        if e.get("signal"):
            s = e["signal"]
            watch.append(f"• {e['code']} · {e['name']} ({e['tf']}): {'BUY' if s['direction'] == 'long' else 'SELL'} signal at {s['entry']:,.{5 if s['entry'] < 10 else 2}f}"
                         + (f" · Kora: {s['feedback'][0]}" if s.get("feedback") else ""))
        elif e.get("ok"):
            watch.append(f"• {e['code']} · {e['name']} ({e['tf']}): {e.get('text', '')}")
    watch = watch[:8]
    research = kv_get(conn, "research") or {}
    proven = []
    for code in wl:
        rows = [x for x in ((research.get("instruments") or {}).get(code) or {}).get("rows", []) if x.get("promoted")]
        if rows:
            proven.append(f"• {code}: {', '.join(sorted({x['family'] for x in rows})).lower()} proven out-of-sample "
                          f"({max(x['confidence'] for x in rows):.0f}%)")
    if watch or proven:
        lines += ["", "🧪 YOUR STRATEGY & PROVEN EDGES"] + watch + proven

    # ---- Kaizen: you
    adv = growth.advice_lines(conn, trades)
    lines += ["", "📈 1% BETTER TODAY"]
    if adv["focus"]:
        lines.append(f"Focus: {adv['focus']}")
    if adv["yesterday"]:
        lines.append(adv["yesterday"])
    lines += adv["learned"][:3]
    from src.analyst import memory as KM
    tl = KM.top(conn)
    if tl:
        lines.append(f"Lesson from your journal (seen {tl.get('count', 1)}×): {tl['text']}")

    # ---- Kaizen: Kora
    best = kv_get(conn, "best_policy")
    kora = list(adv["kora"])
    if best and not any("trade management" in x for x in kora):
        kora.append(f"Best management in paper tests: {best['name']} ({best['expectancy']:+.2f}R over {best['n']} trades).")
    if kora:
        lines += ["", "🤖 KORA'S PROGRESS"] + kora

    if os.environ.get("DASHBOARD_PUBLIC_URL"):
        lines += ["", os.environ["DASHBOARD_PUBLIC_URL"]]
    lines += ["", "Analysis only — your decision, your execution."]
    return "\n".join(lines)


def due(conn, now: datetime | None = None) -> str | None:
    """Return the scheduled time ('HH:MM') whose brief should go out now, if any."""
    s = get_settings(conn)
    b = s.get("brief") or {}
    if not b.get("enabled", True):
        return None
    now = now or datetime.now().astimezone()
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
    """Chart of today's strongest setup (the brief's #1 focus), or None if there isn't one."""
    from src.analyst import snapshot
    from src.store.db import latest_analyses
    best = None
    for rep in latest_analyses(conn).values():
        for c in rep.get("candidates") or []:
            if c.get("confidence", 0) >= 55 and (best is None or c["confidence"] > best[1]["confidence"]):
                best = (rep, c)
    if not best:
        return None
    rep, cand = best
    if not (get_settings(conn).get("notify") or {}).get("snapshots", True):
        return None
    return snapshot.photos_for(rep, cand, (candles_by_code or {}).get(rep["code"]), get_settings(conn))
