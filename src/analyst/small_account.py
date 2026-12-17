"""Small-account growth mode: trades you can actually take now, and a path up.

With a small balance the broker's minimum lot is the binding constraint. A
gold plan with a $10 stop at 0.01 lot risks $10, which is 10% of a $100
account. Kora used to just mark those "can't size it". Here, instead:

* precision entries - keep the plan's zone and targets, but ask for a
  lower-timeframe confirmation inside the zone so the stop can be tight
  enough for the minimum lot to fit your risk ceiling (the R on offer goes up,
  the hit rate goes down - so these are flagged and forward-tracked);
* the equity ladder - which markets fit your account now, and the balance at
  which each of the others unlocks;
* risk steps - a suggestion (never an automatic change) to step risk up a
  notch after a good run, or back down after a drawdown.

Display only. Kora never places trades.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.analyst import ta

LADDER = [50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000]
LOWER_TF = {"D1": "H4", "H4": "H1", "H1": "M15", "M30": "M5", "M15": "M5", "M5": "M1"}
MIN_STOP_LTF_ATR = 0.5    # a precision stop tighter than half a lower-timeframe ATR is just noise
BUFFER = 0.9              # use 90% of the allowed stop so spread/slippage can't push past the ceiling
TYPICAL_STOP_ATR = 1.5    # what a normal stop looks like, for the ladder
RISK_STEP, RISK_CAP, RISK_FLOOR = 0.25, 2.0, 0.5


def _f(v: float, digits: int) -> str:
    return f"{v:,.{digits}f}"


def unlock_equity(min_lot_risk: float, max_risk_pct: float) -> float:
    return min_lot_risk / (max_risk_pct / 100) if max_risk_pct > 0 else float("inf")


def precision(cand: dict, sizing: dict, equity: float | None, max_risk_pct: float,
              ltf_atr: float | None, ltf: str, digits: int = 2) -> dict | None:
    """A tighter-stop version of a plan the minimum lot can't fit, or None if the plan already fits."""
    if not sizing or sizing.get("tradable") is not False or not equity:
        return None
    if "margin" in (sizing.get("reason") or "").lower():
        return {"possible": False, "why": sizing["reason"]}          # margin, not stop size, is the problem
    rpl, vmin = sizing.get("risk_per_lot"), sizing.get("volume_min") or 0.01
    stop_dist = abs(cand["entry"] - cand["stop"])
    if not rpl or stop_dist <= 0:
        return None
    per_unit = rpl / stop_dist                                        # $ per 1.0 price unit per 1.0 lot
    max_stop = equity * max_risk_pct / 100 / (vmin * per_unit)
    unlock = unlock_equity(sizing.get("min_lot_risk") or vmin * rpl, max_risk_pct)
    if ltf_atr and max_stop < MIN_STOP_LTF_ATR * ltf_atr:
        return {"possible": False, "unlock_equity": round(unlock, 2),
                "why": (f"even a precision stop would need to be under {_f(max_stop, digits)} - tighter than half a "
                        f"{ltf} candle's normal range, so it would be stopped by noise")}
    stop_px = max_stop * BUFFER
    sign = 1 if cand["direction"] == "long" else -1
    stop = cand["entry"] - sign * stop_px
    risk_usd = vmin * per_unit * stop_px
    rr1 = abs(cand["tp1"] - cand["entry"]) / stop_px
    rr2 = abs(cand["tp2"] - cand["entry"]) / stop_px if cand.get("tp2") else None
    zone = _f(cand["entry"], digits)
    return {
        "possible": True, "tf": ltf, "lots": vmin, "stop": round(stop, digits), "max_stop": max_stop,
        "risk_usd": round(risk_usd, 2), "risk_pct": round(risk_usd / equity * 100, 2), "rr1": round(rr1, 1),
        "rr2": None if rr2 is None else round(rr2, 1), "unlock_equity": round(unlock, 2),
        "text": (f"Precision entry ({ltf}): let price reach {zone}, then wait for a {ltf} rejection candle or a "
                 f"{ltf} break of structure back in the trade's direction. Enter on that, stop beyond the "
                 f"confirmation candle and no further than {_f(stop, digits)} ({vmin:g} lot risks ${risk_usd:,.2f}, "
                 f"{risk_usd / equity * 100:.1f}%). Targets unchanged, so TP1 is about {rr1:.1f}R. "
                 f"No confirmation, no trade."),
        "caveat": "Tighter stops get hit more often - a precision entry trades hit rate for R. It is a different "
                  "trade from the parent setup with no evidence of its own, so it is watch / demo only (policy P1).",
    }


def lower_tf_atr(candles_by_tf: dict, exec_tf: str) -> tuple[str, float | None]:
    ltf = LOWER_TF.get(exec_tf, "M15")
    c = (candles_by_tf or {}).get(ltf) or []
    if len(c) < 20:
        return ltf, None
    a = ta.atr(c, 14)
    return ltf, a[-1]


def fit(cand: dict) -> str:
    """'full' (fits at your risk), 'precision' (fits with a precision entry) or 'unfit'."""
    s = cand.get("sizing") or {}
    if s.get("tradable") is not False:
        return "full"
    return "precision" if (cand.get("precision") or {}).get("possible") else "unfit"


# --- the ladder ------------------------------------------------------------
def milestones(equity: float) -> tuple[float | None, float | None]:
    below = [m for m in LADDER if m <= equity]
    above = [m for m in LADDER if m > equity]
    return (below[-1] if below else None), (above[0] if above else None)


def ladder(reports: dict, specs: dict, equity: float | None, max_risk_pct: float) -> dict | None:
    """Which markets fit the account at a normal stop, and when the rest unlock."""
    if not equity:
        return None
    prev, nxt = milestones(equity)
    fits, locked = [], []
    for code, rep in (reports or {}).items():
        spec, atr = (specs or {}).get(code), rep.get("atr")
        if not spec or not atr:
            continue
        tick, tv = spec.get("tick_size") or spec.get("point"), spec.get("tick_value")
        if not tick or not tv:
            continue
        vmin = spec.get("volume_min") or 0.01
        risk = vmin * TYPICAL_STOP_ATR * atr / tick * tv
        need = unlock_equity(risk, max_risk_pct)
        (fits if need <= equity else locked).append({"code": code, "min_lot_risk": round(risk, 2), "unlock": round(need, 2)})
    locked.sort(key=lambda r: r["unlock"])
    base = prev or 0
    progress = None if not nxt else round(max(0.0, min(100.0, (equity - base) / (nxt - base) * 100)))
    return {"equity": equity, "prev": prev, "next": nxt, "progress": progress,
            "fits": sorted(fits, key=lambda r: r["min_lot_risk"]), "locked": locked}


def ladder_line(lad: dict | None) -> str | None:
    if not lad:
        return None
    bar = ""
    if lad["progress"] is not None:
        k = round(lad["progress"] / 10)
        bar = " " + "▰" * k + "▱" * (10 - k) + f" {lad['progress']}% to ${lad['next']:,.0f}"
    s = f"🪜 ${lad['equity']:,.2f}{bar}"
    if lad["fits"]:
        s += " · fits now: " + ", ".join(r["code"] for r in lad["fits"][:6])
    if lad["locked"]:
        # Policy P1: say what doesn't fit and why - never a balance to deposit up to.
        s += " · too big for your cap at a normal stop: " + ", ".join(
            f"{r['code']} (min lot ≈ ${r['min_lot_risk']:,.2f})" for r in lad["locked"][:3])
    return s


# --- risk steps --------------------------------------------------------------
def risk_advice(trades: list[dict], equity: float | None, risk_pct: float, days: int = 45) -> dict:
    """Suggest stepping risk up after a good run, or down after a drawdown. Never changes settings."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    ts = sorted((t for t in trades if t.get("close_time", "") >= since and not str(t.get("id", "")).startswith("sim:")),
                key=lambda t: t["close_time"])
    last = ts[-20:]
    out = {"risk_pct": risk_pct, "suggest": risk_pct, "n": len(last), "action": "hold"}
    if not equity or len(last) < 10:
        out["text"] = (f"Keep risk at {risk_pct:g}% - Kora wants 10+ closed live trades in the last {days} days "
                       "before suggesting a change.")
        return out
    net = sum(t["pnl"] for t in last)
    start_eq = equity - sum(t["pnl"] for t in ts)
    run, peak, dd = start_eq, start_eq, 0.0
    for t in ts:
        run += t["pnl"]
        peak = max(peak, run)
        dd = max(dd, (peak - run) / peak * 100 if peak > 0 else 0.0)
    cur_dd = (peak - equity) / peak * 100 if peak > 0 else 0.0
    wins = sum(1 for t in last if t["pnl"] > 0)
    out.update(net=round(net, 2), drawdown=round(dd, 1), current_dd=round(cur_dd, 1), wins=wins)
    if cur_dd >= 10:
        out.update(action="down", suggest=max(RISK_FLOOR, risk_pct - RISK_STEP))
        out["text"] = (f"You're {cur_dd:.0f}% below your recent peak. Step risk down to {out['suggest']:g}% until "
                       "you're back within 5% of it. Smaller losses make the climb back shorter.")
    elif net > 0 and dd < 10 and cur_dd < 5 and risk_pct < RISK_CAP:
        out.update(action="up", suggest=min(RISK_CAP, risk_pct + RISK_STEP))
        out["text"] = (f"Last {len(last)} trades: {wins} wins, {'+' if net >= 0 else '-'}${abs(net):,.2f}, worst dip "
                       f"{dd:.0f}%. You've earned a small step up: {risk_pct:g}% → {out['suggest']:g}% "
                       f"(cap {RISK_CAP:g}%). Change it in Settings if you agree.")
    else:
        out["text"] = (f"Hold risk at {risk_pct:g}% - last {len(last)} trades "
                       f"{'+' if net >= 0 else '-'}${abs(net):,.2f}, worst dip {dd:.0f}%.")
    return out
