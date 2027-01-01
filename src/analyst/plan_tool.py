"""The chart's long/short planning tool: what a scenario would risk, display only.

You draw entry, stop and target; this answers, from the broker's own contract details and your account:
how many lots fit your risk %, what that risks and could make in money, what the spread costs you, the
reward:risk before and after the spread, and whether even the minimum lot fits your ceiling.

It never sizes anything automatically and there is no order button anywhere: Kora is read-only (ADR-001).
The spread is charged the honest way: a buy fills at the ask and is stopped at the bid, so the stop is
effectively one spread further away and the target one spread nearer.
"""
from __future__ import annotations

from html import escape as _esc

from src.analyst.sizing import size_plan


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def scenario(direction: str, entry: float, stop: float, tp: float | None, *, spec: dict | None, equity: float | None,
             free_margin: float | None = None, risk_pct: float = 1.0, max_risk_pct: float = 3.0,
             spread: float | None = None, digits: int = 2) -> dict:
    buy = direction == "buy"
    entry, stop, tp = _f(entry), _f(stop), _f(tp)
    if entry is None or stop is None or entry == stop:
        return {"error": "Entry and stop must be two different prices."}
    if (buy and stop >= entry) or (not buy and stop <= entry):
        return {"error": f"For a {'buy' if buy else 'sell'} the stop must be {'below' if buy else 'above'} the entry."}
    sp = max(0.0, spread or 0.0)
    dist = abs(entry - stop)
    eff_stop = stop - sp if buy else stop + sp               # one spread further: that is what the stop really costs
    rr_gross = abs(tp - entry) / dist if tp is not None else None
    rr_net = max(0.0, abs(tp - entry) - sp) / (dist + sp) if tp is not None else None
    out = {"direction": "buy" if buy else "sell", "entry": entry, "stop": stop, "tp": tp, "spread": sp if spread is not None else None,
           "stop_distance": dist, "spread_pct_of_stop": (sp / dist * 100) if spread is not None else None,
           "rr_gross": rr_gross, "rr_net": rr_net, "risk_pct_target": risk_pct,
           "display_only": True}
    sz = size_plan({"entry": entry, "stop": eff_stop, "rr1": rr_net or 0}, spec, equity, risk_pct, free_margin, None, max_risk_pct)
    out["sizing"] = sz
    warns = []
    if spread is None:
        warns.append("no live spread yet")
    elif out["spread_pct_of_stop"] >= 10:
        warns.append(f"spread is {out['spread_pct_of_stop']:.0f}% of the stop")
    if sz.get("tradable") is False:
        warns.append("min lot too big for your ceiling" if "ceiling" in (sz.get("reason") or "") else (sz.get("reason") or "can't size"))
    out["warnings"] = warns
    return out


def describe(sc: dict, digits: int = 2) -> dict:
    """Short text for the chart label and a fuller line for the selection bar."""
    if sc.get("error"):
        return {"error": sc["error"]}
    sz = sc["sizing"]
    if sc.get("rr_net") is None:
        net = "no target"
    elif sc.get("spread") is None:
        net = f"{sc['rr_gross']:.2f}R before the spread"
    else:
        net = f"{sc['rr_net']:.2f}R after the spread ({sc['rr_gross']:.2f}R before)"
    sp = (f"spread {sc['spread']:.{digits}f} ({sc['spread_pct_of_stop']:.0f}% of the stop)" if sc.get("spread") is not None
          else "spread unknown until a live price arrives")
    if sz.get("lots") is not None:
        risk_text = f"${sz['risk_usd']:,.2f} ({sz['risk_pct']:.1f}%)"
        head = f"<b>{sz['lots']:g} lots</b> risks <b>{risk_text}</b>"
        if sz.get("reward_usd"):
            head += f", target pays about ${sz['reward_usd']:,.2f}"
        chart = {"lots": f"{sz['lots']:g}", "risk_text": risk_text, "warn": ", ".join(sc["warnings"]) or None}
    else:
        head = _esc(sz.get("reason") or "Can't size without account equity and contract details.")
        chart = {"lots": None, "risk_text": None, "warn": ", ".join(sc["warnings"]) or None}
    extra = f" · {_esc(sz['reason'])}" if sz.get("lots") is not None and sz.get("reason") else ""
    html = (f"{head} · {net} · {sp}{extra}. Your risk setting: {sc['risk_pct_target']:g}%. "
            "Display only: Kora never places or sizes a trade.")
    return {"html": html, "chart": chart}
