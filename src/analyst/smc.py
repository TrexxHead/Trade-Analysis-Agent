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

MODELS = {"A": "4H sweep + 15m BOS + FVG", "B": "NY one-box opening range", "C": "Daily open sweep + 1H BOS",
          "D": "5 AM 4H range: 4H close outside sets the day's direction"}
MODEL_TF = {"A": "M15", "B": "M5", "C": "H1", "D": "M15"}
EXITS = {"target": "The model's own target", "fixed_2r": "Take profit at 2R", "scale": "Half at the model's target, rest to the next level (breakeven after)"}

DEFAULTS = {
    "A": {"sweep_window": 16, "bos_window": 12, "fvg_entry": "top", "min_rr": 1.0, "fill_bars": 16, "max_hold": 48, "exit": "target"},
    "B": {"box_time": "09:30", "box_minutes": 15, "valid_until": "12:00", "stop_mode": "mid", "target_mode": "level",
          "min_rr": 1.0, "max_hold": 78, "exit": "target"},
    "C": {"day_start_utc": 0, "bias": "prev_day", "entry_frac": 0.5, "min_rr": 1.0, "max_hold": 24, "exit": "target"},
    "D": {"zone_hour": 5, "zone_clock": "new_york", "zone": "wicks", "confirm_candles": 2, "entry_mode": "retest", "stop_mode": "opposite",
          "target_mode": "2r", "valid_until": "17:00", "min_rr": 1.0, "max_hold": 48, "exit": "target"},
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
    "D": [("zone_hour", "Zone candle: the 4H candle opening at (hour)", "int"),
          ("zone_clock", "Clock (New York follows your chart's 4H candles all year; Jamaica = New York in winter only)", ["new_york", "jamaica_utc-5"]),
          ("zone", "Zone lines at the candle's", ["wicks", "bodies"]),
          ("confirm_candles", "4H candles allowed to confirm (close outside)", "int"),
          ("entry_mode", "15M entry", ["retest", "confirm", "close"]),
          ("stop_mode", "Stop", ["opposite", "mid", "atr"]), ("target_mode", "Target", ["2r", "3r", "zone"]),
          ("valid_until", "No new entries after (New York)", "str"), ("min_rr", "Minimum reward:risk", "float"),
          ("max_hold", "Max hold (15M candles)", "int")],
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




# --------------------------------------------------------------- simulation
def _clock(p):
    """New York time (moves with US daylight saving) or a fixed UTC-5 clock (Jamaica)."""
    if p.get("zone_clock") == "jamaica_utc-5":
        return lambda t: (t - timedelta(hours=5)).replace(tzinfo=None)
    return _ny


def setups_d(c, p, atr, start=0, end=None):
    """Model D on 15M candles: the 4H candle that opens at 05:00 New York (OANDA / TradingView alignment:
    4H candles open 01, 05, 09, 13, 17, 21 NY) marks the zone. The next 4H candles' CLOSES decide the day:
    close above -> buys only, close below -> sells only, inside -> wait for the next 4H close. Wicks back
    into the zone don't count. Entry on 15M: a limit on the retest of the broken edge, or at the 4H close."""
    T = _times(c)
    clk = _clock(p)
    NYT = [clk(t) for t in T]
    zh = int(p["zone_hour"])
    vh, vm = _parse_hm(p["valid_until"])
    n, out = len(c), []
    end = n if end is None else end

    def block(i0, h0):
        """15M indices of the 4H candle starting at NY hour h0 on the day of bar i0 (None if incomplete)."""
        d = NYT[i0].date()
        idx = [k for k in range(i0, min(n, i0 + 20)) if NYT[k].date() == d and h0 <= NYT[k].hour < h0 + 4]
        return idx if len(idx) >= 12 else None    # need most of the 16 bars

    i = 0
    while i < n:
        t = NYT[i]
        if t.hour == zh and t.minute == 0:
            z = block(i, zh)
            if not z:
                i += 1
                continue
            zc = [c[k] for k in z]
            if p.get("zone") == "bodies":
                hi = max(zc[0]["open"], zc[-1]["close"])
                lo = min(zc[0]["open"], zc[-1]["close"])
            else:
                hi, lo = max(x["high"] for x in zc), min(x["low"] for x in zc)
            if hi <= lo:
                i = z[-1] + 1
                continue
            j0, sign, conf = z[-1] + 1, 0, None
            for step in range(int(p.get("confirm_candles", 2))):
                h0 = zh + 4 * (step + 1)
                if j0 >= n or NYT[j0].hour != h0 or NYT[j0].date() != t.date():
                    break
                b = block(j0, h0)
                if not b:
                    break
                close = c[b[-1]]["close"]
                if close > hi or close < lo:
                    sign, conf = (1 if close > hi else -1), b[-1]
                    break
                j0 = b[-1] + 1
            if sign and start <= conf < end:
                edge = hi if sign > 0 else lo
                a = atr[conf] or (hi - lo)
                mode = p.get("entry_mode", "retest")
                market = mode in ("close", "confirm")
                entry = c[conf]["close"] if market else edge
                placed = conf
                if mode == "confirm":
                    # after the bias: price comes back to the edge (retest), then a 15M candle CLOSES back out -> enter at that close
                    placed, touched = None, False
                    k = conf + 1
                    while k < n and NYT[k].date() == t.date() and (NYT[k].hour, NYT[k].minute) < (vh, vm):
                        bar = c[k]
                        if sign * (bar["close"] - (lo if sign > 0 else hi)) < 0:
                            break                                   # closed through the far side: the day's idea failed
                        if (bar["low"] <= edge) if sign > 0 else (bar["high"] >= edge):
                            touched = True
                        if touched and sign * (bar["close"] - edge) > 0:
                            placed, entry = k, bar["close"]
                            break
                        k += 1
                    if placed is None:
                        i = (j0 if j0 > i else i + 1)
                        continue
                stop = {"opposite": lo if sign > 0 else hi, "mid": (hi + lo) / 2, "atr": entry - sign * a}[p.get("stop_mode", "opposite")]
                risk = abs(entry - stop)
                if risk > 0:
                    tp = {"2r": entry + sign * 2 * risk, "3r": entry + sign * 3 * risk,
                          "zone": edge + sign * max(hi - lo, 2 * risk)}[p.get("target_mode", "2r")]
                    expire = placed
                    while expire + 1 < n and NYT[expire + 1].date() == t.date() and (NYT[expire + 1].hour, NYT[expire + 1].minute) < (vh, vm):
                        expire += 1
                    how = {"close": "enter at the 4H close", "retest": "limit on the retest of the edge",
                           "confirm": "retest, then a 15M close back out of the zone"}[mode]
                    out.append({"placed": placed, "sign": sign, "entry": entry, "stop": stop, "tp": tp, "tp2": entry + sign * 3 * risk,
                                "expire": max(expire, conf + 1), "cancel_through": lo if sign > 0 else hi, "market": market,
                                "zone": [lo, hi],
                                "why": f"{zh:02d}:00 NY 4H zone {lo:.5g}-{hi:.5g}; 4H closed {'above' if sign > 0 else 'below'} it"
                                       f" -> {'buys' if sign > 0 else 'sells'} today, {how}"})
            i = (j0 if j0 > i else i + 1)
            continue
        i += 1
    return out


_WHY = {"stop": "stop", "stop_gap": "stop (gapped)", "gap_through_stop": "gapped through the stop", "target": "target",
        "stop_breakeven": "stopped at breakeven", "stop_trailed": "trailing stop", "timeout": "time exit"}


def simulate_outcome(c, s, exit_style, max_hold, cost=0.0, slip=0.0):
    """The model's order on the shared simulator (sim-1.0): a limit that must actually trade through its level within
    the model's window (cancelled if price runs to the target first or closes back through the box), or a market
    entry at the next bar's open. Returns (net_r, fill_index, bars_held, reason, Outcome) or None (unfilled / open)."""
    from src.sim import engine as E
    sign, entry, stop = s["sign"], s["entry"], s["stop"]
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    tp = s["tp"] if exit_style in ("target", "scale") else entry + sign * 2 * risk
    placed = s["placed"]
    it = E.Intent(direction="long" if sign > 0 else "short", entry_type="market" if s.get("market") else "limit",
                  entry=entry, stop=stop, tp=tp, known_at=c[placed]["time"],
                  fill_bars=max(1, int(s.get("expire", placed + 1)) - placed), max_hold=int(max_hold),
                  scale_frac=0.5 if exit_style == "scale" else 0.0, tp2=s.get("tp2") if exit_style == "scale" else None,
                  cancel_through=s.get("cancel_through"))
    o = E.simulate(c[placed + 1:], it, E.Costs(spread=cost or 0.0, slip=slip, scenario="as given" if cost else "no spread"))
    if not o.final or o.status == "unfilled" or o.fill_index is None:
        return None
    return o.net_r, placed + 1 + o.fill_index, o.bars_held, _WHY.get(o.exit_reason, o.exit_reason), o


def simulate(c, s, exit_style, max_hold, cost=0.0, slip=0.0):
    """Limit order -> fill -> exit on the shared simulator. Returns (r, fill_index, bars_held, reason) or None."""
    res = simulate_outcome(c, s, exit_style, max_hold, cost, slip)
    return None if res is None else res[:4]


def simulate_legacy(c, s, exit_style, max_hold, cost=0.0, slip=0.0):
    """LEGACY (pre sim-1.0) fill model, kept for comparison only - not evidence under policy P1.
    Limit order -> fill -> exit. Returns (r, fill_index, bars_held, reason) or None if never filled.
    `slip` is the price distance a triggered stop fills worse than its level."""
    sign, entry, stop = s["sign"], s["entry"], s["stop"]
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    tp = s["tp"] if exit_style in ("target", "scale") else entry + sign * 2 * risk
    n = len(c)
    fill = s["placed"] if s.get("market") else None
    for j in ([] if s.get("market") else range(s["placed"] + 1, min(n, s["expire"] + 1))):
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
            return round(-1 - (cost + slip) / risk, 3), j, 0, "stop"
        break
    if fill is None:
        return None
    banked, cur_stop, target = 0.0, stop, tp
    for j in range(fill + 1, min(n, fill + 1 + int(max_hold))):
        k = c[j]
        adverse, favour = (k["low"], k["high"]) if sign > 0 else (k["high"], k["low"])
        if sign * (adverse - cur_stop) <= 0:
            px = k["open"] if sign * (k["open"] - cur_stop) <= 0 else cur_stop - sign * slip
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


def run(candles, params, meta, exits=None, cost=0.0, start=0, end=None, extra=None, slip_atr=0.05, engine=None):
    """Same grid format as rules.run. engine='legacy' uses the old fill model (comparison only)."""
    from src.analyst.rules import stats, dataset_hash
    from src.sim.engine import ENGINE_VERSION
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
            a = atr[s["placed"]] if s["placed"] < len(atr) else None
            fn = simulate_legacy if engine == "legacy" else simulate_outcome
            res = fn(candles, s, ex, p["max_hold"], cost, slip_atr * (a or 0.0))
            if res is None:
                continue
            r, fi, bars, why = res[:4]
            extra_f = {"gross_r": res[4].gross_r, "ambiguous": res[4].ambiguous} if len(res) > 4 else {}
            busy = fi + bars
            trades.append({"time": candles[fi]["time"], "i": fi, "direction": "long" if s["sign"] > 0 else "short",
                           "entry": s["entry"], "stop": s["stop"], "r": r, "bars": bars, "exit": why, "why": s["why"], **extra_f})
        rs = [t["r"] for t in trades]
        grid.append({"htf": "none", "exit": ex, "exit_name": EXITS[ex], "all": stats(rs),
                     "engine_version": "legacy" if engine == "legacy" else ENGINE_VERSION,
                     "cost": {"spread": cost, "slip_atr": slip_atr}, "dataset": dataset_hash(candles),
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


SETUPS = {"A": setups_a, "B": setups_b, "C": setups_c, "D": setups_d}


def zone_today(c, p) -> dict | None:
    """Model D status for the latest New York day in the candles: zone, bias and what Kora is waiting for."""
    if not c:
        return None
    p = params_for({**p, "model": "D"})
    T = _times(c)
    NYT = [_clock(p)(t) for t in T]
    d = NYT[-1].date()
    zh = int(p["zone_hour"])
    z = [k for k in range(len(c)) if NYT[k].date() == d and zh <= NYT[k].hour < zh + 4]
    if NYT[-1].hour < zh + 4 or len(z) < 12:
        return {"state": "forming", "text": f"Zone forming: the {zh:02d}:00 4H candle closes at {zh + 4:02d}:00."}
    zc = [c[k] for k in z]
    if p.get("zone") == "bodies":
        hi, lo = max(zc[0]["open"], zc[-1]["close"]), min(zc[0]["open"], zc[-1]["close"])
    else:
        hi, lo = max(x["high"] for x in zc), min(x["low"] for x in zc)
    out = {"zone": [lo, hi], "state": "inside", "bias": None}
    for step in range(int(p.get("confirm_candles", 2))):
        h0 = zh + 4 * (step + 1)
        b = [k for k in range(len(c)) if NYT[k].date() == d and h0 <= NYT[k].hour < h0 + 4]
        if not b:
            break
        complete = NYT[-1].hour >= h0 + 4 or NYT[-1].date() > d
        if not complete:
            last = c[b[-1]]["close"]
            side = "above" if last > hi else "below" if last < lo else "inside"
            out["text"] = (f"Zone {lo:,.2f}-{hi:,.2f} ({zh:02d}:00 NY 4H). The {h0:02d}:00 4H candle is still open, currently {side} "
                           f"the zone; only its close at {h0 + 4:02d}:00 NY counts.")
            return out
        close = c[b[-1]]["close"]
        if close > hi or close < lo:
            sign = 1 if close > hi else -1
            edge = hi if sign > 0 else lo
            out.update(state="bias", bias="long" if sign > 0 else "short")
            out["text"] = (f"Zone {lo:,.2f}-{hi:,.2f} ({zh:02d}:00 NY 4H). The {h0:02d}:00 4H candle closed {'above' if sign > 0 else 'below'} "
                           f"it at {close:,.2f}: {'BUYS' if sign > 0 else 'SELLS'} today. "
                           + ({"close": "Entry was at that close.",
                               "confirm": f"Waiting for price to retest {edge:,.2f}, then a 15M candle to close back {'above' if sign > 0 else 'below'} it."}
                              .get(p.get("entry_mode"), f"Watching 15M for the retest of {edge:,.2f}.")))
            return out
    out["text"] = f"Zone {lo:,.2f}-{hi:,.2f} ({zh:02d}:00 NY 4H). No 4H close outside it yet today: no trade, no bias."
    return out


def state(candles, params) -> dict:
    """Plain-English status of a structure model, for the live strategy scan."""
    p = params_for(params)
    if p["model"] == "D":
        z = zone_today(candles[:-1], p)
        return {"ok": True, "text": (z or {}).get("text", "Waiting for data"), "zone": z}
    s = live_setup(candles, p, {})
    if s:
        return {"ok": True, "text": f"Pending {s['direction']} limit at {s['entry']:.5g}: {s.get('why', '')}"}
    return {"ok": True, "text": f"Model {p['model']}: no setup forming right now"}
