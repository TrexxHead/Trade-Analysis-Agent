"""Kora watches your open positions and tells you the next step - only when it matters.

Every minute each position is checked against:
  * where it is in R (using your stop, or 1.5 ATR if there's no stop)
  * how much open profit it has given back from its best point
  * Kora's current read of that market (bias flip, a strong opposite setup)
  * market structure on the analysis timeframe (a CHoCH against you)
  * key levels and opposite zones standing between price and your target
  * high-impact news on the instrument's currencies in the next 45 minutes
  * Boom/Crash spike risk when you're on the wrong side of the spikes

Out comes one action - HOLD, PROTECT (stop to breakeven), TAKE PARTIAL,
TIGHTEN or CLOSE - with the reasons. A message goes out only when the action
changes (or escalates), never on a timer, so silence means "hold, nothing new".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

ACTIONS = {  # action: (severity, emoji, headline)
    "HOLD": (0, "🟢", "Hold"),
    "PROTECT": (1, "🟡", "Protect it: move your stop to breakeven"),
    "TIGHTEN": (2, "🟠", "Tighten your stop"),
    "TAKE_PARTIAL": (2, "🟠", "Take partial profit"),
    "CLOSE": (3, "🔴", "Close it"),
}


def _sign(p: dict) -> int:
    return 1 if p["direction"] in ("buy", "long") else -1


def assess(p: dict, rep: dict | None, struct: dict | None, events: list[dict], state: dict, now: datetime | None = None) -> dict:
    """One position -> {action, severity, reasons, r, mfe_r, ...}. `state` carries the best R seen so far."""
    now = now or datetime.now(timezone.utc)
    s = _sign(p)
    entry, cur = p["open_price"], p.get("current_price") or p["open_price"]
    sl, tp = p.get("stop_loss"), p.get("take_profit")
    atr = (rep or {}).get("atr") or 0
    risk = abs(entry - sl) if sl else (atr * 1.5 if atr else 0)
    r = (cur - entry) * s / risk if risk else 0.0
    mfe = max(state.get("mfe_r", r), r)
    prog = (cur - entry) / (tp - entry) if tp and tp != entry else None
    reasons, against = [], 0

    # Kora's read of the market right now
    want = "Bullish" if s > 0 else "Bearish"
    if rep:
        if rep.get("bias") not in (want, "Neutral") and (rep.get("confidence") or 0) >= 60:
            against += 1
            reasons.append(f"My read has turned {rep['bias'].lower()} (conviction {rep['confidence']}) - against your {p['direction']}.")
        opp = next((c for c in rep.get("candidates") or [] if (c["direction"] == "short") == (s > 0) and c["confidence"] >= 65), None)
        if opp:
            against += 1
            reasons.append(f"A {opp['grade']}-grade {opp['setup_name'].lower()} is live the other way (score {opp['confidence']}).")
    # structure
    st = struct or {}
    lb = st.get("last_break")
    if lb and lb.get("type") == "CHoCH" and lb.get("dir") == -s and (lb.get("ago") or 99) <= 8:
        against += 1
        reasons.append(f"Structure just broke against you (CHoCH {lb.get('ago')} bars ago at {lb.get('level'):.{p.get('digits', 2)}f}).")
    zone = st.get("supply_above") if s > 0 else st.get("demand_below")
    blocker = None
    if zone and zone.get("dist_atr") is not None and zone["dist_atr"] <= 0.4 and r > 0:
        blocker = f"{'supply' if s > 0 else 'demand'} zone {zone['dist_atr']} ATR away"
    for k in (rep or {}).get("key_levels") or []:
        d = (k["price"] - cur) * s
        if atr and 0 < d <= 0.3 * atr and (not tp or (tp - k["price"]) * s > 0) and r > 0:
            blocker = blocker or f"{k['tf']} {k['kind']} at {k['price']:.{p.get('digits', 2)}f}, {d / atr:.1f} ATR away"
            break
    if blocker:
        reasons.append(f"Price is running into {blocker} before your target.")
    # news
    soon = []
    for e in events:
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if timedelta(0) <= t - now <= timedelta(minutes=45):
            soon.append(f"{e['currency']} {e['title']} in {int((t - now).total_seconds() // 60)} min")
    if soon:
        reasons.append("High-impact news: " + "; ".join(soon[:2]) + ".")
    # Boom/Crash spikes
    code = p.get("code", "")
    if (code.startswith("BOOM") and s < 0) or (code.startswith("CRASH") and s > 0):
        spike = True
    else:
        spike = False

    # ---- decide
    action = "HOLD"
    if not sl and r <= -1.0:
        action = "CLOSE"
        reasons.insert(0, f"No stop and already {r:.1f}R (ATR-based) against you. The loss is uncapped.")
    elif r <= -0.6 and against >= 2:
        action = "CLOSE"
        reasons.insert(0, f"At {r:+.1f}R with the market turning against you. Waiting for your stop is paying for hope.")
    elif mfe >= 1.0 and r <= mfe * 0.4:
        action = "CLOSE" if (mfe >= 1.5 and r <= 0.2) or r <= 0 else "TIGHTEN"
        reasons.insert(0, f"It was +{mfe:.1f}R and has given back to {r:+.1f}R. Don't let a winner turn into a loser.")
    elif r >= 1.0 and (blocker or against or soon or (prog is not None and prog >= 0.75)):
        action = "TAKE_PARTIAL"
        reasons.insert(0, f"You're +{r:.1f}R" + (f", {prog:.0%} of the way to TP" if prog else "") + ". Bank some of it.")
    elif soon and r > 0.3:
        action = "TIGHTEN"
        reasons.insert(0, f"+{r:.1f}R going into news. Tighten the stop or take some off; spreads and slippage widen.")
    elif r >= 1.0 and sl and (sl - entry) * s < 0:
        action = "PROTECT"
        reasons.insert(0, f"+{r:.1f}R and your stop still risks the full loss. Make it a free trade.")
    elif against >= 2 and r < 0.5:
        action = "TIGHTEN"
        reasons.insert(0, "Two signals have turned against this position. Cut size or tighten the stop.")
    if spike and action in ("HOLD", "PROTECT"):
        reasons.append("You're on the side spikes run against, so a spike can gap straight through your stop.")
    sev, emoji, head = ACTIONS[action]
    return {"action": action, "severity": sev, "emoji": emoji, "headline": head, "reasons": reasons, "r": r, "mfe_r": mfe,
            "progress": prog, "against": against, "news": soon}


def message(p: dict, a: dict, html: bool = True) -> str:
    d = p.get("digits", 2)
    b = (lambda x: f"<b>{x}</b>") if html else (lambda x: x)
    side = "BUY" if _sign(p) > 0 else "SELL"
    pnl = p.get("profit", 0) + p.get("swap", 0)
    title = f"{'DEMO · ' if p.get('acct_kind') == 'demo' else ''}POSITION · {p['code']} {side} {p['volume']:g}"
    lines = [f"{a['emoji']} {b(title)} · {b(a['headline'])}",
             f"Now {p.get('current_price', 0):,.{d}f} · {a['r']:+.1f}R · {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}"
             + (f" · best +{a['mfe_r']:.1f}R" if a["mfe_r"] >= 0.5 else "")]
    for x in a["reasons"][:4]:
        lines.append(f"• {x}")
    tip = {"TAKE_PARTIAL": "Suggestion: close half, move the stop on the rest to breakeven.",
           "PROTECT": "Suggestion: stop to entry (plus spread). The trade can't hurt you after that.",
           "TIGHTEN": "Suggestion: trail the stop behind the last swing, or take a third off.",
           "CLOSE": "Suggestion: close it and wait for a cleaner setup. Flat is a position."}.get(a["action"])
    if tip:
        lines.append(tip)
    lines.append("<i>Your decision, your execution.</i>" if html else "Your decision, your execution.")
    return "\n".join(lines)


def intro(p: dict, a: dict, rep: dict | None, html: bool = True) -> str:
    """First message when Kora spots a new position: where it stands vs her read."""
    b = (lambda x: f"<b>{x}</b>") if html else (lambda x: x)
    side = "BUY" if _sign(p) > 0 else "SELL"
    want = "Bullish" if side == "BUY" else "Bearish"
    view = ""
    if rep:
        if rep.get("bias") == want:
            view = f"With my {rep['bias'].lower()} read (conviction {rep['confidence']}). Good."
        elif rep.get("bias") == "Neutral":
            view = "My read is neutral here, so manage it tightly."
        else:
            view = f"Against my {rep['bias'].lower()} read (conviction {rep['confidence']}). I'll be watching this one closely."
    stop = "No stop-loss set! Add one now." if not p.get("stop_loss") else "Stop is in."
    title = f"Watching your {'DEMO ' if p.get('acct_kind') == 'demo' else ''}{p['code']} {side} {p['volume']:g}"
    return (f"👀 {b(title)}\n{view} {stop}\n"
            f"I'll only message you if something changes: news, structure, a turn in my read, or a profit to protect.")
