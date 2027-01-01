"""Market structure for Kora's analysis and the rule builder (Python twin of
static/structure.js).

A single forward pass over the candles. At each candle it updates only what
was knowable then - swings confirm k candles later, zones are born when they
form and change state (fresh / tested / filled / broken / inverted) as later
candles arrive - and records per-candle flags. So the flags can be used in
backtests without lookahead, and the final state describes "now".

Per-candle outputs (all causal):
  trend            +1 bullish / -1 bearish / 0 unknown (direction of the last break)
  bos, choch       +1 / -1 on the candle that breaks structure (0 otherwise)
  in_bull_fvg      price is trading inside an unfilled/partly filled bullish FVG
  in_bear_fvg      ... bearish FVG
  in_ifvg_sup      inside an inverse FVG acting as support (was bearish, closed through)
  in_ifvg_res      inside an inverse FVG acting as resistance
  in_demand        touching a live demand zone      fresh_demand: first touch of a fresh one
  in_supply        touching a live supply zone      fresh_supply
  in_bull_ob       touching a live bullish order block
  in_bear_ob       touching a live bearish order block
  ssl_sweep        a swing low was swept this candle (wick below, close back above)
  bsl_sweep        a swing high was swept this candle
  pd_pos           position in the current dealing range, 0 (low) - 100 (high); <50 = discount
  in_ote_long      inside the 62-79% retracement of an up-leg (buy zone)
  in_ote_short     inside the 62-79% retracement of a down-leg (sell zone)
"""
from __future__ import annotations

from src.analyst import ta

OUTPUTS = ["trend", "bos", "choch", "in_bull_fvg", "in_bear_fvg", "in_ifvg_sup", "in_ifvg_res", "in_demand", "in_supply",
           "fresh_demand", "fresh_supply", "in_bull_ob", "in_bear_ob", "ssl_sweep", "bsl_sweep", "pd_pos", "in_ote_long", "in_ote_short"]
# long-side output -> its short-side twin (used to mirror buy rules into sell rules)
PAIRS = {"in_bull_fvg": "in_bear_fvg", "in_ifvg_sup": "in_ifvg_res", "in_demand": "in_supply", "fresh_demand": "fresh_supply",
         "in_bull_ob": "in_bear_ob", "ssl_sweep": "bsl_sweep", "in_ote_long": "in_ote_short"}
PAIRS.update({v: k for k, v in list(PAIRS.items())})
SIGNED = {"trend", "bos", "choch"}
# How much structure confluence moves Kora's confidence. Tested 2026-12-01 on ~7,000
# replayed Kora setups (XAUUSD, XAGUSD, V75, Boom/Crash 1000, H1, spread included):
# trades inside "favourable" zones or in discount/premium did no better (slightly
# worse) than the rest, and trend alignment differed by ~0.02R - noise. So it is 0:
# structure is shown as context and is available as a rule-builder condition, but it
# does not raise or lower confidence until it proves itself.
CONFIDENCE_WEIGHT = 0
MAX_ACTIVE = 40


def analyse(c: list[dict], k: int = 3) -> dict:
    """Returns {"series": {output: [..]}, "state": final picture, "events": [...]}."""
    n = len(c)
    S = {o: [0] * n for o in OUTPUTS}
    S["pd_pos"] = [None] * n
    out = {"series": S, "breaks": [], "fvgs": [], "obs": [], "sd": [], "sweeps": [], "swings": []}
    if n < 2 * k + 5:
        out["state"] = {}
        return out
    atr = ta.atr(c, 14)
    a_at = lambda i: atr[i] or atr[next((q for q in range(i, n) if atr[q]), i)] or (c[i]["high"] - c[i]["low"]) or 1e-9
    trend = 0
    lastH = lastL = prevH = prevL = None
    fvgs, obs, sd, swings_open = [], [], [], []
    for i in range(n):
        x = c[i]
        # ---- swing confirmed now (formed k candles ago)
        j = i - k
        if j >= k:
            w = c[j - k:j + k + 1]
            if all(c[j]["high"] > q["high"] for q in w if q is not c[j]):
                lab = ("HH" if c[j]["high"] > prevH["p"] else "LH") if prevH else "H"
                sw = {"i": j, "p": c[j]["high"], "t": 1, "lab": lab}
                out["swings"].append(sw); prevH = sw; lastH = {**sw, "broken": False}; swings_open.append(sw)
            if all(c[j]["low"] < q["low"] for q in w if q is not c[j]):
                lab = ("LL" if c[j]["low"] < prevL["p"] else "HL") if prevL else "L"
                sw = {"i": j, "p": c[j]["low"], "t": -1, "lab": lab}
                out["swings"].append(sw); prevL = sw; lastL = {**sw, "broken": False}; swings_open.append(sw)
        # ---- structure breaks on the close
        cl = x["close"]
        for side in (1, -1):
            lv = lastH if side > 0 else lastL
            if lv and not lv["broken"] and side * (cl - lv["p"]) > 0:
                typ = "CHoCH" if trend == -side else "BOS"
                trend = side
                lv["broken"] = True
                out["breaks"].append({"from": lv["i"], "to": i, "p": lv["p"], "dir": side, "type": typ})
                S["choch" if typ == "CHoCH" else "bos"][i] = side
                rng = range(i, max(lv["i"] - 2, 0) - 1, -1)
                cand = [q for q in rng if (c[q]["close"] < c[q]["open"]) == (side > 0)] or list(rng)
                ob = min(cand, key=lambda q: c[q]["low"]) if side > 0 else max(cand, key=lambda q: c[q]["high"])
                obs.append({"i": ob, "top": c[ob]["high"], "bot": c[ob]["low"], "dir": side, "made": i, "state": "fresh"})
        S["trend"][i] = trend
        # ---- new FVG completed by this candle (live from the next candle)
        if i >= 2:
            a = a_at(i)
            if x["low"] > c[i - 2]["high"] and x["low"] - c[i - 2]["high"] >= 0.12 * a:
                fvgs.append({"i": i - 1, "top": x["low"], "bot": c[i - 2]["high"], "dir": 1, "state": "open", "made": i})
            if x["high"] < c[i - 2]["low"] and c[i - 2]["low"] - x["high"] >= 0.12 * a:
                fvgs.append({"i": i - 1, "top": c[i - 2]["low"], "bot": x["high"], "dir": -1, "state": "open", "made": i})
        # ---- new supply/demand zone: base before a strong impulse candle
        if i >= 4:
            rng_, body, a = x["high"] - x["low"], abs(x["close"] - x["open"]), a_at(i - 1)
            if rng_ >= 1.6 * a and body >= 0.6 * rng_:
                d = 1 if x["close"] > x["open"] else -1
                b0, nb = i - 1, 0
                while b0 >= 1 and nb < 3 and abs(c[b0]["close"] - c[b0]["open"]) <= 0.5 * max(c[b0]["high"] - c[b0]["low"], 1e-12) \
                        and (c[b0]["high"] - c[b0]["low"]) <= 1.1 * a:
                    b0 -= 1; nb += 1
                first = b0 + 1 if nb else i - 1
                base = c[first:i]
                top = max(max(q["open"], q["close"]) for q in base) if d > 0 else max(q["high"] for q in base)
                bot = min(q["low"] for q in base) if d > 0 else min(min(q["open"], q["close"]) for q in base)
                if 0 < top - bot <= 2.5 * a:
                    came = "R" if c[first]["close"] >= c[max(0, first - 3)]["close"] else "D"
                    sd.append({"i": first, "top": top, "bot": bot, "dir": d, "lab": f"{came}B{'R' if d > 0 else 'D'}",
                               "made": i, "tests": 0, "state": "fresh", "inside": False})
        # ---- update live zones with this candle and set flags
        lo, hi = x["low"], x["high"]
        for g in fvgs:
            if g["made"] >= i or g["state"] in ("filled", "dead"):
                continue
            if g["state"] == "inverse":
                if (g["dir"] > 0 and cl > g["top"]) or (g["dir"] < 0 and cl < g["bot"]):
                    g["state"] = "dead"; continue
                if lo <= g["top"] and hi >= g["bot"]:
                    S["in_ifvg_res" if g["dir"] > 0 else "in_ifvg_sup"][i] = 1
                continue
            touching = lo <= g["top"] and hi >= g["bot"]
            if g["dir"] > 0:
                if cl < g["bot"]:
                    g["state"] = "inverse"; g["inv"] = i; continue
                if lo <= g["bot"]:
                    g["state"] = "filled"; g["end"] = i
                elif lo < g["top"]:
                    g["state"] = "partial"
            else:
                if cl > g["top"]:
                    g["state"] = "inverse"; g["inv"] = i; continue
                if hi >= g["top"]:
                    g["state"] = "filled"; g["end"] = i
                elif hi > g["bot"]:
                    g["state"] = "partial"
            if touching:
                S["in_bull_fvg" if g["dir"] > 0 else "in_bear_fvg"][i] = 1
        for ob in obs:
            if ob["made"] >= i or ob["state"] == "dead":
                continue
            if ob["state"] == "breaker":
                if (ob["dir"] > 0 and cl > ob["top"]) or (ob["dir"] < 0 and cl < ob["bot"]):
                    ob["state"] = "dead"
                continue
            if (ob["dir"] > 0 and cl < ob["bot"]) or (ob["dir"] < 0 and cl > ob["top"]):
                ob["state"] = "breaker"; continue
            if lo <= ob["top"] and hi >= ob["bot"]:
                ob["state"] = "tested"
                S["in_bull_ob" if ob["dir"] > 0 else "in_bear_ob"][i] = 1
        for z in sd:
            if z["made"] >= i or z["state"] == "broken":
                continue
            if (z["dir"] > 0 and cl < z["bot"]) or (z["dir"] < 0 and cl > z["top"]):
                z["state"] = "broken"; continue
            touch = (lo <= z["top"]) if z["dir"] > 0 else (hi >= z["bot"])
            if touch:
                key = "demand" if z["dir"] > 0 else "supply"
                S[f"in_{key}"][i] = 1
                if not z["inside"]:
                    if z["state"] == "fresh":
                        S[f"fresh_{key}"][i] = 1
                    z["tests"] += 1; z["state"] = "tested"
            z["inside"] = touch
        # sweeps of open swing points
        keep = []
        for sw in swings_open:
            if i - sw["i"] > 150:
                continue
            if sw["t"] > 0 and hi > sw["p"] and i > sw["i"] + k:
                if cl < sw["p"]:
                    S["bsl_sweep"][i] = 1; out["sweeps"].append({"i": i, "side": 1, "lvl": sw["p"], "from": sw["i"]})
                continue
            if sw["t"] < 0 and lo < sw["p"] and i > sw["i"] + k:
                if cl > sw["p"]:
                    S["ssl_sweep"][i] = 1; out["sweeps"].append({"i": i, "side": -1, "lvl": sw["p"], "from": sw["i"]})
                continue
            keep.append(sw)
        swings_open = keep[-60:]
        # dealing range
        if prevH and prevL and prevH["p"] > prevL["p"]:
            rngp = prevH["p"] - prevL["p"]
            S["pd_pos"][i] = max(0.0, min(100.0, (cl - prevL["p"]) / rngp * 100))
            up = prevL["i"] < prevH["i"]
            if up and prevH["p"] - 0.79 * rngp <= cl <= prevH["p"] - 0.62 * rngp:
                S["in_ote_long"][i] = 1
            if not up and prevL["p"] + 0.62 * rngp <= cl <= prevL["p"] + 0.79 * rngp:
                S["in_ote_short"][i] = 1
        # keep the live lists bounded
        if len(fvgs) > 4 * MAX_ACTIVE:
            out["fvgs"] += [g for g in fvgs if g["state"] in ("filled", "dead")][-MAX_ACTIVE:]
            fvgs = [g for g in fvgs if g["state"] not in ("filled", "dead")][-2 * MAX_ACTIVE:]
        if len(obs) > 2 * MAX_ACTIVE:
            obs = [o for o in obs if o["state"] != "dead"][-MAX_ACTIVE:]
        if len(sd) > 2 * MAX_ACTIVE:
            sd = [z for z in sd if z["state"] != "broken"][-MAX_ACTIVE:]
    out["fvgs"] += fvgs
    out["obs"], out["sd"] = obs, sd
    out["state"] = _state(c, out, trend, prevH, prevL, a_at(n - 1))
    return out


def _state(c, out, trend, prevH, prevL, atr_now) -> dict:
    """Plain-language picture of structure now."""
    n = len(c)
    px = c[-1]["close"]
    S = out["series"]
    last = out["breaks"][-1] if out["breaks"] else None
    live_fvg = [g for g in out["fvgs"] if g["state"] in ("open", "partial")]
    live_ifvg = [g for g in out["fvgs"] if g["state"] == "inverse"]
    live_sd = [z for z in out["sd"] if z["state"] != "broken"]
    live_ob = [o for o in out["obs"] if o["state"] in ("fresh", "tested")]

    def near(zs, side):   # nearest zone below (side=-1) or above (side=1) current price
        cands = [z for z in zs if (z["top"] < px if side < 0 else z["bot"] > px)]
        if not cands:
            return None
        z = min(cands, key=lambda z: abs((z["top"] if side < 0 else z["bot"]) - px))
        return {"top": z["top"], "bot": z["bot"], "dist_atr": round(abs((z["top"] if side < 0 else z["bot"]) - px) / atr_now, 2),
                "kind": z.get("lab") or ("bull" if z["dir"] > 0 else "bear"), "state": z["state"], "dir": z["dir"]}

    inside = []
    for z in live_sd:
        if z["bot"] <= px <= z["top"]:
            inside.append(f"{'fresh ' if z['state'] == 'fresh' else ''}{'demand' if z['dir'] > 0 else 'supply'} ({z['lab']})")
    for g in live_fvg:
        if g["bot"] <= px <= g["top"]:
            inside.append(f"{'bullish' if g['dir'] > 0 else 'bearish'} FVG")
    for g in live_ifvg:
        if g["bot"] <= px <= g["top"]:
            inside.append(f"inverse FVG ({'resistance' if g['dir'] > 0 else 'support'})")
    for o in live_ob:
        if o["bot"] <= px <= o["top"]:
            inside.append(f"{'bullish' if o['dir'] > 0 else 'bearish'} order block")
    sweeps = [s for s in out["sweeps"] if n - 1 - s["i"] <= 12]
    pd = S["pd_pos"][-1]
    st = {
        "trend": trend, "trend_text": {1: "bullish", -1: "bearish"}.get(trend, "undefined"),
        "last_break": {"type": last["type"], "dir": last["dir"], "ago": n - 1 - last["to"], "level": last["p"]} if last else None,
        "inside": inside, "pd_pos": None if pd is None else round(pd),
        "zone": None if pd is None else ("above the range" if pd >= 100 else "below the range" if pd <= 0 else
                                          "premium" if pd > 55 else "discount" if pd < 45 else "equilibrium"),
        "in_ote": "long" if S["in_ote_long"][-1] else "short" if S["in_ote_short"][-1] else None,
        "recent_sweep": ({"side": "sell-side" if sweeps[-1]["side"] < 0 else "buy-side", "ago": n - 1 - sweeps[-1]["i"], "level": sweeps[-1]["lvl"]}
                         if sweeps else None),
        "demand_below": near([z for z in live_sd if z["dir"] > 0], -1), "supply_above": near([z for z in live_sd if z["dir"] < 0], 1),
        "bull_fvg_below": near([g for g in live_fvg if g["dir"] > 0], -1), "bear_fvg_above": near([g for g in live_fvg if g["dir"] < 0], 1),
        "range": {"high": prevH["p"], "low": prevL["p"]} if prevH and prevL else None,
    }
    st["summary"] = summary(st)
    return st


def summary(st: dict) -> str:
    if not st:
        return "Not enough candles for a structure read."
    parts = [f"Structure {st['trend_text']}"]
    lb = st.get("last_break")
    if lb:
        parts[0] += f" ({'bullish' if lb['dir'] > 0 else 'bearish'} {lb['type']} {lb['ago']} candle{'s' if lb['ago'] != 1 else ''} ago)"
    if st.get("inside"):
        parts.append("price inside " + ", ".join(st["inside"][:3]))
    if st.get("zone"):
        z = st["zone"]
        parts.append((f"trading {z} (new {'high' if 'above' in z else 'low'} territory)" if "range" in z else f"{z} of the range ({st['pd_pos']}%)")
                     + (f", in the {st['in_ote']} OTE" if st.get("in_ote") else ""))
    if st.get("recent_sweep"):
        rs = st["recent_sweep"]
        parts.append(f"{rs['side']} liquidity swept {rs['ago']} candle{'s' if rs['ago'] != 1 else ''} ago")
    return "; ".join(parts) + "."


def confluence(st: dict, direction: str) -> tuple[list[str], list[str], int]:
    """(reasons for, reasons against, score adjustment) for a trade idea."""
    if not st:
        return [], [], 0
    sign = 1 if direction == "long" else -1
    pro, con, adj = [], [], 0
    lb = st.get("last_break")
    if st["trend"] == sign:
        pro.append(f"trend agrees ({st['trend_text']}{', fresh ' + lb['type'] if lb and lb['ago'] <= 20 else ''})"); adj += 5
    elif st["trend"] == -sign:
        con.append(f"against the trend ({st['trend_text']} {lb['type'] if lb else ''})"); adj -= 6
    want, avoid = (("demand", "bullish FVG", "bullish order block", "(support)"), ("supply", "bearish FVG", "bearish order block", "(resistance)")) if sign > 0 \
        else (("supply", "bearish FVG", "bearish order block", "(resistance)"), ("demand", "bullish FVG", "bullish order block", "(support)"))
    for z in st.get("inside") or []:
        if any(w in z for w in want):
            pro.append(f"Price inside {z}"); adj += 5
        elif any(w in z for w in avoid):
            con.append(f"Price inside {z}"); adj -= 4
    if st.get("zone") == ("discount" if sign > 0 else "premium"):
        pro.append(f"Buying in the {st['zone']}" if sign > 0 else f"Selling in the {st['zone']}"); adj += 3
    elif st.get("zone") == ("premium" if sign > 0 else "discount"):
        con.append(f"{'Buying' if sign > 0 else 'Selling'} in the {st['zone']} of the range"); adj -= 3
    rs = st.get("recent_sweep")
    if rs and rs["side"] == ("sell-side" if sign > 0 else "buy-side"):
        pro.append(f"{rs['side'].capitalize()} liquidity just swept"); adj += 3
    blocker = st.get("supply_above" if sign > 0 else "demand_below")
    if blocker and blocker["dist_atr"] < 1.0:
        con.append(f"{'Supply' if sign > 0 else 'Demand'} zone only {blocker['dist_atr']} ATR away"); adj -= 3
    return pro, con, max(-12, min(12, adj))


def events(st: dict, code: str, tf: str) -> list[tuple[str, str]]:
    """Alert-worthy structure events on the latest candle: (dedupe key, message)."""
    out = []
    lb = st.get("last_break") if st else None
    if lb and lb["ago"] == 0 and lb["type"] == "CHoCH":
        where = f" inside {st['inside'][0]}" if st.get("inside") else ""
        out.append((f"choch:{code}:{tf}:{lb['level']:.6g}",
                    f"{code} {tf}: {'bullish' if lb['dir'] > 0 else 'bearish'} change of character{where} ({st['zone'] or ''})"))
    if st and st.get("recent_sweep") and st["recent_sweep"]["ago"] == 0:
        rs = st["recent_sweep"]
        out.append((f"sweep:{code}:{tf}:{rs['level']:.6g}", f"{code} {tf}: {rs['side']} liquidity swept at {rs['level']:.6g}"))
    for z in st.get("inside") or []:
        if z.startswith("fresh "):
            out.append((f"fresh:{code}:{tf}:{z}", f"{code} {tf}: first touch of a {z[6:]}"))
    return out
