"""Kora's evening report (default 20:00): what she learned today, how she got
better, how your strategies did, how you did, and notes on the dashboard and
platform itself - drawn from what actually happened, not boilerplate.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.store.db import get_trades, kv_get, kv_set, list_plans

KEY = "evening_reports"


def _money(v):
    return "—" if v is None else (f"+${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}")


def due(conn, now: datetime | None = None) -> bool:
    from src.analyst.config import get_settings
    ev = get_settings(conn).get("evening") or {}
    if not ev.get("enabled", True):
        return False
    now = now or datetime.now().astimezone()
    try:
        hh, mm = (int(x) for x in str(ev.get("time", "20:00")).split(":"))
    except ValueError:
        return False
    slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return slot <= now <= slot + timedelta(minutes=30) and kv_get(conn, "evening_sent") != now.date().isoformat()


def mark_sent(conn, now: datetime | None = None) -> None:
    kv_set(conn, "evening_sent", (now or datetime.now().astimezone()).date().isoformat())


def _today_bounds(now: datetime) -> tuple[str, str]:
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).isoformat(), now.astimezone(timezone.utc).isoformat()


def platform_notes(conn, now: datetime) -> list[str]:
    """Suggestions for the dashboard / platform, from how it was actually used and how it ran today."""
    notes = []
    usage = kv_get(conn, "usage", {}) or {}
    today = usage.get(now.date().isoformat()) or {}
    week = {}
    for d, pages in usage.items():
        if d >= (now.date() - timedelta(days=7)).isoformat():
            for ep, (n, ms) in pages.items():
                a = week.setdefault(ep, [0, 0.0])
                a[0] += n
                a[1] += ms
    slow = sorted(((ep, ms / n) for ep, (n, ms) in today.items() if n >= 3 and ms / n > 1200), key=lambda x: -x[1])
    for ep, avg in slow[:2]:
        notes.append(f"The {ep.replace('_', ' ')} page averaged {avg / 1000:.1f}s to load today. I'll keep an eye on it; if it stays slow, tell Claude so it can be sped up.")
    if week:
        for ep, label, why in (("growth_page", "Growth page", "your daily 1% focus and what I've learned live there"),
                               ("journal", "Journal", "filling in the journal sheet is what makes my coaching sharper"),
                               ("strategies", "Strategy Lab", "your strategies' backtests and live records are there")):
            if ep not in week:
                notes.append(f"You haven't opened the {label} this week: {why}.")
    if not kv_get(conn, "tg_history"):
        notes.append("You haven't messaged me on Telegram yet. Try /positions or /setups from your phone.")
    try:
        from src.ingest import mt5_snap
        if mt5_snap.LAST_ERROR and "EA" in mt5_snap.LAST_ERROR:
            notes.append("The KoraSnap EA didn't answer today, so alerts went out with my chart only. Attach KoraSnap to any MT5 chart to add your MT5 view.")
    except Exception:
        pass
    fe = kv_get(conn, "feed_error")
    if fe:
        notes.append(f"The data feed is erroring right now ({str(fe.get('error'))[:90]}). Check MT5 is open and logged in.")
    sync = kv_get(conn, "account_sync")
    if sync and sync.get("at"):
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(sync["at"])).total_seconds() / 3600
        if age_h > 6:
            notes.append(f"Your account hasn't synced from the PC for {age_h:.0f}h. Positions and balance may be stale.")
    from src.store import accounts as AC
    if any(e["age_h"] > 2 for e in AC.extras(conn, max_age_h=48)):
        notes.append("The demo account reader stopped updating. Run run_demo_mirror.bat (or update_kora.bat) to restart it.")
    try:
        from src.analyst import llm
        st = llm.status()
        if not st["key"]:
            notes.append("Claude isn't connected (no ANTHROPIC_API_KEY in .env), so chat and reviews use my offline answers only.")
        elif not st["sdk"]:
            notes.append("Your API key is set but the anthropic package isn't installed, so I can't use Claude. Run: python -m pip install anthropic")
        elif st["working"] is False:
            notes.append(f"Claude calls are failing: {st['error']}. I'm answering offline until it's fixed (run scripts/doctor.py to test).")
    except Exception:
        pass
    from src.analyst import notify
    start, _ = _today_bounds(now)
    sent = notify.sent_since(conn, "%", 24)
    if sent >= 15:
        notes.append(f"I sent {sent} alerts in the last 24h. If that's too many, lower 'Max setup alerts a day' or switch off a category in Settings → Notifications.")
    trades_today = [t for t in get_trades(conn) if t["close_time"] >= start]
    if trades_today:
        from src.analyst import journal as JR
        empty = [t for t in trades_today if JR.completeness(t) < 0.4]
        if empty:
            notes.append(f"{len(empty)} of today's {len(trades_today)} trades have an empty journal sheet. Two minutes now teaches me more than a week of guessing.")
    return notes[:5] or ["Nothing to flag: everything ran smoothly today."]


def build(conn, now: datetime | None = None) -> str:
    from src.analyst import growth
    from src.analyst import strategy_watch as SW
    from src.analyst.config import get_settings
    now = now or datetime.now().astimezone()
    start, _ = _today_bounds(now)
    settings = get_settings(conn)
    lines = ["🌙 KORA · Evening report", f"{now.strftime('%A')} {now.day} {now.strftime('%B %Y')}"]

    # ---- what I learned
    learned = []
    plans = [p for p in list_plans(conn, limit=5000) if (p.get("resolved_at") or "") >= start]
    if plans:
        won = sum(1 for p in plans if p["status"] == "won")
        rs = [p["result_r"] for p in plans if p.get("result_r") is not None]
        learned.append(f"{len(plans)} of my plans resolved today: {won} hit TP1, {sum(1 for p in plans if p['status'] == 'lost')} stopped"
                       + (f", {sum(rs) / len(rs):+.2f}R avg." if rs else "."))
        best = max((p for p in plans if p.get("result_r") is not None), key=lambda p: p["result_r"], default=None)
        worst = min((p for p in plans if p.get("result_r") is not None), key=lambda p: p["result_r"], default=None)
        if best and worst and best is not worst:
            learned.append(f"Best: {best['code']} {best['setup_name']} ({best['result_r']:+.1f}R). Worst: {worst['code']} {worst['setup_name']} ({worst['result_r']:+.1f}R).")
    mem = [m for m in kv_get(conn, "kora_memory", []) or [] if (m.get("last") or "") >= start[:16]]
    for m in mem[:2]:
        learned.append(f"Lesson {'reinforced' if m.get('count', 1) > 1 else 'added'} from your journal: {m['text']}")
    prof = growth.profile(conn)
    snap = kv_get(conn, "evening_snapshot") or {}
    new_leaks = [l for l in prof["leaks"] if l["id"] not in (snap.get("leaks") or [])]
    gone = [x for x in (snap.get("leaks") or []) if x not in {l["id"] for l in prof["leaks"]}]
    for l in new_leaks[:1]:
        learned.append("New pattern in your trading: " + l["text"])
    if gone:
        learned.append(f"A habit I used to flag is no longer showing up ({', '.join(gone)}). That's real progress.")
    if (kv_get(conn, "trained_at") or "") >= start:
        learned.append("I recalibrated my confidence on the latest results.")
    if ((kv_get(conn, "research") or {}).get("ran_at") or "") >= start:
        learned.append("I re-tested every strategy family on fresh data.")
    inter = kv_get(conn, "kora_interactions", {}) or {}
    asked = [r for r in inter.get("recent") or [] if (r.get("at") or "") >= start[:16]]
    if asked:
        topics = sorted({r["topic"] for r in asked if r.get("topic")})
        learned.append(f"You asked me {len(asked)} question{'s' if len(asked) != 1 else ''} today" + (f", mostly about {', '.join(topics[:3])}." if topics else "."))
    lines += ["", "🧠 WHAT I LEARNED TODAY"] + [f"• {x}" for x in (learned or ["A quiet day: no plans resolved and nothing new in your journal."])]

    # ---- how I got better
    kp = growth.kora_progress(conn)
    better = []
    hist = kv_get(conn, "kaizen_kora", []) or []
    wk = next((h for h in reversed(hist) if h["date"] <= (now.date() - timedelta(days=7)).isoformat()), None)
    a = kp["last30"]
    if a["n"]:
        better.append(f"Last {a['n']} plans: {a['hit']:.0%} hit TP1, {a['avg_r']:+.2f}R avg"
                      + (f" ({kp['delta_r']:+.2f}R vs the 30 before)." if kp.get("delta_r") is not None else "."))
    if wk and wk.get("avg_r") is not None and kp["all"]["avg_r"] is not None:
        better.append(f"Overall average {kp['all']['avg_r']:+.2f}R vs {wk['avg_r']:+.2f}R a week ago.")
    for c in kp["changes"][:2]:
        better.append(f"This week I {c}.")
    if kp.get("paper") is not None and kp.get("paper_start"):
        better.append(f"Paper account ${kp['paper']:,.2f} ({(kp['paper'] / kp['paper_start'] - 1) * 100:+.1f}% since start).")
    if not better:
        better.append("Not enough resolved plans yet to measure my progress honestly. It builds with every plan.")
    lines += ["", "📈 HOW I GOT BETTER"] + [f"• {x}" for x in better]

    # ---- your strategies
    from src.analyst import strategies as ST
    sts = ST.saved(settings)
    sl = []
    store = kv_get(conn, "strategy_bt", {}) or {}
    for st in sts:
        today = SW.record(conn, st["id"], since=start)
        allr = SW.record(conn, st["id"])
        watching = [e for e in (kv_get(conn, SW.STATE, {}) or {}).values() if e["strategy"] == st["id"]]
        part = f"{st['name']}: {today['signals']} signal{'s' if today['signals'] != 1 else ''} today" + (f" · watching {len(watching)} market{'s' if len(watching) != 1 else ''}" if watching else "")
        if allr["n"]:
            part += f" · live record {allr['won']}/{allr['n']} won, {allr['avg_r']:+.2f}R avg"
        sl.append(part)
        tips = []
        for code, bt in (store.get(st["id"]) or {}).items():
            best = bt.get("best") or {}
            p = st["params"]
            mine = next((g for g in bt.get("grid") or [] if g.get("htf") == p.get("htf", "none") and g.get("exit") == p.get("exit")), None)
            if mine and best and (best["htf"], best["exit"]) != (mine["htf"], mine["exit"]) and best["all"]["expectancy"] > mine["all"]["expectancy"] + 0.1:
                tips.append(f"on {code}, {best['exit_name'].lower()} tested better ({best['all']['expectancy']:+.2f}R vs {mine['all']['expectancy']:+.2f}R)")
            elif mine and mine["all"]["n"] >= 20 and mine["all"]["expectancy"] < 0:
                tips.append(f"on {code} it's negative in testing ({mine['all']['expectancy']:+.2f}R over {mine['all']['n']}): pause it there or change the exit")
        per = {}
        for s in kv_get(conn, SW.SIGNALS, []) or []:
            if s["strategy"] == st["id"] and s["status"] in ("won", "lost", "expired") and s.get("r") is not None:
                per.setdefault(s["code"], []).append(s["r"])
        for code, rs in per.items():
            if len(rs) >= 5 and sum(rs) / len(rs) < 0:
                tips.append(f"live on {code} it's {sum(rs) / len(rs):+.2f}R over {len(rs)} signals: that's real money telling you something")
        if tips:
            sl.append("   Suggestion: " + "; ".join(tips[:2]) + ".")
    lines += ["", "🧪 YOUR STRATEGIES"] + [f"• {x}" if not x.startswith("   ") else x for x in (sl or ["No saved strategies yet. Build one in Strategy Lab and I'll scan it every cycle."])]

    lines += lab_lines(conn, now)

    from src.analyst import playbook as PB
    sug = PB.suggestions(conn)
    if sug:
        lines += ["", "📋 PLAYBOOK · Kora suggests (approve on the Playbook page)"]
        for s in sug[:5]:
            lines.append(f"• {s['name']} on {s['code']}: {s['status']} → {s['to']}. {s['why']}")

    # ---- you today
    trades = [t for t in get_trades(conn) if t["close_time"] >= start]
    you = []
    if trades:
        net = sum(t["pnl"] for t in trades)
        you.append(f"{len(trades)} trade{'s' if len(trades) != 1 else ''} closed · {sum(1 for t in trades if t['pnl'] > 0)} won · {_money(net)}")
    st = growth.daily(conn)
    if st.get("today"):
        you.append(f"Today's focus: {st['today']['rule']}")
    if st.get("streak"):
        you.append(f"Streak: {st['streak']} day{'s' if st['streak'] != 1 else ''} · {st['compound']:+.1f}% compounded")
    lines += ["", "👤 YOU TODAY"] + [f"• {x}" for x in (you or ["No trades today. Sometimes the best trade is none."])]

    # ---- the platform
    lines += ["", "🛠 DASHBOARD & PLATFORM NOTES"] + [f"• {x}" for x in platform_notes(conn, now)]
    lines += ["", "Rest well. Tomorrow, 1% better."]

    kv_set(conn, "evening_snapshot", {"leaks": [l["id"] for l in prof["leaks"]], "at": now.isoformat()})
    return "\n".join(lines)


def lab_lines(conn, now: datetime) -> list[str]:
    """Kora's own research (the autopilot), if it ran in the last day."""
    from src.analyst import autopilot as AP
    from src.analyst.config import get_settings, watchlist_codes
    log = kv_get(conn, AP.KEY_LOG, {}) or {}
    last = log.get("last") or {}
    if not last.get("at"):
        return []
    try:
        if now.astimezone(timezone.utc) - datetime.fromisoformat(last["at"]) > timedelta(hours=26):
            return []
    except (ValueError, TypeError):
        return []
    out = [f"Tested {last.get('tried', 0)} new ideas on {len(last.get('instruments') or [])} market/timeframe pairs: "
           f"{last.get('discovery', 0)} passed discovery, {last.get('robust', 0)} were robust, {last.get('validated', 0)} held on validation, "
           f"{len(last.get('born') or [])} passed the untouched holdout."]
    out += [f"New in training: {b}" for b in (last.get("born") or [])[:3]]
    out += [f"Graduated (forward-proven): {g}" for g in (last.get("graduated") or [])[:3]]
    out += [f"Retired: {r}" for r in (last.get("retired") or [])[:3]]
    out += [f"Playbook: {p}" for p in (last.get("promoted") or [])[:3]]
    wl = set(watchlist_codes(get_settings(conn)))
    off = sorted({s["code"] for s in AP.active(conn) if s.get("status") == "live" and s["code"] not in wl})
    if off:
        out.append(f"Proven outside your watchlist: {', '.join(off)}. Add {'it' if len(off) == 1 else 'them'} to get alerts.")
    return ["", "🔬 KORA'S OWN RESEARCH"] + [f"• {x}" for x in out]


def store(conn, text: str, now: datetime | None = None) -> None:
    now = now or datetime.now().astimezone()
    reps = kv_get(conn, KEY, []) or []
    reps = [r for r in reps if r["date"] != now.date().isoformat()]
    reps.append({"date": now.date().isoformat(), "text": text})
    kv_set(conn, KEY, reps[-30:])
