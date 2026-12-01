"""How Kora frames a setup for you: scalp / intraday / swing, the 2:1 target,
and a blunt one-line call. Honest, but not timid - she trades like you do."""
from __future__ import annotations

STYLE = {"M1": "Scalp", "M5": "Scalp", "M15": "Intraday", "M30": "Intraday", "H1": "Intraday", "H4": "Swing", "D1": "Swing"}
HOLD = {"Scalp": "minutes, in and out", "Intraday": "a few hours, flat by the close", "Swing": "a day to a few days"}


def style_of(c: dict) -> str:
    return STYLE.get(c.get("timeframe") or "H1", "Intraday")


def rr_target(c: dict, min_rr: float = 2.0) -> float:
    """Price that pays `min_rr` times the risk."""
    risk = abs(c["entry"] - c["stop"])
    return c["entry"] + risk * min_rr if c["direction"] in ("long", "buy") else c["entry"] - risk * min_rr


def best_rr(c: dict) -> float:
    return max(c.get("rr1") or 0, c.get("rr2") or 0)


def call(c: dict, min_rr: float = 2.0, appetite: str = "bold", weak_symbol: bool = False) -> str:
    """Kora's straight answer on a setup."""
    sz = c.get("sizing") or {}
    if sz.get("tradable") is False:
        return "Skip. Your account can't size this within your risk limits, so don't force it."
    grade, conf, rr = c.get("grade"), c.get("confidence", 0), best_rr(c)
    if rr < min_rr * 0.75:
        return f"Skip. It only pays {rr:.1f}R; I want {min_rr:g}:1 or better, and this structure doesn't give it."
    if grade == "A" and conf >= 70:
        msg = "Take it. A-grade with the odds on your side" + ("; bold play: add a second entry on a clean retest." if appetite == "bold" else ".")
    elif grade in ("A", "B") and conf >= 60:
        msg = "Take it at half size. Good, not great, so earn the right to size up."
    else:
        msg = "Watch it, don't trade it yet. Wait for the trigger to confirm."
    if rr < min_rr:
        msg += f" Aim for the {min_rr:g}R target, not TP1 ({rr:.1f}R isn't enough on its own)."
    if weak_symbol:
        msg += " Careful: this is your weakest market lately, so keep it small."
    return msg
