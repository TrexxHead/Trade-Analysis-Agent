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
        pr = c.get("precision") or {}
        if pr.get("possible"):
            return (f"Not at full size. Your minimum lot is too big for this stop, but a precision entry on the {pr['tf']} "
                    f"fits: {pr['lots']:g} lot, stop no wider than {pr['stop']}, risking ${pr['risk_usd']:,.2f}, "
                    f"about {pr['rr1']:.1f}R to TP1. Only take it on a {pr['tf']} confirmation.")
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


def why_no_entry(rep: dict) -> list[str]:
    """Plain reasons a strong trend still has no entry: conviction says WHICH WAY, a setup says WHERE and WHEN."""
    if not rep or rep.get("candidates"):
        return []
    sig = {s.get("n", ""): str(s.get("s", "")) for s in rep.get("signals") or []}
    bias = rep.get("bias")
    out = []
    import re as _re
    loc = next((v for k, v in sig.items() if k.startswith("Location")), "")
    m = _re.search(r"(Premium|Discount|Equilibrium)\D*(\d+)", loc, _re.I)
    if m:
        z = m.group(1).lower()
        if bias == "Bearish" and z == "discount":
            out.append(f"Price is already in the discount part of the range ({m.group(2)}%). Selling here is selling low; I wait for a rally into premium or resistance.")
        elif bias == "Bullish" and z == "premium":
            out.append(f"Price is already in the premium part of the range ({m.group(2)}%). Buying here is buying high; I wait for a pullback into discount or support.")
    rsi = next((v for k, v in sig.items() if k.startswith("RSI")), "")
    try:
        rv = float(rsi.split()[0])
        if bias == "Bearish" and rv < 35:
            out.append(f"RSI {rv:.0f}: the move down is stretched. Late shorts here get squeezed.")
        elif bias == "Bullish" and rv > 65:
            out.append(f"RSI {rv:.0f}: the move up is stretched. Late longs here get caught in the pullback.")
    except (ValueError, IndexError):
        pass
    if "compress" in next((v for k, v in sig.items() if k.startswith("Volatility")), "").lower():
        out.append("Volatility is compressed: no momentum to ride yet. I wait for the expansion or a clean break.")
    lv = sorted(rep.get("key_levels") or [], key=lambda k: abs(k.get("distance_atr") or 9))
    want = "resistance" if bias == "Bearish" else "support" if bias == "Bullish" else None
    tgt = next((k for k in lv if k.get("kind") == want), None)
    if tgt:
        d = rep.get("digits", 2)
        out.append(f"The level I'd {'sell' if bias == 'Bearish' else 'buy'} from is {tgt['tf']} {want} at {tgt['price']:,.{d}f} "
                   f"({tgt['distance_atr']:+} ATR away). Let price come to it and reject.")
    if not out:
        out.append("My entries need a trigger (pullback to a level, breakout and retest, liquidity sweep) and at least 2:1 reward. None has printed yet.")
    return out[:3]
