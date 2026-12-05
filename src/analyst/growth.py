"""Kora's Kaizen engine - 1% better every day, for you and for her.

Learns from three things:
  * your closed trades   - when, what, how long, how big, after what
  * your journal         - emotions, notes, saved reviews
  * how you use Kora     - what you ask her, which alerts you act on

From that it builds a habit profile (strengths and leaks, each with the
numbers behind it), picks ONE concrete thing to improve today, checks the
next day whether you kept it, and keeps a streak. Kora runs the same loop
on herself: her plan results, paper account and the changes she made.

Everything is plain statistics on your own data; nothing leaves your
machine unless you have Claude enabled for chat.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from src.store.db import get_trades, kv_get, kv_set, list_plans

MIN_N = 5              # a pattern needs at least this many trades before Kora calls it a habit
REVENGE_MIN = 30       # minutes after a loss that count as "revenge" re-entries
SESSIONS = [("Asia", 0, 7), ("London", 7, 12), ("NY open", 12, 16), ("NY afternoon", 16, 21), ("Late", 21, 24)]


# ------------------------------------------------------------------ helpers
def _dt(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _session(d: datetime) -> str:
    h = d.astimezone(timezone.utc).hour
    return next(n for n, a, b in SESSIONS if a <= h < b)


def _local_day(s: str) -> str:
    return _dt(s).astimezone().date().isoformat()


def _money(v: float) -> str:
    return f"${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}"


def _wr(ts: list[dict]) -> float:
    return sum(1 for t in ts if t["pnl"] > 0) / len(ts) if ts else 0.0


def _net(ts: list[dict]) -> float:
    return sum(t["pnl"] for t in ts)


def _mins(t: dict) -> float:
    return max(0.0, (_dt(t["close_time"]) - _dt(t["open_time"])).total_seconds() / 60)


def _code_of(symbol: str) -> str:
    try:
        from src.analyst.config import by_code
        for c, m in by_code().items():
            if m.get("symbol") == symbol or c == symbol:
                return c
    except Exception:
        pass
    return symbol


def _revenge(trades: list[dict]) -> list[dict]:
    """Trades opened within REVENGE_MIN minutes of a losing trade closing."""
    losses = sorted((_dt(t["close_time"]) for t in trades if t["pnl"] < 0))
    out = []
    for t in trades:
        o = _dt(t["open_time"])
        if any(timedelta(0) <= o - c <= timedelta(minutes=REVENGE_MIN) for c in losses):
            out.append(t)
    return out


def _upsized_after_loss(trades: list[dict]) -> list[dict]:
    """Trades whose size jumped >30% straight after a loss (martingale tendency)."""
    ts = sorted(trades, key=lambda t: t["open_time"])
    out = []
    for prev, cur in zip(ts, ts[1:]):
        if prev["pnl"] < 0 and prev.get("volume") and cur.get("volume") and cur["volume"] > prev["volume"] * 1.3:
            out.append(cur)
    return out


def _on_plan(trades: list[dict], plans: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split trades into those matching a Kora plan (same instrument + direction, plan made in the 6h before) and the rest."""
    by_code = defaultdict(list)
    for p in plans:
        by_code[p["code"]].append((_dt(p["created_at"]), p["direction"]))
    on, off = [], []
    for t in trades:
        want = "long" if t["direction"] in ("buy", "long") else "short"
        o = _dt(t["open_time"])
        hit = any(d == want and timedelta(0) <= o - at <= timedelta(hours=6) for at, d in by_code.get(_code_of(t["symbol"]), []))
        (on if hit else off).append(t)
    return on, off


# ------------------------------------------------------------------ profile
def profile(conn, trades: list[dict] | None = None, days: int = 120) -> dict:
    """Strengths and leaks in your trading, each with the numbers behind it."""
    trades = trades if trades is not None else get_trades(conn)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    ts = [t for t in trades if t["close_time"] >= since and not str(t["id"]).startswith("sim:")]
    from src.store import accounts as AC
    areg = AC.registry(conn)
    try:
        from src.analyst.config import get_settings
        use_demo = get_settings(conn).get("learn_from_demo", True)
    except Exception:
        use_demo = True
    demo = [t for t in ts if AC.kind(areg, t.get("account_id")) == "demo"]
    live = [t for t in ts if AC.kind(areg, t.get("account_id")) != "demo"]
    if not use_demo:
        ts = live
    out = {"n": len(ts), "net": _net(ts), "win_rate": _wr(ts), "strengths": [], "leaks": [], "days": days,
           "n_live": len(live), "n_demo": len(demo)}
    if len(ts) < MIN_N:
        return out
    base_wr, base_avg = _wr(ts), _net(ts) / len(ts)

    def group(key):
        g = defaultdict(list)
        for t in ts:
            g[key(t)].append(t)
        return {k: v for k, v in g.items() if len(v) >= MIN_N}

    # sessions
    ses = group(lambda t: _session(_dt(t["open_time"])))
    if len(ses) >= 2:
        best = max(ses.items(), key=lambda kv: _net(kv[1]))
        worst = min(ses.items(), key=lambda kv: _net(kv[1]))
        if _net(best[1]) > 0:
            out["strengths"].append({"id": "session_best", "text": f"{best[0]} is your session: {_wr(best[1]):.0%} wins, {_money(_net(best[1]))} over {len(best[1])} trades.",
                                     "impact": _net(best[1]), "session": best[0]})
        if _net(worst[1]) < 0 and worst[0] != best[0]:
            out["leaks"].append({"id": "session_worst", "session": worst[0], "impact": -_net(worst[1]), "n": len(worst[1]),
                                 "text": f"The {worst[0]} session costs you: {_wr(worst[1]):.0%} wins, {_money(_net(worst[1]))} over {len(worst[1])} trades.",
                                 "rule": f"No trades in the {worst[0]} session today."})
    # instruments
    ins = group(lambda t: t["symbol"])
    if ins:
        best = max(ins.items(), key=lambda kv: _net(kv[1]))
        worst = min(ins.items(), key=lambda kv: _net(kv[1]))
        if _net(best[1]) > 0:
            out["strengths"].append({"id": "sym_best", "symbol": best[0], "impact": _net(best[1]),
                                     "text": f"{best[0]} is where you make money: {_money(_net(best[1]))}, {_wr(best[1]):.0%} wins ({len(best[1])} trades)."})
        if _net(worst[1]) < 0 and worst[0] != best[0]:
            out["leaks"].append({"id": "sym_worst", "symbol": worst[0], "impact": -_net(worst[1]), "n": len(worst[1]),
                                 "text": f"{worst[0]} is bleeding you: {_money(_net(worst[1]))} over {len(worst[1])} trades, {_wr(worst[1]):.0%} wins.",
                                 "rule": f"Leave {worst[0]} alone today unless it's an A-grade Kora plan."})
    # revenge trades
    rv = _revenge(ts)
    if len(rv) >= MIN_N:
        rest = [t for t in ts if t not in rv]
        cost = (_net(rest) / len(rest) if rest else 0) * len(rv) - _net(rv)
        if _wr(rv) < base_wr - 0.05 or _net(rv) < 0:
            out["leaks"].append({"id": "revenge", "impact": max(cost, -_net(rv), 0), "n": len(rv),
                                 "text": f"You re-enter fast after losses: {len(rv)} trades within {REVENGE_MIN} min of a loss, {_wr(rv):.0%} wins, {_money(_net(rv))}.",
                                 "rule": f"After any loss, wait {REVENGE_MIN} minutes before the next trade."})
    # holding losers
    wins, losses = [t for t in ts if t["pnl"] > 0], [t for t in ts if t["pnl"] < 0]
    if len(wins) >= MIN_N and len(losses) >= MIN_N:
        hw, hl = sum(map(_mins, wins)) / len(wins), sum(map(_mins, losses)) / len(losses)
        if hl > hw * 1.5 and hl > 10:
            out["leaks"].append({"id": "hold_losers", "impact": -_net(losses) * 0.25, "n": len(losses), "max_mins": round(hw * 1.5),
                                 "text": f"You hold losers {hl / max(hw, 1):.1f}× longer than winners ({hl:.0f} vs {hw:.0f} min). Hope isn't a strategy.",
                                 "rule": f"Respect the stop. If a trade isn't working after {round(hw * 1.5)} minutes, cut it."})
        aw, al = _net(wins) / len(wins), -_net(losses) / len(losses)
        if al > aw * 1.3:
            out["leaks"].append({"id": "payoff", "impact": (al - aw) * len(losses) * 0.5, "n": len(ts),
                                 "text": f"Your average loss ({_money(al)}) is bigger than your average win ({_money(aw)}). You need {al / (al + aw):.0%} wins just to break even.",
                                 "rule": "Only take trades with at least 2:1 reward-to-risk today, and let winners reach TP1."})
        elif aw >= al * 1.5:
            out["strengths"].append({"id": "payoff_good", "impact": aw * len(wins),
                                     "text": f"You let winners run: average win {_money(aw)} vs average loss {_money(al)}."})
    # sizing up after losses
    up = _upsized_after_loss(ts)
    if len(up) >= 3 and _net(up) < 0:
        out["leaks"].append({"id": "upsize", "impact": -_net(up), "n": len(up),
                             "text": f"You size up after losses ({len(up)} times, {_money(_net(up))}). That's chasing, not trading.",
                             "rule": "Same lot size after a loss. Never bigger."})
    # overtrading days
    per_day = defaultdict(list)
    for t in ts:
        per_day[_local_day(t["open_time"])].append(t)
    if len(per_day) >= 6:
        counts = sorted(len(v) for v in per_day.values())
        cap = max(3, counts[int(len(counts) * 0.6)])
        busy = [t for v in per_day.values() if len(v) > cap for t in v]
        if len(busy) >= MIN_N and _net(busy) < 0:
            out["leaks"].append({"id": "overtrade", "cap": cap, "impact": -_net(busy), "n": len(busy),
                                 "text": f"On days with more than {cap} trades you lose ({_money(_net(busy))} on those days). The best trades come early.",
                                 "rule": f"Maximum {cap} trades today. Pick the best ones."})
    # following Kora's plans
    plans = list_plans(conn, limit=5000)
    if plans:
        on, off = _on_plan(ts, plans)
        if len(on) >= MIN_N and len(off) >= MIN_N:
            if _net(on) / len(on) > _net(off) / len(off):
                out["strengths" if _net(on) > 0 else "leaks"].append({
                    "id": "on_plan", "impact": abs(_net(off)), "n": len(off),
                    "text": f"Trades that matched my plans: {_wr(on):.0%} wins, {_money(_net(on) / len(on))} avg. Off-plan: {_wr(off):.0%}, {_money(_net(off) / len(off))} avg.",
                    "rule": "Only take trades that match a Kora plan or your saved strategy today."})
            else:
                out["strengths"].append({"id": "own_edge", "impact": _net(off),
                                         "text": f"Your own reads beat my plans ({_money(_net(off) / len(off))} vs {_money(_net(on) / len(on))} per trade). I'm learning from you here."})
    # emotions from the journal
    emo = defaultdict(list)
    for t in ts:
        if t.get("emotion"):
            emo[t["emotion"].strip().lower()].append(t)
    emo = {k: v for k, v in emo.items() if len(v) >= 3}
    if emo:
        worst = min(emo.items(), key=lambda kv: _net(kv[1]))
        if _net(worst[1]) < 0:
            out["leaks"].append({"id": "emotion", "emotion": worst[0], "impact": -_net(worst[1]), "n": len(worst[1]),
                                 "text": f"When you log '{worst[0]}', you lose: {_money(_net(worst[1]))} over {len(worst[1])} trades.",
                                 "rule": f"If you feel {worst[0]}, close the platform for 15 minutes before any trade."})
    # what you record in the journal sheet
    from src.analyst import journal as JR
    sheet = [(t, JR.details(t)) for t in ts]
    broke = [t for t, d in sheet if d.get("followed_rules") is False]
    kept = [t for t, d in sheet if d.get("followed_rules") is True]
    if len(broke) >= 3 and len(kept) >= 3:
        if _net(broke) / len(broke) < _net(kept) / len(kept):
            out["leaks"].append({"id": "rules", "impact": max(-_net(broke), 0) + 1, "n": len(broke),
                                 "text": f"When you break your rules: {_wr(broke):.0%} wins, {_money(_net(broke))}. When you follow them: {_wr(kept):.0%}, {_money(_net(kept))}.",
                                 "rule": "Follow every rule today. If a trade needs an exception, it's not your trade."})
        else:
            out["strengths"].append({"id": "rules_info", "impact": 0,
                                     "text": f"Rule-breaking trades have done fine so far ({_money(_net(broke))}), but that's luck until your rules say otherwise."})
    imp = [t for t, d in sheet if d.get("impulses")]
    if len(imp) >= 3 and _net(imp) < 0:
        kinds = sorted({i for _, d in sheet for i in (d.get("impulses") or [])})
        out["leaks"].append({"id": "impulses", "impact": -_net(imp), "n": len(imp),
                             "text": f"Trades you tagged {'/'.join(kinds)}: {len(imp)} trades, {_wr(imp):.0%} wins, {_money(_net(imp))}.",
                             "rule": "If you feel fear, greed or revenge, don't click. Write it in the journal and wait 15 minutes."})
    hi = [t for t, d in sheet if (d.get("confidence") or 0) >= 8]
    lo = [t for t, d in sheet if 0 < (d.get("confidence") or 0) <= 5]
    if len(hi) >= 3 and len(lo) >= 3:
        txt = f"Confidence 8-10: {_wr(hi):.0%} wins; 1-5: {_wr(lo):.0%} wins."
        if _wr(hi) > _wr(lo) + 0.1:
            out["strengths"].append({"id": "conf_good", "impact": max(_net(hi), 0), "text": txt + " Your gut is calibrated: size up only on your 8+ reads."})
        elif _wr(hi) + 0.05 < _wr(lo):
            out["leaks"].append({"id": "overconfidence", "impact": max(-_net(hi), 0) + 1, "n": len(hi),
                                 "text": txt + " High confidence isn't paying. That's overconfidence.",
                                 "rule": "On any trade you rate 8+, wait for one extra confirmation before entering."})
    invalid = [t for t, d in sheet if d.get("setup_valid") is False]
    if len(invalid) >= 3:
        out["leaks"].append({"id": "invalid", "impact": max(-_net(invalid), 0) + 1, "n": len(invalid),
                             "text": f"You took {len(invalid)} trades you yourself marked as invalid setups ({_money(_net(invalid))}).",
                             "rule": "Only valid setups today. Say the setup name out loud before you click."})

    # demo vs live: do you trade differently when the money is real?
    if len(demo) >= MIN_N and len(live) >= MIN_N:
        dw, lw = _wr(demo), _wr(live)
        dh = sum(map(_mins, demo)) / len(demo)
        lh = sum(map(_mins, live)) / len(live)
        txt = (f"Demo vs live: {dw:.0%} vs {lw:.0%} wins, average hold {dh:.0f} vs {lh:.0f} min "
               f"({len(demo)} demo, {len(live)} live trades).")
        if dw - lw >= 0.12:
            out["leaks"].append({"id": "demo_gap", "impact": abs(_net(live)) * 0.3 + 1, "n": len(live),
                                 "text": txt + " You trade better when it isn't real money. That gap is psychology, not strategy.",
                                 "rule": "Trade live exactly like demo today: same size rules, same setups, no extra trades."})
        elif lw >= dw:
            out["strengths"].append({"id": "live_ok", "impact": max(_net(live), 0),
                                     "text": txt + " You hold your standard with real money on the line."})
        else:
            out["strengths"].append({"id": "demo_info", "impact": 0, "text": txt})
    for k in ("strengths", "leaks"):
        out[k].sort(key=lambda x: -x.get("impact", 0))
    out["base_wr"], out["base_avg"] = base_wr, base_avg
    return out


# ------------------------------------------------------------------ what you ask Kora
def log_question(conn, question: str, topic: str | None = None) -> None:
    """Remember what you ask, so Kora can teach and brief around it."""
    d = kv_get(conn, "kora_interactions", {}) or {}
    d["asked"] = d.get("asked", 0) + 1
    if topic:
        d.setdefault("topics", {})[topic] = d.get("topics", {}).get(topic, 0) + 1
    d["recent"] = ([{"q": (question or "")[:160], "topic": topic, "at": datetime.now(timezone.utc).isoformat(timespec="minutes")}]
                   + (d.get("recent") or []))[:40]
    kv_set(conn, "kora_interactions", d)


def interests(conn) -> list[tuple[str, int]]:
    d = kv_get(conn, "kora_interactions", {}) or {}
    return sorted((d.get("topics") or {}).items(), key=lambda kv: -kv[1])


def alert_follow_through(conn, trades: list[dict] | None = None) -> dict:
    """Of Kora's setup alerts, how many did you act on (a trade on that instrument+direction within 3h) - and how did they do."""
    trades = trades if trades is not None else get_trades(conn)
    try:
        rows = conn.execute("SELECT dedupe_key, sent_at FROM alerts_sent WHERE dedupe_key LIKE 'setup:%'").fetchall()
    except Exception:
        rows = []
    acted, results = 0, []
    from src.analyst.config import by_code
    cat = by_code()
    for r in rows:
        parts = r["dedupe_key"].split(":")
        if len(parts) < 4:
            continue
        code, direction = parts[1], parts[3]
        sym = (cat.get(code) or {}).get("symbol", code)
        at = _dt(r["sent_at"])
        hit = [t for t in trades if t["symbol"] == sym and ("long" if t["direction"] in ("buy", "long") else "short") == direction
               and timedelta(0) <= _dt(t["open_time"]) - at <= timedelta(hours=3)]
        if hit:
            acted += 1
            results.append(_net(hit))
    return {"alerts": len(rows), "acted": acted, "net": sum(results), "won": sum(1 for x in results if x > 0)}


# ------------------------------------------------------------------ Kaizen: one thing, every day
GENERIC = [
    {"id": "journal", "text": "Journal every trade today: the emotion and one line on why you took it. I learn from it, and so do you.",
     "rule": "Journal every trade today (emotion + one line why)."},
    {"id": "rr2", "text": "Only take trades with at least 2:1 reward-to-risk. If the target isn't twice the stop, it's a skip.",
     "rule": "2:1 minimum on every trade today."},
    {"id": "plan_first", "text": "Write entry, stop and target before you click. No plan, no trade.",
     "rule": "Plan (entry, SL, TP) written before every trade today."},
]


def _kept(focus: dict, day_trades: list[dict], all_trades: list[dict]) -> bool | None:
    """Did you keep yesterday's focus? None = no trades that day (nothing to judge)."""
    if not day_trades:
        return None
    fid = focus.get("id")
    if fid == "revenge":
        rv = _revenge(all_trades)
        return not any(t in rv for t in day_trades)
    if fid == "session_worst":
        return not any(_session(_dt(t["open_time"])) == focus.get("session") for t in day_trades)
    if fid == "sym_worst":
        return not any(t["symbol"] == focus.get("symbol") for t in day_trades)
    if fid == "overtrade":
        return len(day_trades) <= (focus.get("cap") or 3)
    if fid == "upsize":
        return not any(t in _upsized_after_loss(all_trades) for t in day_trades)
    if fid == "hold_losers":
        return all(_mins(t) <= (focus.get("max_mins") or 9e9) for t in day_trades if t["pnl"] < 0)
    if fid == "journal":
        from src.analyst import journal as JR
        return all(JR.completeness(t) >= 0.6 or t.get("notes") for t in day_trades)
    if fid in ("rules", "invalid", "impulses", "overconfidence"):
        from src.analyst import journal as JR
        ds = [JR.details(t) for t in day_trades]
        if fid == "rules":
            return all(d.get("followed_rules") is not False for d in ds) if any(d for d in ds) else None
        if fid == "invalid":
            return all(d.get("setup_valid") is not False for d in ds) if any(d for d in ds) else None
        if fid == "impulses":
            return not any(d.get("impulses") for d in ds) if any(d for d in ds) else None
        return None
    if fid == "payoff" or fid == "rr2":
        losses = [t for t in day_trades if t["pnl"] < 0]
        wins = [t for t in day_trades if t["pnl"] > 0]
        return not losses or (bool(wins) and _net(wins) >= -_net(losses))
    return None


def daily(conn, today: date | None = None, trades: list[dict] | None = None) -> dict:
    """Today's Kaizen state: yesterday judged, today's focus chosen, streak. Idempotent per day."""
    today = today or datetime.now().astimezone().date()
    trades = trades if trades is not None else get_trades(conn)
    k = kv_get(conn, "kaizen", {}) or {}
    days = k.get("days") or []
    if days and days[-1]["date"] == today.isoformat():
        return _state(conn, k)
    # judge every unjudged day up to yesterday
    for d in days:
        if d.get("kept") is None and d["date"] < today.isoformat() and not d.get("judged"):
            dt = [t for t in trades if _local_day(t["open_time"]) == d["date"]]
            d["kept"], d["judged"], d["trades"] = _kept(d, dt, trades), True, len(dt)
    prof = profile(conn, trades)
    leaks = [l for l in prof["leaks"] if l.get("rule")]
    last = days[-1] if days else None
    # Kaizen progression: keep working a habit until it's held 3 trading days running, then move to the next
    recent = [d for d in days if d.get("id") == (last or {}).get("id") and d.get("kept") is not None][-3:]
    mastered = last and len(recent) == 3 and all(d["kept"] for d in recent)
    pick = None
    if last and not mastered:
        pick = next((l for l in leaks if l["id"] == last["id"]), None) or next((g for g in GENERIC if g["id"] == last["id"]), None)
    if pick is None:
        done = {d["id"] for d in days[-9:] if d.get("kept")}
        pick = next((l for l in leaks if l["id"] not in done), None) or (leaks[0] if leaks else None)
        if pick is None:
            used = [d["id"] for d in days[-len(GENERIC):]]
            pick = next((g for g in GENERIC if g["id"] not in used), GENERIC[len(days) % len(GENERIC)])
    entry = {"date": today.isoformat(), "id": pick["id"], "rule": pick["rule"], "why": pick.get("text", ""),
             **{x: pick[x] for x in ("session", "symbol", "cap", "max_mins", "emotion") if x in pick}}
    days.append(entry)
    k["days"] = days[-400:]
    kv_set(conn, "kaizen", k)
    snapshot_kora(conn)
    return _state(conn, k)


def _state(conn, k: dict) -> dict:
    days = k.get("days") or []
    today = days[-1] if days else None
    judged = [d for d in days[:-1] if d.get("kept") is not None]
    streak = 0
    for d in reversed(days[:-1]):
        if d.get("kept") is None:
            continue          # no-trade days don't break a streak
        if not d["kept"]:
            break
        streak += 1
    kept_n = sum(1 for d in judged if d["kept"])
    yday = next((d for d in reversed(days[:-1])), None)
    return {"today": today, "yesterday": yday, "streak": streak, "kept": kept_n, "judged": len(judged),
            "compound": round((1.01 ** kept_n - 1) * 100, 1), "history": days[-30:]}


# ------------------------------------------------------------------ Kora's own Kaizen
def kora_stats(conn) -> dict:
    plans = [p for p in list_plans(conn, limit=10000) if p["status"] in ("won", "lost", "expired") and p.get("result_r") is not None]
    plans.sort(key=lambda p: p.get("resolved_at") or p["created_at"])
    last, prev = plans[-30:], plans[-60:-30]

    def s(ps):
        return {"n": len(ps), "hit": sum(1 for p in ps if p["status"] == "won") / len(ps) if ps else None,
                "avg_r": sum(p["result_r"] for p in ps) / len(ps) if ps else None}
    lab = kv_get(conn, "paper_account") or {}
    return {"all": s(plans), "last30": s(last), "prev30": s(prev), "paper": lab.get("balance"), "paper_start": lab.get("start")}


def snapshot_kora(conn) -> None:
    hist = kv_get(conn, "kaizen_kora", []) or []
    today = datetime.now().astimezone().date().isoformat()
    if hist and hist[-1]["date"] == today:
        return
    st = kora_stats(conn)
    hist.append({"date": today, "plans": st["all"]["n"], "hit": st["all"]["hit"], "avg_r": st["all"]["avg_r"], "paper": st["paper"]})
    kv_set(conn, "kaizen_kora", hist[-400:])


def kora_progress(conn) -> dict:
    """How Kora is improving: recent vs earlier plans, and what she changed about herself this week."""
    st = kora_stats(conn)
    out = {**st, "changes": []}
    a, b = st["last30"], st["prev30"]
    if a["n"] >= 5 and b["n"] >= 5:
        out["delta_r"] = a["avg_r"] - b["avg_r"]
        out["delta_hit"] = a["hit"] - b["hit"]
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    tr = kv_get(conn, "trained_at")
    if tr and tr >= week:
        out["changes"].append("recalibrated my confidence on the latest plan results")
    off = kv_get(conn, "auto_disabled") or {}
    for code, setups in (off.items() if isinstance(off, dict) else []):
        if setups:
            out["changes"].append(f"switched off {', '.join(setups) if isinstance(setups, list) else setups} on {code} after they underperformed")
    best = kv_get(conn, "best_policy")
    if best:
        out["changes"].append(f"now favour '{best['name']}' trade management ({best['expectancy']:+.2f}R in paper tests)")
    res = kv_get(conn, "research") or {}
    if (res.get("ran_at") or "") >= week:
        out["changes"].append("re-tested every strategy family on fresh data")
    return out


# ------------------------------------------------------------------ one-line forms for the brief / chat / dashboard
def advice_lines(conn, trades: list[dict] | None = None) -> dict:
    trades = trades if trades is not None else get_trades(conn)
    st = daily(conn, trades=trades)
    prof = profile(conn, trades)
    kp = kora_progress(conn)
    fol = alert_follow_through(conn, trades)
    lines = {"focus": None, "yesterday": None, "learned": [], "kora": [], "interest": None}
    t = st["today"]
    if t:
        generic = any(g["id"] == t["id"] for g in GENERIC)
        lines["focus"] = t["why"] if generic else f"{t['rule']} Why: {t['why']}"
    y = st["yesterday"]
    if y:
        verdict = {True: "kept ✓", False: "broken ✗", None: "no trades"}[y.get("kept")]
        lines["yesterday"] = f"Yesterday's focus ({y['rule'].rstrip('.')}): {verdict} · streak {st['streak']} day{'s' if st['streak'] != 1 else ''}" \
                             + (f" · {st['kept']} days kept = {st['compound']:+.1f}% compounded" if st["kept"] else "")
    if prof["strengths"]:
        lines["learned"].append("Strength: " + prof["strengths"][0]["text"])
    if len(prof["leaks"]) > 1:
        lines["learned"].append("Also watching: " + prof["leaks"][1]["text"])
    if fol["acted"]:
        lines["learned"].append(f"You've acted on {fol['acted']} of my {fol['alerts']} setup alerts: {fol['won']} won, {_money(fol['net'])} net.")
    if prof["n"] < MIN_N:
        lines["learned"].append(f"I've seen {prof['n']} closed trades in the last {prof['days']} days. I need {MIN_N}+ to call your habits honestly.")
    a = kp["last30"]
    if a["n"]:
        s = f"My last {a['n']} plan{'s' if a['n'] != 1 else ''}: {a['hit']:.0%} hit TP1, {a['avg_r']:+.2f}R avg"
        if kp.get("delta_r") is not None:
            s += f" ({kp['delta_r']:+.2f}R vs the 30 before)"
        lines["kora"].append(s + ".")
    if kp.get("paper") is not None and kp.get("paper_start"):
        lines["kora"].append(f"Paper account {_money(kp['paper'])} ({(kp['paper'] / kp['paper_start'] - 1) * 100:+.1f}%).")
    if kp["changes"]:
        lines["kora"].append("This week I " + "; ".join(kp["changes"][:2]) + ".")
    tops = interests(conn)
    if tops:
        lines["interest"] = tops[0][0]
    return lines


def context_for_llm(conn) -> dict:
    """Compact profile for Claude, so every answer knows who it's talking to."""
    trades = get_trades(conn)
    prof = profile(conn, trades)
    st = daily(conn, trades=trades)
    return {"trader_profile": {"trades_120d": prof["n"], "win_rate": round(prof["win_rate"], 2), "net": round(prof["net"], 2),
                               "strengths": [s["text"] for s in prof["strengths"][:3]], "leaks": [l["text"] for l in prof["leaks"][:3]]},
            "todays_focus": (st["today"] or {}).get("rule"), "streak_days": st["streak"],
            "asks_most_about": [t for t, _ in interests(conn)[:3]]}


def trade_flags(trade: dict, trades: list[dict]) -> list[str]:
    """Habit flags on one trade, for journal reviews."""
    out = []
    if trade in _revenge(trades):
        out.append(f"Opened within {REVENGE_MIN} min of a losing trade (a revenge-trade pattern).")
    if trade in _upsized_after_loss(trades):
        out.append("Size went up straight after a loss.")
    same_day = [t for t in trades if _local_day(t["open_time"]) == _local_day(trade["open_time"])]
    if len(same_day) >= 6:
        out.append(f"One of {len(same_day)} trades that day; quality drops when the count climbs.")
    return out


_TOPIC_WORDS = {"fvg": "fair value gaps", "fair value": "fair value gaps", "order block": "order blocks", "bos": "break of structure",
                "choch": "change of character", "liquidity": "liquidity", "sweep": "liquidity", "supply": "supply & demand",
                "demand": "supply & demand", "stop": "stops & risk", "risk": "stops & risk", "lot": "position sizing",
                "size": "position sizing", "rsi": "indicators", "ema": "indicators", "stoch": "indicators", "news": "news",
                "scalp": "trade styles", "swing": "trade styles", "entry": "entries", "exit": "exits", "tp": "exits"}


def topic_of(question: str) -> str | None:
    q = (question or "").lower()
    for w, t in _TOPIC_WORDS.items():
        if re.search(r"\b" + re.escape(w), q):
            return t
    return None
