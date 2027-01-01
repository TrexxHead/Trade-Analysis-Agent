"""Lower-timeframe reads (M15 / M5 / M1) on demand, so Kora can say what the small charts are doing
right now and whether they agree with her higher-timeframe view.

For each timeframe: trend (20/50 EMA and their slope), market structure (last BOS / CHoCH, zones price
is in), momentum (RSI, last candles), and position against VWAP. Then one line on how the lower
timeframes line up with the H1/H4 bias - the "micro analysis" before an entry.
"""
from __future__ import annotations

import time

from src.analyst import ta

TFS = ("M15", "M5", "M1")
_CACHE: dict = {}


def _candles(code: str, tf: str, n: int = 300) -> list[dict]:
    key = (code, tf)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    from src.analyst.config import by_code
    from src.live.sources import fetch_candles_sync
    from src.store.db import kora_connection, kv_get
    meta = by_code().get(code)
    if not meta:
        return []
    src = (kv_get(kora_connection(), "heartbeat") or {}).get("source")
    try:
        c = fetch_candles_sync(meta, tf, n, src)
    except Exception:
        c = []
    _CACHE[key] = (time.time(), c)
    return c


def read_tf(c: list[dict], tf: str, digits: int = 2) -> dict | None:
    if len(c) < 60:
        return None
    from src.analyst import structure as SM
    closes = [x["close"] for x in c]
    e20, e50 = ta.ema(closes, 20), ta.ema(closes, 50)
    rsi = ta.rsi(closes, 14)
    i = len(c) - 1
    up = e20[i] is not None and e50[i] is not None and e20[i] > e50[i]
    slope = (e20[i] - e20[i - 5]) if e20[i] is not None and e20[i - 5] is not None else 0
    trend = ("up" if up and slope > 0 else "down" if not up and slope < 0 else "mixed")
    st = SM.analyse(c)["state"]
    lb = st.get("last_break")
    struct = (f"{lb['type']} {'up' if lb['dir'] > 0 else 'down'} {lb['ago']} candle{'s' if lb['ago'] != 1 else ''} ago" if lb
              else "no clear break")
    # session VWAP (resets at 00:00 UTC)
    day = c[-1]["time"][:10]
    seg = [x for x in c if x["time"][:10] == day]
    vwap = sum((x["high"] + x["low"] + x["close"]) / 3 for x in seg) / len(seg) if seg else None
    last3 = c[-4:-1]
    push = sum(1 if x["close"] > x["open"] else -1 for x in last3)
    return {"tf": tf, "trend": trend, "structure": struct, "struct_trend": st.get("trend_text"), "rsi": round(rsi[i], 1) if rsi[i] is not None else None,
            "vwap_side": None if vwap is None else ("above" if closes[i] > vwap else "below"), "price": closes[i],
            "momentum": "buyers pushing" if push >= 2 else "sellers pushing" if push <= -2 else "balanced",
            "inside": st.get("inside") or [], "zone": st.get("zone")}


def read(code: str, tfs=TFS) -> dict:
    """All lower timeframes for one instrument, plus how they line up with Kora's H1/H4 bias."""
    from src.analyst.config import by_code
    from src.store.db import kora_connection, latest_analyses
    meta = by_code().get(code) or {}
    d = meta.get("digits", 2)
    reads = [r for r in (read_tf(_candles(code, tf), tf, d) for tf in tfs) if r]
    rep = latest_analyses(kora_connection()).get(code) or {}
    bias = rep.get("bias")
    want = "up" if bias == "Bullish" else "down" if bias == "Bearish" else None
    agree = [r["tf"] for r in reads if want and r["trend"] == want]
    against = [r["tf"] for r in reads if want and r["trend"] not in (want, "mixed")]
    if not reads:
        verdict = "No lower-timeframe data right now (is the Kora service running?)."
    elif not want:
        verdict = f"My higher-timeframe read is neutral, so the lower timeframes decide: {', '.join(r['tf'] + ' ' + r['trend'] for r in reads)}."
    elif len(agree) == len(reads):
        verdict = f"All lower timeframes agree with my {bias.lower()} H1/H4 read: aligned, entries in that direction have the wind behind them."
    elif against:
        verdict = (f"{', '.join(against)} {'is' if len(against) == 1 else 'are'} running against my {bias.lower()} read: "
                   f"a pullback or the start of a turn. Wait for the lower timeframe to flip back before entering.")
    else:
        verdict = f"Lower timeframes are mixed against my {bias.lower()} read: no clean trigger yet."
    return {"code": code, "reads": reads, "bias": bias, "verdict": verdict}


def text(code: str, html: bool = False) -> str:
    r = read(code)
    b = (lambda s: f"<b>{s}</b>") if html else (lambda s: s)
    lines = [b(f"{code} lower timeframes") + (f" · my H1/H4 read: {r['bias']}" if r["bias"] else "")]
    for x in r["reads"]:
        extra = f" · inside {', '.join(x['inside'][:2])}" if x["inside"] else ""
        lines.append(f"{b(x['tf'])}: trend {x['trend']} · {x['structure']} · RSI {x['rsi']} · {x['momentum']}"
                     + (f" · {x['vwap_side']} VWAP" if x["vwap_side"] else "") + extra)
    lines.append(r["verdict"])
    return "\n".join(lines)
