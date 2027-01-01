"""The trade journal sheet: what Kora fills in for you, and what you add.

AUTO (from MT5 and Kora):
    date, session, symbol, direction, entry/exit, stop & target, lot size,
    risk $ and %, planned R:R, result in R, P&L $ and %, duration,
    Kora's bias and plan at entry, suggested timeframe & setup.
    Stops and targets aren't kept in MT5's closed-trade history, so Kora
    records each position's stop/target/risk while it is open
    (`record_open_positions`, every minute) and uses them here.

YOU (quick picks or free text, all optional):
    your bias, setup, timeframe, emotion before entry, confidence 1-10,
    was the setup valid, did you follow your rules, fear/greed/revenge,
    lesson learned, biggest mistake, improvement for next trade,
    reflection notes, your own screenshot.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

EMOTIONS = ["calm", "confident", "fear", "greed", "overconfidence", "revenge", "anxious", "impulsive", "fomo", "frustrated", "tilted"]
IMPULSES = ["fear", "greed", "revenge"]
TIMEFRAMES = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"]
# Setup names you can pick in the journal, grouped by trading style. You don't have to name every
# trade: "Discretionary read" and "No setup (impulse)" are honest answers, and tracking them is useful.
SETUP_GROUPS = {
    "Scalp": ["9/21 EMA pullback", "VWAP reclaim / rejection", "London open range breakout", "NY opening range (one-box)",
              "Momentum burst", "Quick reversal at a level", "Spike catch (Boom/Crash)", "Post-spike drift (Boom/Crash)"],
    "Intraday": ["Trend pullback", "Breakout & retest", "Range reversion", "Liquidity sweep & reclaim", "Asia-range breakout",
                 "Previous-day high/low break", "Inside-bar breakout", "Order block retest", "Fair value gap fill",
                 "CHoCH / structure flip", "Supply / demand zone", "Bollinger band fade", "RSI(2) dip in trend"],
    "Swing": ["50 EMA pullback (trend)", "Range / Donchian breakout", "Weekly or daily level rejection", "Trend continuation",
              "Major reversal at a level", "Moving-average cross"],
    "Other": ["Discretionary read", "News trade", "No setup (impulse)"],
}
SETUPS = [s for g in SETUP_GROUPS.values() for s in g]
DETAIL_KEYS = {"bias", "timeframe", "confidence", "setup_valid", "followed_rules", "impulses", "lesson", "mistake",
               "improvement", "screenshot"}
PLANS_KEY = "position_plans"


# ------------------------------------------------------------------ capture stops/targets while open
def record_open_positions(conn, positions: list[dict], equity: float | None) -> None:
    """Remember each open position's stop, target and risk (MT5 history forgets them)."""
    plans = kv_get(conn, PLANS_KEY, {}) or {}
    now = datetime.now(timezone.utc).isoformat()
    for p in positions or []:
        pid = str(p.get("id"))
        if not pid:
            continue
        e = plans.get(pid) or {"first_seen": now, "open_price": p.get("open_price"), "volume": p.get("volume"),
                               "sl0": p.get("stop_loss"), "tp0": p.get("take_profit"), "risk0": p.get("risk_amount"),
                               "equity0": equity if p.get("acct_kind") != "demo" else None, "account": p.get("account")}
        if e.get("sl0") is None and p.get("stop_loss"):        # stop added after entry
            e["sl0"], e["risk0"] = p.get("stop_loss"), p.get("risk_amount")
        if e.get("tp0") is None and p.get("take_profit"):
            e["tp0"] = p.get("take_profit")
        e.update(sl=p.get("stop_loss"), tp=p.get("take_profit"), last_seen=now,
                 sl_moves=e.get("sl_moves", 0) + (1 if e.get("sl") not in (None, p.get("stop_loss")) else 0))
        plans[pid] = e
    if len(plans) > 3000:   # keep the newest
        plans = dict(sorted(plans.items(), key=lambda kv: kv[1].get("last_seen", ""))[-3000:])
    kv_set(conn, PLANS_KEY, plans)


def _position_id(trade_id: str) -> str:
    return str(trade_id).split(":", 1)[-1]


# ------------------------------------------------------------------ the auto-filled half of the sheet
def execution(trade: dict, plans: dict | None = None) -> dict:
    from src.analyst.growth import _dt, _mins, _session
    plan = (plans or {}).get(_position_id(trade["id"])) or {}
    entry, exitp = trade.get("open_price"), trade.get("close_price")
    sl, tp = plan.get("sl0") or plan.get("sl"), plan.get("tp0") or plan.get("tp")
    s = 1 if trade["direction"] in ("buy", "long") else -1
    risk_usd = trade.get("risk_amount") or plan.get("risk0")
    rr = abs(tp - entry) / abs(entry - sl) if entry and sl and tp and entry != sl else None
    r = trade["pnl"] / risk_usd if risk_usd else ((exitp - entry) * s / abs(entry - sl) if entry and exitp and sl and entry != sl else None)
    bal_before = (trade["balance_after"] - trade["pnl"]) if trade.get("balance_after") is not None else plan.get("equity0")
    o = _dt(trade["open_time"])
    return {
        "date": o.astimezone().strftime("%a %d %b %Y, %H:%M"), "session": _session(o), "symbol": trade["symbol"],
        "direction": "BUY" if s > 0 else "SELL", "entry": entry, "exit": exitp, "sl": sl, "tp": tp,
        "sl_final": plan.get("sl"), "sl_moves": plan.get("sl_moves", 0), "lots": trade.get("volume"),
        "risk_usd": risk_usd, "risk_pct": (risk_usd / bal_before * 100) if risk_usd and bal_before else None,
        "rr": rr, "r": r, "pnl": trade["pnl"], "pnl_pct": (trade["pnl"] / bal_before * 100) if bal_before else None,
        "result": "Win" if trade["pnl"] > 0 else "Loss" if trade["pnl"] < 0 else "Breakeven",
        "mins": _mins(trade), "tracked": bool(plan),
    }


# ------------------------------------------------------------------ your half
def details(trade: dict) -> dict:
    try:
        return json.loads(trade.get("details") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def clean(d: dict) -> dict:
    """Validate what the form sends."""
    out = {}
    for k, v in (d or {}).items():
        if k not in DETAIL_KEYS:
            continue
        if k == "confidence":
            try:
                v = max(1, min(10, int(v))) if v not in (None, "") else None
            except (TypeError, ValueError):
                v = None
        elif k in ("setup_valid", "followed_rules"):
            v = {"yes": True, "no": False, True: True, False: False}.get(v if isinstance(v, bool) else str(v).lower())
        elif k == "impulses":
            v = [x for x in (v or []) if x in IMPULSES]
        elif k == "bias":
            v = v if v in ("bullish", "bearish") else None
        elif k == "timeframe":
            v = v if v in TIMEFRAMES else None
        else:
            v = (str(v).strip()[:1500] or None) if v is not None else None
        out[k] = v
    return out


def completeness(trade: dict) -> float:
    """Share of the sheet you've filled in (0-1)."""
    d = details(trade)
    fields = [trade.get("setup"), trade.get("emotion"), d.get("confidence"), d.get("setup_valid"), d.get("followed_rules"),
              d.get("lesson") or d.get("mistake") or trade.get("notes"), d.get("bias")]
    return sum(1 for f in fields if f not in (None, "", [])) / len(fields)
