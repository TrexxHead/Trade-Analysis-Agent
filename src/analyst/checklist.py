"""Setup checklists for the gold and silver entry models: what is met right now, step by step.

Model A (4H sweep -> 15m break of structure -> fair value gap) is shown one step at a time, with the same rules
as src/analyst/smc.py: a swing is known only once the two candles after it have closed, a sweep is a wick beyond
the 4H candle's extreme without a close through it, and the gap is a three-candle imbalance after the break.
Model D (your 5 AM New York 4H zone) uses smc.zone_today, so the chart and the live scan say the same thing.
A session step says whether London or New York is open.

Only finished candles count: the forming one is dropped before anything is checked. This is a reading aid. It
never makes a decision, an alert or an order, and a full checklist is not evidence that the setup has an edge.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.analyst import smc

MET, NOT, WAIT = "met", "not_met", "waiting"
MARKETS = ("XAUUSD", "XAGUSD")


def _step(key: str, title: str, state: str, why: str, at: str | None = None) -> dict:
    return {"key": key, "title": title, "state": state, "why": why, "at": at}


def finished(candles: list[dict], tf_seconds: int, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = list(candles)
    while out and datetime.fromisoformat(out[-1]["time"]).astimezone(timezone.utc) + timedelta(seconds=tf_seconds) > now:
        out.pop()
    return out


def model_a(c15: list[dict], sweep_window: int = 16, bos_window: int = 12) -> list[dict]:
    """Progress of the newest Model A attempt on finished 15m candles (oldest first)."""
    if len(c15) < 40:
        return [_step("a_data", "Enough 15m history", NOT, "Needs at least 40 finished 15m candles.")]
    T = smc._times(c15)
    hs, ls = smc._swings(c15)
    buckets, cur = [], None
    for i, t in enumerate(T):
        b = t.replace(minute=0, second=0, microsecond=0) - timedelta(hours=t.hour % 4)
        if cur is None or b != cur[0]:
            if cur:
                buckets.append(cur)
            cur = [b, i, i]
        else:
            cur[2] = i
    if cur:
        buckets.append(cur)
    full = [b for b in buckets if b[2] - b[1] >= 12 and b[2] < len(c15) - 1]
    if not full:
        return [_step("a_4h", "A finished 4H candle", WAIT, "The first complete 4H candle hasn't closed yet.")]
    b0, i0, i1 = full[-1]
    o, cl = c15[i0]["open"], c15[i1]["close"]
    H, L = max(x["high"] for x in c15[i0:i1 + 1]), min(x["low"] for x in c15[i0:i1 + 1])
    if cl == o:
        return [_step("a_4h", "4H candle with a direction", NOT, "The last 4H candle closed where it opened.", b0.isoformat())]
    sign = 1 if cl > o else -1
    lvl = L if sign > 0 else H
    side, word = ("low", "bullish") if sign > 0 else ("high", "bearish")
    steps = [_step("a_4h", "4H candle with a direction", MET,
                   f"The {b0:%H:%M} UTC 4H candle closed {word}: its {side} at {lvl:.5g} is the liquidity to sweep.", b0.isoformat())]
    sweep = None
    end = min(len(c15), i1 + 1 + sweep_window)
    for s in range(i1 + 1, end):
        k = c15[s]
        if sign * (k["close"] - lvl) < 0:
            steps.append(_step("a_sweep", "Sweep of the 4H " + side, NOT,
                               f"A 15m candle closed through {lvl:.5g} at {T[s]:%H:%M} UTC: that is a breakdown, not a sweep.", k["time"]))
            return steps
        if (k["low"] < lvl) if sign > 0 else (k["high"] > lvl):
            sweep = s
            break
    if sweep is None:
        left = i1 + 1 + sweep_window - len(c15)
        steps.append(_step("a_sweep", "Sweep of the 4H " + side, WAIT if left > 0 else NOT,
                           f"No 15m wick beyond {lvl:.5g} yet" + (f" ({left} more 15m candles allowed)." if left > 0 else "; the window has passed.")))
        return steps
    steps.append(_step("a_sweep", "Sweep of the 4H " + side, MET,
                       f"A 15m wick went beyond {lvl:.5g} at {T[sweep]:%H:%M} UTC and closed back inside.", c15[sweep]["time"]))
    st = smc._last_known(hs if sign > 0 else ls, sweep, after=i0 - 8)
    level = st[1] if st else (max(x["high"] for x in c15[max(0, sweep - 6):sweep]) if sign > 0 else min(x["low"] for x in c15[max(0, sweep - 6):sweep]))
    bos = None
    for j in range(sweep + 1, min(len(c15), sweep + 1 + bos_window)):
        if sign * (c15[j]["close"] - lvl) < 0:
            steps.append(_step("a_bos", "15m break of structure", NOT, f"Price closed back through {lvl:.5g} before breaking structure.", c15[j]["time"]))
            return steps
        if sign * (c15[j]["close"] - level) > 0:
            bos = j
            break
    if bos is None:
        left = sweep + 1 + bos_window - len(c15)
        steps.append(_step("a_bos", "15m break of structure", WAIT if left > 0 else NOT,
                           f"Needs a 15m close {'above' if sign > 0 else 'below'} {level:.5g} (the last confirmed swing)"
                           + (f"; {left} more 15m candles allowed." if left > 0 else "; the window has passed.")))
        return steps
    steps.append(_step("a_bos", "15m break of structure", MET, f"A 15m candle closed beyond {level:.5g} at {T[bos]:%H:%M} UTC.", c15[bos]["time"]))
    fvg = None
    for j in range(min(len(c15) - 1, bos + 1), sweep, -1):
        if j - 2 < sweep - 1:
            break
        if sign > 0 and c15[j - 2]["high"] < c15[j]["low"]:
            fvg = (c15[j - 2]["high"], c15[j]["low"], j)
            break
        if sign < 0 and c15[j - 2]["low"] > c15[j]["high"]:
            fvg = (c15[j]["high"], c15[j - 2]["low"], j)
            break
    if fvg:
        steps.append(_step("a_fvg", "Fair value gap from the break", MET, f"Gap {fvg[0]:.5g}-{fvg[1]:.5g}: the model's limit sits in it.", c15[fvg[2]]["time"]))
    else:
        steps.append(_step("a_fvg", "Fair value gap from the break", WAIT if bos >= len(c15) - 2 else NOT,
                           "The break left no three-candle gap" + (" yet (it can complete one candle after the break)." if bos >= len(c15) - 2 else ".")))
    return steps


def session_step(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        ln, ny = now.astimezone(ZoneInfo("Europe/London")), now.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        ln, ny = now, now - timedelta(hours=5)
    open_ = []
    if ln.weekday() < 5 and (8, 0) <= (ln.hour, ln.minute) < (16, 30):
        open_.append("London")
    if ny.weekday() < 5 and (8, 0) <= (ny.hour, ny.minute) < (17, 0):
        open_.append("New York")
    if open_:
        return _step("session", "London or New York session", MET, " and ".join(open_) + " open now.", now.isoformat(timespec="minutes"))
    return _step("session", "London or New York session", NOT, f"Neither is open ({ny:%H:%M} New York). London opens 08:00 London time, New York 08:00 New York time.")


def build(code: str, c15: list[dict], now: datetime | None = None) -> dict:
    """Checklists for one market from its 15m candles (finished bars only)."""
    code = code.upper()
    if code not in MARKETS:
        return {"code": code, "supported": False, "text": "The entry-model checklists are built for gold and silver (XAUUSD, XAGUSD)."}
    now = now or datetime.now(timezone.utc)
    bars = finished(c15, 900, now)
    a = model_a(bars) + [session_step(now)]
    z = smc.zone_today(bars, {"model": "D"}) if bars else None
    d_state = MET if z and z.get("state") == "bias" else WAIT if not z or z.get("state") == "forming" else NOT
    d = [_step("d_zone", "5 AM New York 4H zone", MET if z and z.get("zone") else WAIT, (z or {}).get("text") or "Waiting for data."),
         _step("d_bias", "A 4H close outside the zone", d_state, {"bias": f"Bias: {(z or {}).get('bias')}.", "inside": "No 4H close outside it yet.",
                                                                   "forming": "The zone candle hasn't closed."}.get((z or {}).get("state"), "Waiting for data."))]
    last = bars[-1]["time"] if bars else None
    return {"code": code, "supported": True, "known_at": last, "informational": True,
            "models": [{"id": "A", "name": smc.MODELS["A"], "steps": a, "met": sum(s["state"] == MET for s in a), "of": len(a)},
                       {"id": "D", "name": smc.MODELS["D"], "steps": d, "met": sum(s["state"] == MET for s in d), "of": len(d)}],
            "note": "A reading aid: finished 15m candles only. It never makes a decision, an alert or an order, and a full "
                    "checklist is not evidence of an edge: in the XAUUSD multi-timeframe study no part of these models "
                    "survived testing after costs (Research)."}
