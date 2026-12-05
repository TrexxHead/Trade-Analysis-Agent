"""Kora's trade coach: reviews one of your trades the way a good mentor would -
what the market did, how your entry and exit compared with what was possible,
whether your stated reasoning holds up, and what to carry forward.

Facts come from the price path around the trade (MFE/MAE, what happened after
you left), the market structure known *at entry*, Kora's own analysis at the
time, your notes/setup/emotion, and your history on similar trades. Works
offline; with a Claude API key Claude writes the feedback from these facts.
"""
from __future__ import annotations

import re
from datetime import datetime

from src.analyst import structure as SM
from src.analyst import ta

REASON_WORDS = ["structure", "trend", "bos", "choch", "break", "retest", "zone", "supply", "demand", "fvg", "gap", "order block",
                "sweep", "liquidity", "ema", "stoch", "rsi", "level", "support", "resistance", "news", "session", "spike", "drift",
                "pullback", "confirmation", "box", "range", "kora"]
PLAN_WORDS = {"stop": ["stop", "sl", "invalid"], "target": ["target", "tp", "take profit", "exit at"], "risk": ["risk", "lot", "size", "%"]}
TILT_WORDS = ["fomo", "revenge", "bored", "impulsive", "angry", "chase", "greed", "tilt", "frustrat", "fear", "rushed", "gamble"]


def _idx(c, t):
    t = t[:19]
    best = None
    for i, x in enumerate(c):
        if x["time"][:19] <= t:
            best = i
        else:
            break
    return best


def _ny_hour(t: str) -> float | None:
    try:
        from zoneinfo import ZoneInfo
        d = datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
        return d.hour + d.minute / 60
    except Exception:
        return None


def _session(h):
    if h is None:
        return None
    if 2 <= h < 5:
        return "London open"
    if 7 <= h < 10:
        return "New York open"
    if 10 <= h < 16:
        return "New York session"
    if h >= 20 or h < 2:
        return "Asia"
    return "between sessions"


def review(trade: dict, candles: list[dict] | None, kora_note: str | None, similar: list[dict], memory: list[dict] | None = None,
           align: str | None = None) -> dict:
    d = 1 if trade["direction"] == "buy" else -1
    f = {"symbol": trade["symbol"], "direction": trade["direction"], "pnl": trade["pnl"], "open_time": trade["open_time"],
         "close_time": trade["close_time"], "open_price": trade.get("open_price"), "close_price": trade.get("close_price"),
         "setup": trade.get("setup"), "emotion": trade.get("emotion"), "notes": trade.get("notes") or "", "kora_at_entry": kora_note,
         "alignment": align}
    risk = trade.get("risk_amount")
    f["r"] = round(trade["pnl"] / risk, 2) if risk else None
    went, improve, lessons = [], [], []
    c = candles or []
    io = _idx(c, trade["open_time"]) if c else None
    ic = _idx(c, trade["close_time"]) if c else None
    if c and io is not None and ic is not None and ic >= io and trade.get("open_price"):
        atr = ta.atr(c, 14)
        a = atr[io] or atr[-1] or 1e-9
        win = c[io:ic + 1]
        ep, xp = trade["open_price"], trade.get("close_price") or c[ic]["close"]
        mfe = max((x["high"] - ep) if d > 0 else (ep - x["low"]) for x in win)
        mae = max((ep - x["low"]) if d > 0 else (x["high"] - ep) for x in win)
        got = d * (xp - ep)
        f.update(mfe_atr=round(mfe / a, 2), mae_atr=round(mae / a, 2), captured_atr=round(got / a, 2), held_candles=ic - io)
        if mfe > 0:
            f["exit_efficiency_pct"] = round(max(-100.0, got / mfe * 100), 0)
        after = c[ic + 1:ic + 21]
        if after:
            further = max((x["high"] - xp) if d > 0 else (xp - x["low"]) for x in after)
            against = max((xp - x["low"]) if d > 0 else (x["high"] - xp) for x in after)
            f.update(after_more_atr=round(further / a, 2), after_against_atr=round(against / a, 2))
        try:
            st = SM.analyse(c[:io + 1])["state"]
        except Exception:
            st = {}
        f["structure_at_entry"] = st.get("summary")
        pro, con, _ = SM.confluence(st, "long" if d > 0 else "short")
        f["structure_for"], f["structure_against"] = pro, con
        # --- judgements from the price path
        if mfe / a >= 1.0 and got <= 0:
            improve.append(f"Price moved {mfe / a:.1f} ATR in your favour before this closed at a {'loss' if trade['pnl'] < 0 else 'scratch'} - "
                           "a rule like 'stop to breakeven at +1R' or taking half at 1R would have protected it.")
            lessons.append("Protect open profit: move the stop to breakeven (or bank half) once a trade is +1R.")
        elif f.get("exit_efficiency_pct") is not None and f["exit_efficiency_pct"] >= 60 and got > 0:
            went.append(f"Good exit: you captured {f['exit_efficiency_pct']:.0f}% of the best move available.")
        elif got > 0 and f.get("exit_efficiency_pct") is not None and f["exit_efficiency_pct"] < 35:
            improve.append(f"You banked only {f['exit_efficiency_pct']:.0f}% of the {mfe / a:.1f} ATR move that was available - "
                           "consider a fixed target (e.g. 2R) or trailing the stop instead of a discretionary exit.")
        if mae / a >= 1.5 and trade["pnl"] < 0:
            improve.append(f"The trade went {mae / a:.1f} ATR against you - that's a wide stop for this market; a structure-based stop "
                           "(just beyond the sweep or swing) keeps losses near 1R.")
        if f.get("after_more_atr", 0) >= 1.5 and got > 0:
            improve.append(f"After you closed, price ran another {f['after_more_atr']:.1f} ATR your way - a runner (half off, rest trailed) would have caught some of it.")
        elif f.get("after_against_atr", 0) >= 1.5 and got > 0:
            went.append(f"Well-timed exit: price reversed {f['after_against_atr']:.1f} ATR right after you closed.")
        if con:
            improve.append("Structure at entry was against you: " + "; ".join(con[:2]) + ".")
        if pro:
            went.append("Structure supported the idea: " + "; ".join(pro[:2]) + ".")
    # --- Kora's view at entry
    if align == "aligned":
        went.append("You traded in line with a plan Kora had live at the time.")
    elif align == "against":
        improve.append("You traded against Kora's bias at entry - fine if you had a reason, but write it down so you can check it later.")
    # --- your reasoning
    notes = (trade.get("notes") or "").lower()
    if len(notes) < 25:
        improve.append("No written justification yet. Two sentences before entry - why here, where you're wrong - is the single best habit for improving.")
        lessons.append("Write the entry reason and the invalidation before clicking buy or sell.")
    else:
        reasons = [w for w in REASON_WORDS if w in notes]
        has = {k: any(w in notes for w in ws) and not re.search(r"\b(no|without|didn'?t set|forgot)( a| the| my)? (" + "|".join(ws) + r")", notes)
               for k, ws in PLAN_WORDS.items()}
        if reasons:
            went.append(f"Your notes give a market reason ({', '.join(reasons[:3])}).")
        else:
            improve.append("Your notes describe feelings or outcome but not a market reason - name the setup and what you saw.")
        if not has["stop"]:
            improve.append("Your notes don't say where the idea was wrong (stop / invalidation).")
        if not has["target"]:
            improve.append("No target in your notes - decide the exit before entry.")
    tilt = [w for w in TILT_WORDS if w in notes or w in (trade.get("emotion") or "").lower()]
    if tilt:
        improve.insert(0, f"Emotion flagged ({', '.join(sorted(set(tilt)))}). Trades taken in that state are worth tracking separately - "
                       "most traders find they lose more there.")
        lessons.append(f"When you notice {tilt[0]}, step away for one candle before entering.")
    # --- timing
    h = _ny_hour(trade["open_time"])
    f["session"] = _session(h)
    # --- your history on similar trades
    if similar:
        wins = sum(1 for t in similar if t["pnl"] > 0)
        tot = sum(t["pnl"] for t in similar)
        f["similar"] = {"n": len(similar), "win_rate": round(wins / len(similar) * 100), "net": round(tot, 2)}
        if len(similar) >= 5:
            (went if tot > 0 else improve).append(
                f"Your record on {trade['symbol']} {trade['direction']}s: {wins}/{len(similar)} winners, net {tot:+.2f}."
                + (" This is a strength - keep doing it." if tot > 0 else " This pattern is costing you; tighten the rules or skip it."))
    # recurring lessons from memory
    if memory:
        for m in memory:
            if any(k in " ".join(improve).lower() for k in re.findall(r"[a-z]{6,}", m["text"].lower())[:3]) and m.get("count", 1) >= 2:
                improve.append(f"This has come up {m['count']} times before: \"{m['text']}\"")
                break
    score = 50 + 10 * len(went) - 8 * len(improve)
    grade = "A" if score >= 70 else "B" if score >= 55 else "C" if score >= 40 else "D"
    summary = (f"Process grade {grade} ({'win' if trade['pnl'] > 0 else 'loss' if trade['pnl'] < 0 else 'scratch'} of {trade['pnl']:+.2f}"
               + (f", {f['r']:+.2f}R" if f.get("r") is not None else "") + "). Grade judges the decision-making, not the result.")
    return {"facts": f, "went_well": went[:5], "improve": improve[:7], "lessons": list(dict.fromkeys(lessons))[:3],
            "grade": grade, "summary": summary}


def as_text(rv: dict) -> str:
    parts = [rv["summary"]]
    if rv["went_well"]:
        parts.append("What went well: " + " ".join(rv["went_well"]))
    if rv["improve"]:
        parts.append("To improve: " + " ".join(rv["improve"]))
    if rv["lessons"]:
        parts.append("Carry forward: " + " ".join(rv["lessons"]))
    return "\n\n".join(parts)


def answer_question(rv: dict, question: str) -> str:
    """Focused offline answer to a question about the trade."""
    q = question.lower()
    f = rv["facts"]
    if re.search(r"stop|sl\b|risk", q):
        return (f"The trade went at most {f.get('mae_atr', '?')} ATR against you and at best {f.get('mfe_atr', '?')} ATR in your favour. "
                + ("A stop inside 1 ATR would have been hit. " if (f.get('mae_atr') or 0) > 1 else "A stop just beyond 1 ATR would have survived. ")
                + "Kora's rule of thumb: put the stop where the idea is wrong (beyond the sweep or swing), then size the lot so that distance = your risk %.")
    if re.search(r"exit|hold|close|target|tp|early|late", q):
        return (f"You captured {f.get('captured_atr', '?')} ATR of a {f.get('mfe_atr', '?')} ATR best move"
                + (f" ({f['exit_efficiency_pct']:.0f}% efficiency)" if f.get("exit_efficiency_pct") is not None else "")
                + f". After you closed, price went {f.get('after_more_atr', '?')} ATR further your way and {f.get('after_against_atr', '?')} ATR against. "
                + "Your Boom/Crash backtests showed banking at 1R (or half at 1R) beat holding for bigger targets.")
    if re.search(r"entry|enter|timing|early", q):
        return (f"At entry: {f.get('structure_at_entry') or 'no structure read'}. Kora at the time: {f.get('kora_at_entry') or 'no analysis on record'}. "
                f"Session: {f.get('session') or 'unknown'}.")
    if re.search(r"emotion|feel|psych|mindset", q):
        return ("Emotion tag: " + (f.get("emotion") or "none") + ". Track emotional trades as their own group in the journal filters - "
                "if they underperform, the fix is a rule (e.g. no entries within 15 minutes of a loss), not more willpower.")
    return as_text(rv)
