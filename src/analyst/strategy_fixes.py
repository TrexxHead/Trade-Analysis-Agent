"""One-time corrections to strategies you saved, with a backup of what was there.

ATG 60 EMA + MACD zero-cross (M5), as described for "Volatility 75 - Intraday (SCALP)":
  * MT5 setup: EMA 60 (shift 0, exponential, close) on price; MACD 12 / 26 / SMA 2 on close.
  * The MACD *bars* are the 12-26 EMA difference, so their zero cross comes from 12 and 26;
    the "2" only changes the signal line. The rule below uses the bars (main line), not the signal.
  * BUY at the M5 close when price has crossed above the 60 EMA AND the MACD bars have crossed above
    zero, both within the last 3 candles, and both are still on the bullish side. SELL = mirror.
    (Checking at the close answers "what if price pokes through and falls back": it doesn't count.)
  * Not in the source, added for testing and labelled as such:
      stop beyond the last 6 candles' swing, target 2R (your 2:1 rule), out after 36 candles (3h).
      The too-late / chop / cooldown refinements are left off: they tested worse on V75 history.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

EMA60 = {"ind": "ema", "params": {"period": 60}}
MACD = {"ind": "macd", "params": {"fast": 12, "slow": 26, "signal": 2}, "out": "macd"}
CLOSE = {"price": "close"}
ZERO = {"value": 0}

ATG_PARAMS = {
    "entry_tf": "M5",
    "long": [
        {"a": CLOSE, "op": "crosses_above", "b": EMA60, "within": 3},
        {"a": MACD, "op": "crosses_above", "b": ZERO, "within": 3},
        {"a": CLOSE, "op": ">", "b": EMA60},
        {"a": MACD, "op": ">", "b": ZERO},
    ],
    "mirror": True, "short": [], "exit_long": [], "exit_short": [],
    "stop": {"type": "swing", "bars": 6, "mult": 1.5, "pct": 0.5, "max_atr": 4.0},
    "exit": "fixed_r", "tp_r": 2.0, "trail": 14, "trail_atr": 3.0, "max_hold": 36,
    "session": None, "directions": "both",
    # refinements available but OFF: on 20,000 V75 M5 candles they made results worse (the too-late filter cut the
    # strongest momentum entries). Switch them on in Build & test to experiment.
    "max_ext": None, "chop": None, "cooldown": 0,
}
ATG_NOTES = ("ATG Traders (V75 / V10 1s, M5): price crosses the 60 EMA and the MACD bars (12/26, signal SMA 2) cross zero "
             "the same way. Checked at the M5 close; both crosses within 3 candles. From the video: the EMA, MACD settings "
             "and the paired crosses. Added for testing (not in the video): swing stop (last 6 candles), 2R target, 3h max hold. "
             "Backtest on ~70 days of V75 M5 after spread: about breakeven on unseen data (+0.02R/trade, 127 trades): no "
             "proven edge yet, so it stays in Training. The dip itself never triggers a buy: you accept missing the bottom.")
NAME = "Volatility 75 - Intraday (SCALP)"


def _matches(name: str) -> bool:
    n = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    return ("volatility75" in n or "v75" in n) and "scalp" in n


def apply(conn) -> str | None:
    """Correct the saved V75 scalp strategy once (backing up the old version), or add it if missing."""
    if kv_get(conn, "fix_atg_v75_done"):
        return None
    from src.analyst import strategies as ST
    cur = kv_get(conn, "settings", {}) or {}
    saved = cur.get("strategies")
    if saved is None:
        saved = copy.deepcopy(ST.saved(cur))
    hit = next((s for s in saved if _matches(s.get("name", ""))), None)
    now = datetime.now(timezone.utc).isoformat()
    if hit:
        backups = kv_get(conn, "strategy_backups", []) or []
        backups.append({"id": hit.get("id"), "name": hit.get("name"), "at": now, "strategy": copy.deepcopy(hit)})
        kv_set(conn, "strategy_backups", backups[-50:])
        hit.update({"template": "rules", "params": copy.deepcopy(ATG_PARAMS), "notes": ATG_NOTES,
                    "instruments": sorted(set((hit.get("instruments") or []) + ["V75"]))})
        msg = f"Updated '{hit['name']}' to the ATG 60 EMA + MACD zero-cross rules (old version backed up)."
    else:
        saved.append({"id": "atg_v75_scalp", "name": NAME, "template": "rules", "params": copy.deepcopy(ATG_PARAMS),
                      "notes": ATG_NOTES, "instruments": ["V75"]})
        msg = f"Added '{NAME}' with the ATG 60 EMA + MACD zero-cross rules."
    cur["strategies"] = saved
    kv_set(conn, "settings", cur)
    kv_set(conn, "fix_atg_v75_done", now)
    try:
        from src.store.db import add_decision
        add_decision(conn, "STRATEGY — " + msg, "b", ATG_NOTES)
    except Exception:
        pass
    return msg


GOLD_DAILY = {
    "id": "xau_daily_5am", "name": "XAUUSD Daily · 5 AM 4H range", "template": "rules", "instruments": ["XAUUSD"],
    "params": {"engine": "smc", "model": "D", "entry_tf": "M15", "zone_hour": 5, "zone_clock": "new_york", "zone": "wicks", "confirm_candles": 2,
               "entry_mode": "retest", "stop_mode": "opposite", "target_mode": "2r", "valid_until": "17:00", "min_rr": 1.0,
               "max_hold": 48, "exit": "target"},
    "notes": ("Your daily XAUUSD plan. 4H: mark the high and low of the 4H candle that opens at 05:00 New York (OANDA / "
              "TradingView). Watch the next 4H closes (09:00-13:00, then 13:00-17:00): a CLOSE above the zone = buys for the day, "
              "below = sells; a close inside = wait. Wicks back into the zone (fakeouts, retests) don't change the bias. 1H: read "
              "how price is behaving around the edge. 15M: a limit order at the broken edge, filled when price comes back to retest "
              "it (tested +0.11R vs +0.04R for waiting on a 15M close back out). Lines at the wicks. The zone candle is the 4H candle that opens at 05:00 Jamaica in winter - Kora "
              "uses New York time so it keeps tracking that same chart candle in summer, when it opens at 04:00 Jamaica (OANDA's 4H "
              "candles follow New York; a 05:00 Jamaica 'candle' in summer isn't a real candle and tested at -0.40R). Stop beyond "
              "the far side of the zone, target 2R; no new entries after 17:00 NY; one trade a day."),
}


def add_gold_daily(conn) -> str | None:
    """Add the XAUUSD daily strategy once."""
    if kv_get(conn, "fix_gold_daily_done"):
        return None
    from src.analyst import strategies as ST
    cur = kv_get(conn, "settings", {}) or {}
    saved = cur.get("strategies")
    if saved is None:
        saved = copy.deepcopy(ST.saved(cur))
    if not any(s.get("id") == GOLD_DAILY["id"] for s in saved):
        saved.append(copy.deepcopy(GOLD_DAILY))
    cur["strategies"] = saved
    kv_set(conn, "settings", cur)
    kv_set(conn, "fix_gold_daily_done", datetime.now(timezone.utc).isoformat())
    return f"Added '{GOLD_DAILY['name']}' to your strategies."


def update_gold_daily(conn) -> str | None:
    """Apply your answers (Jamaica clock, wicks, 15M close back out) to the saved strategy once."""
    if kv_get(conn, "fix_gold_daily_v2"):
        return None
    cur = kv_get(conn, "settings", {}) or {}
    hit = next((s for s in cur.get("strategies") or [] if s.get("id") == GOLD_DAILY["id"]), None)
    kv_set(conn, "fix_gold_daily_v2", datetime.now(timezone.utc).isoformat())
    if not hit:
        return None
    hit["params"].update({"zone_clock": "new_york", "zone": "wicks", "entry_mode": "confirm"})
    hit["notes"] = GOLD_DAILY["notes"]
    kv_set(conn, "settings", cur)
    return f"Updated '{hit['name']}': your 5 AM candle (New York clock, = Jamaica in winter), wicks, 15M close back out of the zone."


def gold_daily_retest(conn) -> str | None:
    """You chose the limit order on the retest: apply it to the saved strategy once."""
    if kv_get(conn, "fix_gold_daily_v3"):
        return None
    cur = kv_get(conn, "settings", {}) or {}
    hit = next((s for s in cur.get("strategies") or [] if s.get("id") == GOLD_DAILY["id"]), None)
    kv_set(conn, "fix_gold_daily_v3", datetime.now(timezone.utc).isoformat())
    if not hit:
        return None
    hit["params"]["entry_mode"] = "retest"
    hit["notes"] = GOLD_DAILY["notes"]
    kv_set(conn, "settings", cur)
    return f"Updated '{hit['name']}': 15M entry is now a limit order on the retest of the broken edge."
