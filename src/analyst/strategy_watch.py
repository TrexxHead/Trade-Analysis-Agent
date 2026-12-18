"""Kora scans YOUR strategies - every saved strategy, on every instrument it's
assigned to (or your whole watchlist if you didn't pick any) - each cycle.

For every strategy x instrument she records:
  * its live state ("14 EMA above 50 EMA since 3 candles, zone 72")
  * any signal, with Kora's honest feedback on it: does her own read agree,
    does it pay 2:1, is price in a bad spot, what has this exact strategy
    done on this instrument in the backtest and live so far
  * every signal is forward-tested like Kora's own plans (won / lost /
    expired / not filled), so you get a real live record per strategy

This runs whatever the per-instrument mode is ('kora' / 'mine' / 'both');
the mode only decides whose plans lead the board.
"""
from __future__ import annotations

from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

STATE = "strategy_watch"
SIGNALS = "strategy_signals"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def targets(settings: dict, watchlist: list[str], extra: list[dict] | None = None) -> list[tuple[dict, str]]:
    """(strategy, instrument code) pairs to scan. `extra` = Kora's own (autopilot) strategies."""
    from src.analyst import strategies as ST
    out = []
    for st in ST.saved(settings) + list(extra or []):
        codes = st.get("instruments") or [c for c in watchlist if (ST.active_for(settings, c) or {}).get("id") == st["id"]] or watchlist
        out += [(st, c) for c in codes if c in watchlist]
    return out


def needed_timeframes(settings: dict, watchlist: list[str], extra: list[dict] | None = None) -> dict[str, dict[str, int]]:
    """{code: {tf: bars}} so the cycle fetches what your strategies need."""
    from src.analyst import strategies as ST
    need: dict[str, dict[str, int]] = {}
    for st, code in targets(settings, watchlist, extra):
        tf = st["params"].get("entry_tf", "M15")
        need.setdefault(code, {})[tf] = max(need.get(code, {}).get(tf, 0), ST.bars_needed(st))
    return need


def feedback(conn, st: dict, code: str, sig: dict, rep: dict | None, settings: dict) -> list[str]:
    """Kora's honest read on one of your strategy's signals."""
    from src.analyst import style as SY
    out = []
    want = "Bullish" if sig["direction"] == "long" else "Bearish"
    if rep:
        if rep.get("bias") == want:
            out.append(f"Agrees with my read ({rep['bias'].lower()}, conviction {rep['confidence']}).")
        elif rep.get("bias") == "Neutral":
            out.append("My read is neutral, so the trend gives you no extra help here.")
        else:
            out.append(f"Against my read ({rep['bias'].lower()}, conviction {rep['confidence']}). You're fighting the bigger picture; size down or skip.")
        mine = next((c for c in rep.get("candidates") or [] if c.get("source") != "mine" and c["direction"] == sig["direction"]), None)
        if mine:
            out.append(f"I have a {mine['grade']}-grade {mine['setup_name'].lower()} the same way: confluence.")
        loc = SY.why_no_entry({**rep, "candidates": [], "bias": want})
        out += [x for x in loc if "selling low" in x or "buying high" in x or "stretched" in x][:1]
    rr = SY.best_rr(sig) if sig.get("rr2") or sig.get("rr1") else 2.0
    min_rr = settings.get("min_rr", 2.0)
    if sig.get("rr2") is None and sig.get("tp2") and sig.get("stop"):
        rr = abs(sig["tp2"] - sig["entry"]) / (abs(sig["entry"] - sig["stop"]) or 1)
    if rr < min_rr:
        out.append(f"Its targets pay {rr:.1f}R; aim for {min_rr:g}R at {SY.rr_target(sig, min_rr):,.{rep.get('digits', 2) if rep else 2}f} or skip.")
    bt = ((kv_get(conn, "strategy_bt", {}) or {}).get(st["id"]) or {}).get(code) or {}
    best = bt.get("best") or {}
    p = st["params"]
    mine_g = next((g for g in bt.get("grid") or [] if g.get("htf") == p.get("htf", "none") and g.get("exit") == p.get("exit")), None)
    if mine_g and mine_g["all"]["n"]:
        a = mine_g["all"]
        d = mine_g.get(sig["direction"]) or {}
        side = f" ({'buys' if sig['direction'] == 'long' else 'sells'} {d['expectancy']:+.2f}R over {d['n']})" if d.get("n", 0) >= 5 else ""
        out.append(f"Backtest on {code}: {a['expectancy']:+.2f}R per trade over {a['n']}{side}.")
        if a["expectancy"] < 0:
            out.append("It has lost money in the backtest as set up. Treat this as a test, not a trade.")
    if best and mine_g and (best["htf"], best["exit"]) != (mine_g["htf"], mine_g["exit"]) and best["all"]["expectancy"] > mine_g["all"]["expectancy"] + 0.1:
        out.append(f"Better exit in testing: {best['exit_name'].lower()} ({best['all']['expectancy']:+.2f}R vs {mine_g['all']['expectancy']:+.2f}R).")
    rec = record(conn, st["id"], code)
    if rec["n"]:
        out.append(f"Live so far: {rec['n']} signals, {rec['won']} won, {rec['avg_r']:+.2f}R avg.")
    return out


def scan(conn, candles: dict, reps: dict, settings: dict, stats: dict, watchlist: list[str], cat: dict,
         extra: list[dict] | None = None) -> list[dict]:
    """Scan every strategy x instrument; returns NEW signals (with feedback) since the last scan."""
    from src.analyst import strategies as ST
    state = kv_get(conn, STATE, {}) or {}
    sigs = kv_get(conn, SIGNALS, []) or []
    fresh = []
    seen = set()
    for st, code in targets(settings, watchlist, extra):
        meta = cat.get(code)
        if not meta:
            continue
        tf = st["params"].get("entry_tf", "M15")
        c = _with_forming((candles.get(code) or {}).get(tf) or [], tf)
        key = f"{st['id']}|{code}"
        seen.add(key)
        if len(c) < 60:
            state[key] = {"strategy": st["id"], "name": st["name"], "code": code, "tf": tf, "at": _now(), "ok": False,
                          "text": f"waiting for {tf} candles"}
            continue
        try:
            live = ST.live_state(c, st, meta)
            cands = ST.live_candidates(c, st, meta, stats)
        except Exception as e:
            state[key] = {"strategy": st["id"], "name": st["name"], "code": code, "tf": tf, "at": _now(), "ok": False, "text": f"error: {e}"}
            continue
        sig = cands[0] if cands else None
        prev = (state.get(key) or {}).get("signal")
        entry = {"strategy": st["id"], "name": st["name"], "code": code, "tf": tf, "at": _now(), "ok": True, "text": live.get("text", ""),
                 "signal": None}
        if sig:
            entry["signal"] = {k: sig.get(k) for k in ("direction", "entry", "stop", "tp1", "tp2", "confidence", "exit_rule", "setup_name")}
            entry["signal"]["bar"] = c[-1]["time"]
            entry["signal"]["signal_bar"] = c[-2]["time"]   # the finished bar the rules were evaluated on
            is_new = not prev or prev.get("direction") != sig["direction"] or prev.get("bar") != c[-1]["time"] and \
                abs((prev.get("entry") or 0) - sig["entry"]) > abs(sig["entry"] - sig["stop"]) * 0.5
            if is_new:
                fb = feedback(conn, st, code, sig, reps.get(code), settings)
                entry["signal"]["feedback"] = fb
                sigs.append({"id": f"{key}|{c[-1]['time']}", "strategy": st["id"], "name": st["name"], "code": code, "tf": tf,
                             "direction": sig["direction"], "entry": sig["entry"], "stop": sig["stop"], "tp1": sig["tp1"],
                             "tp2": sig.get("tp2"), "entry_type": "market", "created_at": c[-1]["time"], "status": "open", "r": None,
                             "digits": meta.get("digits", 2), "feedback": fb, **_engine_tags(conn, code, c, sig)})
                fresh.append({**entry, "signal": {**entry["signal"], "feedback": fb}})
            else:
                entry["signal"]["feedback"] = prev.get("feedback", [])
        state[key] = entry
    state = {k: v for k, v in state.items() if k in seen}
    kv_set(conn, STATE, state)
    kv_set(conn, SIGNALS, sigs[-2000:])
    return fresh


def _with_forming(c: list[dict], tf: str) -> list[dict]:
    """Strategy code evaluates c[-2] and treats c[-1] as the bar still forming (K06). If the feed's last bar has in
    fact finished, add a placeholder for the next bar (same price, opening when the last one closed) so the newest
    finished bar is the one evaluated and the signal is stamped with the moment it became known."""
    from datetime import timedelta
    from src.ingest.quality import TF_MIN, _t, closed_bars
    if not c:
        return c
    fin, fb = closed_bars(c, tf)
    if fb is not None:
        return c
    last = fin[-1]
    nxt = (_t(last["time"]) + timedelta(minutes=TF_MIN.get(tf, 60))).isoformat()
    return c + [{"time": nxt, "open": last["close"], "high": last["close"], "low": last["close"], "close": last["close"],
                 "placeholder": True}]


def _engine_tags(conn, code: str, c: list[dict], sig: dict) -> dict:
    """What the shared simulator needs to resolve this signal honestly: the spread and ATR seen now and
    the time the signal became known (the open of the bar after the closed signal bar)."""
    from src.sim.engine import ENGINE_VERSION
    from src.store.db import get_quotes
    q = get_quotes(conn).get(code) or {}
    spr = (q["ask"] - q["bid"]) if q.get("ask") and q.get("bid") and q["ask"] >= q["bid"] else None
    trs = [max(b["high"] - b["low"], abs(b["high"] - a["close"]), abs(b["low"] - a["close"])) for a, b in zip(c[-16:-1], c[-15:])]
    return {"engine_version": ENGINE_VERSION, "known_at": c[-1]["time"], "spread_at_signal": spr,
            "atr_at_signal": (sum(trs) / len(trs)) if trs else None}


def resolve(conn, candles: dict) -> list[dict]:
    """Forward-test open strategy signals on the candles of their own timeframe (engine-versioned
    signals on the shared simulator; older ones on the legacy resolver, marked incompatible)."""
    from src.analyst.calibration import resolve_plan
    from src.governance import forward as FWD
    sigs = kv_get(conn, SIGNALS, []) or []
    done = []
    for s in sigs:
        if s["status"] != "open":
            continue
        c = (candles.get(s["code"]) or {}).get(s["tf"])
        if not c:
            continue
        if s.get("engine_version"):
            o = FWD.resolve(c, s)
            if o:
                FWD.apply_to_signal(s, o)
                done.append(s)
            continue
        res = resolve_plan(c, s["created_at"], s)
        if res:
            s["status"], s["r"] = res
            s["resolved_at"] = _now()
            done.append(s)
    if done:
        kv_set(conn, SIGNALS, sigs)
    return done


def record(conn, strategy_id: str, code: str | None = None, since: str | None = None) -> dict:
    sigs = [s for s in kv_get(conn, SIGNALS, []) or [] if s["strategy"] == strategy_id and (not code or s["code"] == code)
            and (not since or s["created_at"] >= since)]
    closed = [s for s in sigs if s["status"] in ("won", "lost", "expired") and s.get("r") is not None]
    return {"signals": len(sigs), "n": len(closed), "won": sum(1 for s in closed if s["status"] == "won"),
            "avg_r": sum(s["r"] for s in closed) / len(closed) if closed else 0.0, "open": sum(1 for s in sigs if s["status"] == "open")}


def message(entry: dict, html: bool = True) -> str:
    from src.analyst.notify import esc
    s = entry["signal"]
    d = 5 if s["entry"] < 10 else 2
    b = (lambda x: f"<b>{x}</b>") if html else (lambda x: x)
    side = "BUY" if s["direction"] == "long" else "SELL"
    entry_s, stop_s = f"{s['entry']:,.{d}f}", f"{s['stop']:,.{d}f}"
    lines = [f"🧪 {b('YOUR STRATEGY · ' + esc(entry['name']))}",
             f"{b(entry['code'] + ' ' + side)} on {entry['tf']} · setup score {s['confidence']}",
             f"Entry {b(entry_s)} · SL {b(stop_s)} · TP1 {s['tp1']:,.{d}f}"
             + (f" · TP2 {s['tp2']:,.{d}f}" if s.get("tp2") else ""),
             f"Exit plan: {esc(s.get('exit_rule') or '')}", "", b("Kora's take:")]
    lines += [f"• {esc(x)}" for x in s.get("feedback") or []]
    lines.append("<i>Your strategy, your decision.</i>" if html else "Your strategy, your decision.")
    return "\n".join(lines)
