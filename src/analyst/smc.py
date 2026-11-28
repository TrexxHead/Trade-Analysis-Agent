"""Structure-based entry models for XAUUSD / XAGUSD (from the TikTok document):

  A  4H sweep -> 15m break of structure -> limit in the 15m fair value gap
  B  New York "one box": first 15 minutes after 9:30 (or the 8:20 COMEX open),
     first 5m close outside -> limit on the retest of the broken edge
  C  Daily open -> 1H liquidity sweep beyond the open -> 1H break of structure
     -> limit in the zone between the break level and the open

Everything is causal (a swing high is only "known" once the candles after it
have closed), every entry is a limit order that must actually be touched,
orders are cancelled if price reaches the target first or the setup goes
stale, the stop is checked before the target, a target can't be hit on the
fill candle, and the spread is charged. The creators gave no stop rules for A
and C, so the natural one is used (beyond the sweep wick) - it's a parameter.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.analyst import ta

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:  # Windows without the tzdata package
    NY = None

MODELS = {"A": "4H sweep + 15m BOS + FVG", "B": "NY one-box opening range", "C": "Daily open sweep + 1H BOS"}
MODEL_TF = {"A": "M15", "B": "M5", "C": "H1"}
EXITS = {"target": "The model's own target", "fixed_2r": "Take profit at 2R", "scale": "Half at the model's target, rest to the next level (breakeven after)"}

DEFAULTS = {
    "A": {"sweep_window": 16, "bos_window": 12, "fvg_entry": "top", "min_rr": 1.0, "fill_bars": 16, "max_hold": 48, "exit": "target"},
    "B": {"box_time": "09:30", "box_minutes": 15, "valid_until": "12:00", "stop_mode": "mid", "target_mode": "level",
          "min_rr": 1.0, "max_hold": 78, "exit": "target"},
    "C": {"day_start_utc": 0, "bias": "prev_day", "entry_frac": 0.5, "min_rr": 1.0, "max_hold": 24, "exit": "target"},
}
# For the Build & test form
SCHEMA = {
    "A": [("sweep_window", "Sweep must happen within (15m candles)", "int"), ("bos_window", "BOS within (candles after sweep)", "int"),
          ("fvg_entry", "Entry in the FVG", ["top", "mid"]), ("min_rr", "Minimum reward:risk", "float"),
          ("fill_bars", "Cancel if not filled after (candles)", "int"), ("max_hold", "Max hold (candles)", "int")],
    "B": [("box_time", "Box starts (New York time)", ["09:30", "08:20"]), ("box_minutes", "Box length (minutes)", "int"),
          ("valid_until", "No new entries after (New York)", "str"), ("stop_mode", "Stop", ["mid", "opposite", "atr"]),
          ("target_mode", "Target", ["level", "2r"]), ("min_rr", "Minimum reward:risk", "float"), ("max_hold", "Max hold (5m candles)", "int")],
    "C": [("day_start_utc", "Day starts at (UTC hour; broker server midnight)", "int"), ("bias", "Daily bias", ["prev_day", "ema", "both"]),
          ("entry_frac", "Entry depth into the open-to-break zone (0 = at the break, 1 = at the open)", "float"),
          ("min_rr", "Minimum reward:risk", "float"), ("max_hold", "Max hold (1H candles)", "int")],
}


def params_for(p: dict) -> dict:
    m = p.get("model", "A")
    return {**DEFAULTS[m], **{k: v for k, v in p.items()}, "model": m, "entry_tf": p.get("entry_tf") or MODEL_TF[m]}


def _times(c):
    return [datetime.fromisoformat(x["time"]).astimezone(timezone.utc) for x in c]


def _swings(c, k=2):
    """Fractal swing highs/lows: (index, price). Known only from index + k."""
    hs, ls = [], []
    for i in range(k, len(c) - k):
        w = c[i - k:i + k + 1]
        if c[i]["high"] == max(x["high"] for x in w):
            hs.append((i, c[i]["high"]))
        if c[i]["low"] == min(x["low"] for x in w):
            ls.append((i, c[i]["low"]))
    return hs, ls


def _last_known(sw, before, k=2, after=-1):
    """Most recent swing confirmed by bar `before` (index + k <= before) and after `after`."""
    best = None
    for idx, px in sw:
        if idx + k <= before and idx > after:
            best = (idx, px)
    return best


def _ny(dt_utc: datetime) -> datetime:
    if NY is not None:
        return dt_utc.astimezone(NY)
    # fallback: US DST approx (2nd Sun Mar - 1st Sun Nov)
    y = dt_utc.year
    start = datetime(y, 3, 8, 7, tzinfo=timezone.utc) + timedelta(days=(6 - datetime(y, 3, 8).weekday()) % 7)
    end = datetime(y, 11, 1, 6, tzinfo=timezone.utc) + timedelta(days=(6 - datetime(y, 11, 1).weekday()) % 7)
    return (dt_utc - timedelta(hours=4 if start <= dt_utc < end else 5)).replace(tzinfo=None)


# ------------------------------------------------------------------ setups
def setups_a(c, p, atr, start=0, end=None):
    """Model A on 15m candles."""
    T = _times(c)
    hs, ls = _swings(c)
    out = []
    # 4H buckets from the 15m series (UTC-aligned, like MT5's H4)
    buckets, cur = [], None
    for i, t in enumerate(T):
        b = (t.replace(minute=0, second=0, microsecond=0) - timedelta(hours=t.hour % 4))
        if cur is None or b != cur[0]:
            if cur:
                buckets.append(cur)
            cur = [b, i, i]
        else:
            cur[2] = i
    end = len(c) if end is None else end
    for b0, i0, i1 in buckets:
        if i1 - i0 < 12 or i1 + 2 >= len(c):      # need a (nearly) complete 4H candle
            continue
        o, cl = c[i0]["open"], c[i1]["close"]
        H, L = max(x["high"] for x in c[i0:i1 + 1]), min(x["low"] for x in c[i0:i1 + 1])
        if cl == o:
            continue
        sign = 1 if cl > o else -1
        lvl = L if sign > 0 else H                 # the liquidity to be swept
        tgt = H if sign > 0 else L
        for s in range(i1 + 1, min(len(c), i1 + 1 + int(p["sweep_window"]))):
            k = c[s]
            if sign * (k["close"] - lvl) < 0:       # closed through the level: that's a breakdown, not a sweep
                break
            swept = (k["low"] < lvl) if sign > 0 else (k["high"] > lvl)
            if not swept:
                continue
            ext = k["low"] if sign > 0 else k["high"]
            st = _last_known(hs if sign > 0 else ls, s, after=i0 - 8)
            level = st[1] if st else (max(x["high"] for x in c[max(0, s - 6):s]) if sign > 0 else min(x["low"] for x in c[max(0, s - 6):s]))
            bos = None
            for j in range(s + 1, min(len(c), s + 1 + int(p["bos_window"]))):
                if sign * (c[j]["close"] - lvl) < 0:
                    break
                ext = min(ext, c[j]["low"]) if sign > 0 else max(ext, c[j]["high"])
                if sign * (c[j]["close"] - level) > 0:
                    bos = j
                    break
            if bos is None:
                break
            # the displacement that breaks structure leaves a 3-candle imbalance; it may only be
            # complete one candle after the BOS candle, so the order is placed when it's known
            fvg, placed = None, bos
            for j in range(min(len(c) - 1, bos + 1), s, -1):
                if j - 2 < s - 1:
                    break
                if sign > 0 and c[j - 2]["high"] < c[j]["low"]:
                    fvg, placed = (c[j - 2]["high"], c[j]["low"]), max(bos, j)
                    break
                if sign < 0 and c[j - 2]["low"] > c[j]["high"]:
                    fvg, placed = (c[j]["high"], c[j - 2]["low"]), max(bos, j)
                    break
            if not fvg:
                break
            bos = placed
            a = atr[bos] or (fvg[1] - fvg[0])
            entry = (fvg[1] if sign > 0 else fvg[0]) if p["fvg_entry"] == "top" else (fvg[0] + fvg[1]) / 2
            stop = ext - sign * 0.1 * a
            if start <= bos < end:
                out.append({"placed": bos, "sign": sign, "entry": entry, "stop": stop, "tp": tgt, "tp2": tgt + sign * abs(tgt - entry),
                            "expire": bos + int(p["fill_bars"]), "why": f"4H {'low' if sign > 0 else 'high'} swept, 15m BOS, FVG {fvg[0]:.5g}-{fvg[1]:.5g}"})
            break
    return out


def _parse_hm(s):
    h, m = str(s).split(":")
    return int(h), int(m)


def setups_b(c, p, atr, start=0, end=None):
    """Model B on 5m candles."""
    T = _times(c)
    NYT = [_ny(t) for t in T]
    bh, bm = _parse_hm(p["box_time"])
    vh, vm = _parse_hm(p["valid_until"])
    nbox = max(1, int(p["box_minutes"]) // 5)
    out = []
    end = len(c) if end is None else end
    day_hi, day_lo, prev_hi, prev_lo, cur_day = None, None, None, None, None
    i = 0
    n = len(c)
    while i < n:
        d = NYT[i].date()
        if d != cur_day:
            if cur_day is not None:
                prev_hi, prev_lo = day_hi, day_lo
            cur_day, day_hi, day_lo = d, c[i]["high"], c[i]["low"]
        else:
            day_hi, day_lo = max(day_hi, c[i]["high"]), min(day_lo, c[i]["low"])
        if NYT[i].hour == bh and NYT[i].minute == bm and i + nbox < n and prev_hi is not None:
            box = c[i:i + nbox]
            if all(NYT[i + k].date() == d for k in range(nbox)):
                hi, lo = max(x["high"] for x in box), min(x["low"] for x in box)
                j = i + nbox
                while j < n and NYT[j].date() == d and (NYT[j].hour, NYT[j].minute) < (vh, vm):
                    k = c[j]
                    sign = 1 if k["close"] > hi else -1 if k["close"] < lo else 0
                    if sign:
                        edge = hi if sign > 0 else lo
                        a = atr[j] or (hi - lo)
                        stop = {"mid": (hi + lo) / 2, "opposite": lo if sign > 0 else hi,
                                "atr": edge - sign * a}[p["stop_mode"]]
                        risk = abs(edge - stop)
                        lvl = prev_hi if sign > 0 else prev_lo
                        tp = lvl if p["target_mode"] == "level" and sign * (lvl - edge) >= 1.5 * risk else edge + sign * 2 * risk
                        expire = j
                        while expire + 1 < n and NYT[expire + 1].date() == d and (NYT[expire + 1].hour, NYT[expire + 1].minute) < (vh, vm):
                            expire += 1
                        if start <= j < end and risk > 0:
                            out.append({"placed": j, "sign": sign, "entry": edge, "stop": stop, "tp": tp, "tp2": edge + sign * 3 * risk,
                                        "expire": expire, "cancel_through": lo if sign > 0 else hi,
                                        "why": f"NY {p['box_time']} box {lo:.5g}-{hi:.5g} broken {'up' if sign > 0 else 'down'}, retest of the edge"})
                        break
                    j += 1
                # skip to the next day
                while i < n and NYT[i].date() == d:
                    day_hi, day_lo = max(day_hi, c[i]["high"]), min(day_lo, c[i]["low"])
                    i += 1
                continue
        i += 1
    return out


def setups_c(c, p, atr, start=0, end=None):
    """Model C on 1H candles."""
    T = _times(c)
    hs, ls = _swings(c)
    sh = int(p["day_start_utc"])
    day = [(t - timedelta(hours=sh)).date() for t in T]
    # daily candles from the 1H series
    days, order = {}, []
    for i, dkey in enumerate(day):
        if dkey not in days:
            days[dkey] = {"open": c[i]["open"], "high": c[i]["high"], "low": c[i]["low"], "close": c[i]["close"], "first": i, "last": i}
            order.append(dkey)
        else:
            dd = days[dkey]
            dd["high"], dd["low"], dd["close"], dd["last"] = max(dd["high"], c[i]["high"]), min(dd["low"], c[i]["low"]), c[i]["close"], i
    closes = [days[k]["close"] for k in order]
    ema = ta.ema(closes, 20)
    out = []
    end = len(c) if end is None else end
    for di in range(1, len(order)):
        D, P = days[order[di]], days[order[di - 1]]
        O = D["open"]
        if p["bias"] == "prev_day":
            allowed = {1 if P["close"] > P["open"] else -1}
        elif p["bias"] == "ema":
            e = ema[di - 1]
            if e is None:
                continue
            allowed = {1 if P["close"] > e else -1}
        else:
            allowed = {1, -1}
        f, l = D["first"], D["last"]
        done = False
        for sign in allowed:
            if done:
                break
            sweep_ext, sweep_at = None, None
            for j in range(f + 2, l + 1):
                # liquidity beyond the open: the last confirmed swing on the 'wrong' side of the open
                if sweep_at is None:
                    sw = _last_known(hs if sign < 0 else ls, j, after=f - 1)
                    if sw and sign * (O - sw[1]) > 0:      # sells: swing high above the open; buys: swing low below
                        if (sign < 0 and c[j]["high"] > sw[1]) or (sign > 0 and c[j]["low"] < sw[1]):
                            sweep_at, sweep_ext = j, c[j]["high"] if sign < 0 else c[j]["low"]
                    continue
                sweep_ext = max(sweep_ext, c[j]["high"]) if sign < 0 else min(sweep_ext, c[j]["low"])
                st = _last_known(ls if sign < 0 else hs, j, after=f - 1)
                if not st:
                    continue
                brk = st[1]
                if sign * (c[j]["close"] - brk) > 0 and sign * (c[j]["close"] - O) > 0:
                    entry = brk + (O - brk) * float(p["entry_frac"])
                    a = atr[j] or abs(O - brk)
                    stop = sweep_ext - sign * 0.1 * a
                    tp, tp2 = P["close"], (P["low"] if sign < 0 else P["high"])
                    if sign * (tp - entry) <= 0:
                        tp = tp2
                    if sign * (tp - entry) > 0 and start <= j < end:
                        out.append({"placed": j, "sign": sign, "entry": entry, "stop": stop, "tp": tp,
                                    "tp2": tp2 if sign * (tp2 - tp) > 0 else tp + sign * abs(tp - entry), "expire": l,
                                    "why": f"Daily open {O:.5g}: 1H {'high' if sign < 0 else 'low'} swept, BOS at {brk:.5g}"})
                    done = True
                    break
    return out


SETUPS = {"A": setups_a, "B": setups_b, "C": setups_c}


# --------------------------------------------------------------- simulation
def simulate(c, s, exit_style, max_hold, cost=0.0):
    """Limit order -> fill -> exit. Returns (r, fill_index, bars_held, reason) or None if never filled."""
    sign, entry, stop = s["sign"], s["entry"], s["stop"]
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    tp = s["tp"] if exit_style in ("target", "scale") else entry + sign * 2 * risk
    n = len(c)
    fill = None
    for j in range(s["placed"] + 1, min(n, s["expire"] + 1)):
        k = c[j]
        touched = (k["low"] <= entry) if sign > 0 else (k["high"] >= entry)
        if not touched:
            if sign * ((k["high"] if sign > 0 else k["low"]) - tp) >= 0:
                return None                         # ran to the target without retracing: no trade
            if s.get("cancel_through") is not None and sign * (k["close"] - s["cancel_through"]) < 0:
                return None                         # closed back through the other side of the box
            continue
        fill = j
        if sign * ((k["low"] if sign > 0 else k["high"]) - stop) <= 0:   # stopped on the fill candle
            return round(-1 - cost / risk, 3), j, 0, "stop"
        break
    if fill is None:
        return None
    banked, cur_stop, target = 0.0, stop, tp
    for j in range(fill + 1, min(n, fill + 1 + int(max_hold))):
        k = c[j]
        adverse, favour = (k["low"], k["high"]) if sign > 0 else (k["high"], k["low"])
        if sign * (adverse - cur_stop) <= 0:
            px = k["open"] if sign * (k["open"] - cur_stop) <= 0 else cur_stop
            r = sign * (px - entry) / risk
            return round(banked + (0.5 * r if banked else r) - cost / risk, 3), fill, j - fill, "stopped at breakeven" if banked else "stop"
        if sign * (favour - target) >= 0:
            if exit_style == "scale" and not banked:
                banked, cur_stop, target = 0.5 * sign * (target - entry) / risk, entry, s["tp2"]
                continue
            r = sign * (target - entry) / risk
            return round(banked + (0.5 * r if banked else r) - cost / risk, 3), fill, j - fill, "target"
    last = min(n - 1, fill + int(max_hold))
    if last >= n - 1 and fill + int(max_hold) > n - 1:
        return None                                 # still open at the end of the data
    r = sign * (c[last]["close"] - entry) / risk
    return round(banked + (0.5 * r if banked else r) - cost / risk, 3), fill, last - fill, "time exit"


def _gold_ok(s, c, extra, p):
    """Silver filter: gold's 50 EMA on the same timeframe agrees with the direction."""
    g = (extra or {}).get("XAUUSD")
    if not g:
        return True
    t = c[s["placed"]]["time"]
    idx = None
    lo, hi = 0, len(g) - 1
    while lo <= hi:
        m = (lo + hi) // 2
        if g[m]["time"] <= t:
            idx, lo = m, m + 1
        else:
            hi = m - 1
    if idx is None or idx < 50:
        return True
    e = ta.ema([x["close"] for x in g[:idx + 1]], 50)[-1]
    return e is None or s["sign"] * (g[idx]["close"] - e) > 0


def run(candles, params, meta, exits=None, cost=0.0, start=0, end=None, extra=None):
    """Same grid format as rules.run."""
    from src.analyst.rules import stats
    p = params_for(params)
    atr = ta.atr(candles, 14)
    setups = SETUPS[p["model"]](candles, p, atr, start, end)
    if p.get("confirm_gold"):
        setups = [s for s in setups if _gold_ok(s, candles, extra, p)]
    if p.get("directions") in ("long", "short"):
        setups = [s for s in setups if (s["sign"] > 0) == (p["directions"] == "long")]
    grid = []
    for ex in exits or [p["exit"]]:
        ex = ex if ex in EXITS else p["exit"]
        busy, trades = -1, []
        for s in setups:
            if s["placed"] <= busy:
                continue
            rr = abs(s["tp"] - s["entry"]) / (abs(s["entry"] - s["stop"]) or 1e-12)
            if ex != "fixed_2r" and rr < float(p["min_rr"]):
                continue
            res = simulate(candles, s, ex, p["max_hold"], cost)
            if res is None:
                continue
            r, fi, bars, why = res
            busy = fi + bars
            trades.append({"time": candles[fi]["time"], "i": fi, "direction": "long" if s["sign"] > 0 else "short",
                           "entry": s["entry"], "stop": s["stop"], "r": r, "bars": bars, "exit": why, "why": s["why"]})
        rs = [t["r"] for t in trades]
        grid.append({"htf": "none", "exit": ex, "exit_name": EXITS[ex], "all": stats(rs),
                     "long": stats([t["r"] for t in trades if t["direction"] == "long"]),
                     "short": stats([t["r"] for t in trades if t["direction"] == "short"]), "trades": trades})
    return grid


def live_setup(candles, params, meta):
    """A pending limit order formed on the last closed candles and not yet filled/cancelled."""
    p = params_for(params)
    c = candles[:-1]
    if len(c) < 60:
        return None
    atr = ta.atr(c, 14)
    setups = SETUPS[p["model"]](c, p, atr, max(0, len(c) - 300))
    for s in reversed(setups):
        if s["expire"] < len(c) - 1 and s["placed"] < len(c) - 1 - 48:
            continue
        rr = abs(s["tp"] - s["entry"]) / (abs(s["entry"] - s["stop"]) or 1e-12)
        if rr < float(p["min_rr"]):
            continue
        # still pending? (not touched, not run to target, not expired)
        alive = True
        for j in range(s["placed"] + 1, len(c)):
            k = c[j]
            if (k["low"] <= s["entry"]) if s["sign"] > 0 else (k["high"] >= s["entry"]):
                alive = False
                break
            if s["sign"] * ((k["high"] if s["sign"] > 0 else k["low"]) - s["tp"]) >= 0 or j > s["expire"]:
                alive = False
                break
        if alive:
            return {**s, "i": s["placed"], "direction": "long" if s["sign"] > 0 else "short", "risk": abs(s["entry"] - s["stop"]),
                    "entry_type": "limit"}
    return None
