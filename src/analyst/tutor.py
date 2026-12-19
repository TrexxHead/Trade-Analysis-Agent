"""Kora on the chart: answers questions about the chart on screen, explains any
area you box, and teaches concepts by pointing at real examples on *your*
chart. Works fully offline from Kora's own engines; when a Claude API key is
configured, Claude turns the same facts into a fuller explanation.

answer(...) -> {"text", "annotations": [...], "followups": [...], "plan": bool}
Annotations are drawn by the chart: box / line / label, positioned by candle
time and price, so they line up with the candles you see.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from src.analyst import structure as SM
from src.analyst import ta

CONCEPTS = {
    "fvg": {"title": "Fair value gap (FVG)", "keys": ["fvg", "fair value gap", "imbalance", "gap"],
            "text": "A three-candle pattern where the middle candle moves so fast that the wicks of candles 1 and 3 don't overlap. The empty space is the 'gap'. "
                    "Traders expect price to come back into it (to 'fill' it) and some use it as an entry. A bullish FVG sits below price as possible support; a bearish one above as resistance. "
                    "Partly filled = price has dipped in but not through; filled = traded through completely; inverse FVG = price closed straight through it, so it flips roles.",
            "evidence": "On your instruments Kora found FVG retraces on their own didn't beat costs out of sample - use them as locations, not signals.",
            "show": "fvg"},
    "bos": {"title": "Break of structure (BOS)", "keys": ["bos", "break of structure"],
            "text": "In an uptrend, price makes higher highs. When a candle *closes* above the last swing high, that's a BOS: the trend continued. "
                    "In a downtrend it's a close below the last swing low. A wick through doesn't count - it needs the close.",
            "evidence": "Structure trend alignment changed Kora's historical results by ~0.02R - context, not an edge by itself.", "show": "bos"},
    "choch": {"title": "Change of character (CHoCH)", "keys": ["choch", "change of character", "choc"],
              "text": "The first break *against* the trend. In an uptrend, the first close below the last higher low is a bearish CHoCH - the first sign the trend may be turning. "
                      "After a CHoCH, traders often wait for a pullback into a zone (FVG, order block) before entering in the new direction.",
              "evidence": "'CHoCH then FVG retrace' looked strong in-sample on Boom but lost on unseen data - confirmation matters.", "show": "choch"},
    "ob": {"title": "Order block", "keys": ["order block", "ob"],
           "text": "The last opposite-colour candle before the move that broke structure - e.g. the last red candle before a bullish BOS. "
                   "The idea is that large orders were placed there, so price may react when it returns. If price closes through it, it becomes a 'breaker' and flips role.",
           "evidence": "No independent studies; treat as a reaction zone to watch.", "show": "ob"},
    "sd": {"title": "Supply & demand zones", "keys": ["supply", "demand", "zone", "rbr", "dbr", "rbd", "dbd"],
           "text": "A small 'base' of candles right before a strong impulse. Demand: the base before a big move up (rally-base-rally RBR, or drop-base-rally DBR). "
                   "Supply: the base before a big move down (RBD, DBD). Fresh zones (never revisited) are watched most; each test weakens a zone; a close through breaks it.",
           "evidence": "On ~7,000 replayed Kora setups, entering inside a 'favourable' zone did slightly worse than average - zones are context.", "show": "sd"},
    "liquidity": {"title": "Liquidity & sweeps", "keys": ["liquidity", "sweep", "stop hunt", "eqh", "eql", "equal high", "equal low", "bsl", "ssl"],
                  "text": "Stop orders cluster just beyond obvious highs and lows - especially equal highs/lows. Buy-side liquidity (BSL) sits above highs, sell-side (SSL) below lows. "
                          "A sweep is a wick through that level that closes back inside: the stops got taken, then price reversed.",
                  "evidence": "Stops do cluster beyond levels (Osler, J. Finance 2003), but when they trigger, price more often continues than reverses - require the close back inside.",
                  "show": "liquidity"},
    "pd": {"title": "Premium, discount & OTE", "keys": ["premium", "discount", "equilibrium", "ote", "optimal trade entry", "fib", "fibonacci", "retracement"],
           "text": "Take the latest swing high and low as a range. Above the 50% line is 'premium' (expensive - better for sells), below is 'discount' (better for buys). "
                  "The optimal trade entry (OTE) is the 62-79% retracement of the last leg - a deep pullback that still respects the trend.",
           "evidence": "Buying in discount did no better than average on Kora's historical setups - location alone isn't enough.", "show": "pd"},
    "atr": {"title": "ATR (average true range)", "keys": ["atr", "average true range", "volatility"],
            "text": "How far price typically moves per candle (14-candle average, including gaps). Kora sizes stops and measures distances in ATR so the same rule works on gold, silver and the synthetics.",
            "evidence": "", "show": None},
    "rsi": {"title": "RSI", "keys": ["rsi", "relative strength"],
            "text": "Momentum oscillator, 0-100. Above 70 is 'overbought', below 30 'oversold'. RSI(2) - a 2-candle version - is used for short pullbacks inside a trend (Connors).",
            "evidence": "RSI(2) pullbacks are part of the mean-reversion family that passed Kora's research on silver.", "show": None},
    "ema": {"title": "EMA / moving-average cross", "keys": ["ema", "moving average", "cross"],
            "text": "An exponential moving average weights recent prices more. When a fast EMA (e.g. 14) crosses a slow one (e.g. 50), momentum has shifted - your Boom/Crash method uses exactly this with the Stochastic zone.",
            "evidence": "", "show": None},
    "risk": {"title": "R multiples & position size", "keys": [" r ", "r multiple", "risk reward", "position size", "lot size", "risk"],
             "text": "1R is what you lose if the stop is hit. A trade that makes twice the risk is +2R. Thinking in R lets you compare trades of any size; Kora sizes lots so 1R = your risk % of equity.",
             "evidence": "", "show": None},
}


def _iso_to_idx(c, t):
    lo, hi, best = 0, len(c) - 1, 0
    while lo <= hi:
        m = (lo + hi) // 2
        if c[m]["time"] <= t:
            best, lo = m, m + 1
        else:
            hi = m - 1
    return best


def _fmt(p, digits):
    return f"{p:,.{min(digits, 5)}f}"


def _ann_from_struct(c, R, kind, limit=3):
    """Annotations highlighting the latest instances of a concept on this chart."""
    t = lambda i: c[min(max(i, 0), len(c) - 1)]["time"]
    out = []
    if kind == "fvg":
        for g in [g for g in R["fvgs"] if g["state"] in ("open", "partial")][-limit:]:
            out.append({"type": "box", "t1": t(g["i"]), "t2": t(len(c) - 1), "p1": g["top"], "p2": g["bot"],
                        "text": f"{'Bullish' if g['dir'] > 0 else 'Bearish'} FVG ({g['state']})", "color": "#9bd35a" if g["dir"] > 0 else "#ff6b61"})
    elif kind in ("bos", "choch"):
        want = "BOS" if kind == "bos" else "CHoCH"
        for b in [b for b in R["breaks"] if b["type"] == want][-limit:]:
            out.append({"type": "line", "t1": t(b["from"]), "t2": t(b["to"]), "p1": b["p"], "p2": b["p"],
                        "text": f"{'Bullish' if b['dir'] > 0 else 'Bearish'} {want}", "color": "#9bd35a" if b["dir"] > 0 else "#ff6b61"})
    elif kind == "ob":
        for o in [o for o in R["obs"] if o["state"] in ("fresh", "tested")][-limit:]:
            out.append({"type": "box", "t1": t(o["i"]), "t2": t(len(c) - 1), "p1": o["top"], "p2": o["bot"],
                        "text": f"{'Bullish' if o['dir'] > 0 else 'Bearish'} order block", "color": "#5ac8fa" if o["dir"] > 0 else "#ff9f0a"})
    elif kind == "sd":
        for z in [z for z in R["sd"] if z["state"] != "broken"][-limit:]:
            out.append({"type": "box", "t1": t(z["i"]), "t2": t(len(c) - 1), "p1": z["top"], "p2": z["bot"],
                        "text": f"{'Demand' if z['dir'] > 0 else 'Supply'} {z['lab']} ({z['state']})", "color": "#9bd35a" if z["dir"] > 0 else "#ff6b61"})
    elif kind == "liquidity":
        for sw in R["sweeps"][-limit:]:
            out.append({"type": "line", "t1": t(sw["from"]), "t2": t(sw["i"]), "p1": sw["lvl"], "p2": sw["lvl"],
                        "text": f"{'Buy' if sw['side'] > 0 else 'Sell'}-side liquidity swept", "color": "#ffc34d"})
    elif kind == "pd":
        st = R.get("state") or {}
        rg = st.get("range")
        if rg:
            mid = (rg["high"] + rg["low"]) / 2
            i0 = max(0, len(c) - 120)
            out += [{"type": "box", "t1": t(i0), "t2": t(len(c) - 1), "p1": rg["high"], "p2": mid, "text": "Premium", "color": "#ff6b61"},
                    {"type": "box", "t1": t(i0), "t2": t(len(c) - 1), "p1": mid, "p2": rg["low"], "text": "Discount", "color": "#9bd35a"}]
    return out


def _region(c, region, digits, R):
    i1, i2 = _iso_to_idx(c, region["t1"]), _iso_to_idx(c, region["t2"])
    if i2 <= i1:
        i2 = min(len(c) - 1, i1 + 1)
    seg = c[i1:i2 + 1]
    atr = ta.atr(c, 14)
    a = atr[i2] or atr[-1] or 1e-9
    hi, lo = max(x["high"] for x in seg), min(x["low"] for x in seg)
    o, cl = seg[0]["open"], seg[-1]["close"]
    move = (cl / o - 1) * 100 if o else 0
    ups = sum(1 for x in seg if x["close"] > x["open"])
    avg_rng = sum(x["high"] - x["low"] for x in seg) / len(seg)
    vol_ratio = avg_rng / a if a else 1
    big = max(range(len(seg)), key=lambda k: seg[k]["high"] - seg[k]["low"])
    lines = [f"Your box covers {len(seg)} candles ({seg[0]['time'][:16].replace('T', ' ')} → {seg[-1]['time'][:16].replace('T', ' ')} UTC): "
             f"price went from {_fmt(o, digits)} to {_fmt(cl, digits)} ({move:+.2f}%), range {_fmt(lo, digits)}–{_fmt(hi, digits)} "
             f"({(hi - lo) / a:.1f} ATR). {ups} of {len(seg)} candles closed up."]
    lines.append("Volatility inside it was " + ("well above normal" if vol_ratio > 1.4 else "below normal - a compression" if vol_ratio < 0.7 else "about normal")
                 + f" (average candle {vol_ratio:.1f}× the ATR); the biggest candle was at {seg[big]['time'][11:16]}.")
    ann = []
    ev = []
    for b in R["breaks"]:
        if i1 <= b["to"] <= i2:
            ev.append(f"{'bullish' if b['dir'] > 0 else 'bearish'} {b['type']} at {_fmt(b['p'], digits)}")
            ann.append({"type": "line", "t1": c[b["from"]]["time"], "t2": c[b["to"]]["time"], "p1": b["p"], "p2": b["p"],
                        "text": b["type"], "color": "#9bd35a" if b["dir"] > 0 else "#ff6b61"})
    for g in R["fvgs"]:
        if i1 <= g["i"] <= i2:
            ev.append(f"{'bullish' if g['dir'] > 0 else 'bearish'} FVG {_fmt(g['bot'], digits)}–{_fmt(g['top'], digits)} (now {g['state']})")
            ann.append({"type": "box", "t1": c[g["i"]]["time"], "t2": c[min(len(c) - 1, g.get("end") or len(c) - 1)]["time"], "p1": g["top"], "p2": g["bot"],
                        "text": f"FVG · {g['state']}", "color": "#9bd35a" if g["dir"] > 0 else "#ff6b61"})
    for sw in R["sweeps"]:
        if i1 <= sw["i"] <= i2:
            ev.append(f"{'buy' if sw['side'] > 0 else 'sell'}-side sweep of {_fmt(sw['lvl'], digits)}")
            ann.append({"type": "label", "t1": c[sw["i"]]["time"], "p1": sw["lvl"], "text": "sweep", "color": "#ffc34d"})
    for z in R["sd"]:
        if i1 <= z["i"] <= i2:
            ev.append(f"{'demand' if z['dir'] > 0 else 'supply'} zone {z['lab']} {_fmt(z['bot'], digits)}–{_fmt(z['top'], digits)} ({z['state']})")
            ann.append({"type": "box", "t1": c[z["i"]]["time"], "t2": c[-1]["time"], "p1": z["top"], "p2": z["bot"],
                        "text": f"{'Demand' if z['dir'] > 0 else 'Supply'} {z['lab']}", "color": "#9bd35a" if z["dir"] > 0 else "#ff6b61"})
    if ev:
        lines.append("Inside it Kora sees: " + "; ".join(ev[:6]) + ("…" if len(ev) > 6 else "") + ".")
    else:
        lines.append("No structure events (breaks, gaps, sweeps, zones) formed inside it - it's mostly drift or a range.")
    # what happened next
    after = c[i2 + 1:i2 + 21]
    if after:
        nxt = (after[-1]["close"] / cl - 1) * 100
        took_hi = any(x["high"] > hi for x in after)
        took_lo = any(x["low"] < lo for x in after)
        lines.append(f"In the {len(after)} candles after it, price moved {nxt:+.2f}%" +
                     (", broke above its high" if took_hi else "") + (" and" if took_hi and took_lo else "") + (", broke below its low" if took_lo else "")
                     + (", stayed inside its range" if not took_hi and not took_lo else "") + ".")
    # is the box's price band a level?
    band_hi, band_lo = region["p1"], region["p2"]
    if band_hi - band_lo < 3 * a:
        touches = 0
        inside = False
        for x in c:
            t_ = x["low"] <= band_hi and x["high"] >= band_lo
            if t_ and not inside:
                touches += 1
            inside = t_
        now = c[-1]["close"]
        rel = "inside" if band_lo <= now <= band_hi else f"{abs(now - (band_hi if now > band_hi else band_lo)) / a:.1f} ATR {'above' if now > band_hi else 'below'}"
        lines.append(f"The price band you boxed ({_fmt(band_lo, digits)}–{_fmt(band_hi, digits)}) has been visited {touches} separate times on this chart; "
                     f"price is now {rel} it." + (" That repetition makes it a level worth watching." if touches >= 4 else ""))
    ann.insert(0, {"type": "box", "t1": region["t1"], "t2": region["t2"], "p1": hi, "p2": lo, "text": "Your area", "color": "#5ac8fa"})
    return " ".join(lines), ann[:10], {"move_pct": round(move, 3), "range_atr": round((hi - lo) / a, 2), "events": ev}


def _intent(q: str) -> str:
    q = f" {q.lower()} "
    for k, c in CONCEPTS.items():
        if any(w in q for w in c["keys"]) and re.search(r"what('?s| is| are)|explain|teach|how (do|does|to)|meaning|mean|show me|define|learn", q):
            return "concept:" + k
    if re.search(r"plan|entry|enter|setup|trade idea|what would you|should i (buy|sell)|long|short", q):
        return "plan"
    if re.search(r"level|support|resistance|zone", q):
        return "levels"
    if re.search(r"liquidity|sweep|stop hunt|equal (high|low)", q):
        return "concept:liquidity"
    if re.search(r"structure|trend|bos|choch", q):
        return "structure"
    for k, c in CONCEPTS.items():
        if any(w in q for w in c["keys"]):
            return "concept:" + k
    return "overview"


def answer(question: str, code: str, tf: str, candles: list[dict], rep: dict | None, digits: int = 2,
           region: dict | None = None, history: list | None = None, memory: list | None = None, use_llm: bool = False) -> dict:
    q = (question or "").strip()
    c = candles
    R = SM.analyse(c) if len(c) >= 30 else {"breaks": [], "fvgs": [], "obs": [], "sd": [], "sweeps": [], "state": {}}
    st = R.get("state") or {}
    facts = {"code": code, "tf": tf, "price": c[-1]["close"] if c else None, "structure": st}
    out = {"annotations": [], "followups": [], "plan": False}
    if region:
        text, ann, rf = _region(c, region, digits, R)
        facts["region"] = rf
        out.update(text=text, annotations=ann,
                   followups=["What would you do from here?", "Is this a supply or demand area?", "Teach me what a sweep is"])
    else:
        intent = _intent(q or "overview")
        if intent.startswith("concept:"):
            k = intent.split(":")[1]
            cc = CONCEPTS[k]
            ann = _ann_from_struct(c, R, cc["show"]) if cc["show"] else []
            where = f" I've marked the latest {len(ann)} on your {code} {tf} chart." if ann else (" There isn't a live example on this chart right now." if cc["show"] else "")
            out.update(text=f"{cc['title']}: {cc['text']}{where}" + (f" Kora's evidence: {cc['evidence']}" if cc["evidence"] else ""),
                       annotations=ann, followups=["Show me another concept: order blocks", "How would I trade this?", "What's your read on this chart?"])
            facts["concept"] = cc["title"]
        elif intent == "plan":
            best = (rep or {}).get("candidates", [None])[0] if (rep or {}).get("candidates") else None
            if best:
                t0 = c[max(0, len(c) - 30)]["time"]
                t1 = c[-1]["time"]
                out["annotations"] = [
                    {"type": "line", "t1": t0, "t2": t1, "p1": best["entry"], "p2": best["entry"], "text": f"Entry {best['entry_type']}", "color": "#5ac8fa"},
                    {"type": "line", "t1": t0, "t2": t1, "p1": best["stop"], "p2": best["stop"], "text": "Stop", "color": "#ff6b61"},
                    {"type": "line", "t1": t0, "t2": t1, "p1": best["tp1"], "p2": best["tp1"], "text": f"TP1 ({best['rr1']}R)", "color": "#9bd35a"}]
                why = "; ".join(best["confluence"][:3])
                against = "; ".join(best["against"][:2])
                from src.governance.presentation import hypothetical_prefix, is_actionable
                if not is_actionable(best.get("decision")):
                    for a in out["annotations"]:
                        a["text"] = "Hypothetical " + a["text"].lower()
                out["text"] = (hypothetical_prefix(best.get("decision")) +
                               f"My best plan on {code}: {best['setup_name']} {best['direction']} - {best['grade']}-grade, setup score {best['confidence']}. "
                               f"{best['levels_text']}. Why: {why}." + (f" Against it: {against}." if against else "")
                               + f" It's invalid if: {best['invalidation']}. I've drawn the levels on your chart.")
                out["plan"] = True
            else:
                out["text"] = (f"No plan on {code} right now - nothing meets my rules on {(rep or {}).get('exec_tf', tf)}. "
                               f"{(rep or {}).get('verdict', '')} Structure: {st.get('summary', 'n/a')}")
            out["followups"] = ["Why that stop?", "What would invalidate it?", "Mark the key levels"]
        elif intent == "levels":
            ann = _ann_from_struct(c, R, "sd", 4) + _ann_from_struct(c, R, "fvg", 2)
            lv = (rep or {}).get("key_levels") or []
            for l in lv[:4]:
                ann.append({"type": "line", "t1": c[max(0, len(c) - 80)]["time"], "t2": c[-1]["time"], "p1": l["price"], "p2": l["price"],
                            "text": f"{l['tf']} {l['kind']}", "color": "#ffc34d"})
            parts = [f"{l['tf']} {l['kind']} {_fmt(l['price'], digits)} ({l['distance_atr']:+} ATR)" for l in lv[:4]]
            out.update(text=("Key levels: " + "; ".join(parts) + ". " if parts else "") +
                       f"Live zones: {', '.join(st.get('inside') or []) or 'price is between zones'}. I've marked them on the chart.", annotations=ann,
                       followups=["Which level matters most?", "Teach me supply and demand"])
        elif intent == "structure":
            ann = _ann_from_struct(c, R, "bos", 2) + _ann_from_struct(c, R, "choch", 2)
            out.update(text=st.get("summary") or "Not enough candles for a structure read.", annotations=ann,
                       followups=["What's a CHoCH?", "Where's the liquidity?", "What would you do here?"])
        else:
            v = (rep or {}).get("verdict") or ""
            out.update(text=f"{code} {tf}: {st.get('summary', '')} {v}".strip()
                       + " You can ask me about a concept, my plan, the key levels - or box an area of the chart and I'll explain what happened there.",
                       annotations=_ann_from_struct(c, R, "bos", 1) + _ann_from_struct(c, R, "sd", 2),
                       followups=["What's your plan?", "Teach me fair value gaps", "Where is the liquidity?"])
    out["facts"] = facts
    # Claude layer: a fuller, conversational explanation of the same facts
    from src.analyst import llm
    if use_llm and llm.available() and (q or region):
        rich = llm.tutor(question=q or "Explain what happened in the area I boxed.", facts={**facts, "kora_draft": out["text"], "memory": memory or []}, history=history or [])
        if rich:
            out["text"] = rich
            out["llm"] = True
    return out
