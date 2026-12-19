"""The shared, timestamped facts an agent sees, built in Python from Kora's own database.

Two packets per setup:
- market(): finished candles, raw indicator values, spread, trading hours and news. Kora's direction, structure read,
  setup, score and reasons are left out, so Atlas's first read is independent.
- plan(): Kora's plan, the policy decision with its reasons, the forward evidence and the costs. Atlas sees it only
  in its second pass.

What never leaves the PC: account numbers, balance and equity in money, positions' money values, journal notes,
names and keys. Sizing goes as risk percentages only.
"""
from __future__ import annotations

from datetime import datetime, timedelta

BARS = {"H4": 30, "H1": 48, "M15": 32}
REDACTION_VERSION = "r1"
# words that must never appear in what is sent to another provider (S1.03; credentials and account identity)
FORBIDDEN = (r"\blogin\b", r"account\s*(number|no\.?|id|balance)", r"\bequity\s*[:=$]", r"\bbalance\s*[:=$]",
             r"password", r"api[_ ]?key", r"\bserver\s*[:=]", r"\bticket\s*[:=#]", r"[\w.+-]+@[\w-]+\.[a-z]{2,}",
             r"journal note", r"sk-[a-z0-9]{8,}")
RAW_READS = ("close", "ema20", "ema50", "ema200", "rsi", "adx", "atr", "atr_pct", "vwap", "bb_squeeze")


def _fmt(x, d: int) -> str:
    try:
        return f"{float(x):.{d}f}"
    except (TypeError, ValueError):
        return "-"


def bars_block(bars: list[dict], digits: int, n: int) -> str:
    rows = [f"{str(b['time'])[:16]} {_fmt(b['open'], digits)} {_fmt(b['high'], digits)} {_fmt(b['low'], digits)} "
            f"{_fmt(b['close'], digits)}" for b in (bars or [])[-n:]]
    return "\n".join(rows)


def market(rep: dict, bars_by_tf: dict, now: datetime, hours_summary: str | None = None, spread: dict | None = None,
           news: list[dict] | None = None) -> str:
    from src.ingest.quality import closed_bars
    d = int(rep.get("digits") or 2)
    out = [f"MARKET {rep['code']} ({rep.get('kind') or 'unknown kind'})",
           f"As of {now.isoformat(timespec='minutes')} UTC. Last price {_fmt(rep.get('price'), d)}. "
           f"Execution timeframe {rep.get('exec_tf') or 'H1'}."]
    if hours_summary:
        out.append(f"Trading hours (learned from its candles): {hours_summary}.")
    if spread:
        out.append("Spread: " + ", ".join(f"{k} {v}" for k, v in spread.items() if v is not None) + ".")
    reads = rep.get("reads") or {}
    for tf in ("H4", "H1"):
        r = reads.get(tf) or {}
        vals = ", ".join(f"{k} {_fmt(r[k], d if k in ('close', 'ema20', 'ema50', 'ema200', 'vwap', 'atr') else 2)}"
                         for k in RAW_READS if r.get(k) is not None)
        if vals:
            out.append(f"{tf} indicator values (raw numbers only): {vals}.")
    for tf, n in BARS.items():
        bars = (bars_by_tf or {}).get(tf)
        if bars:
            fin = closed_bars(bars, tf, now)[0]
            out.append(f"\n{tf} finished candles, oldest first (time UTC, open high low close):\n" + bars_block(fin, d, n))
    if news:
        out.append("\nHigh-impact news in the next 24 h: " + "; ".join(f"{e.get('time', '')[:16]} {e.get('currency', '')} "
                                                                       f"{e.get('title', '')}" for e in news[:6]))
    else:
        out.append("\nNo high-impact news for this market's currencies in the next 24 h (calendar has no 'actual' figures).")
    return "\n".join(out)


def redaction_problems(text: str) -> list[str]:
    """Forbidden words found in a packet (empty = clean). A dirty packet is never sent."""
    import re
    low = (text or "").lower()
    return [w for w in FORBIDDEN if re.search(w, low)]


def missing_inputs(rep: dict, bars_by_tf: dict, spread: dict | None, hours_summary: str | None) -> list[str]:
    out = [f"{tf} candles" for tf in BARS if not (bars_by_tf or {}).get(tf)]
    if not spread:
        out.append("spread")
    if not hours_summary:
        out.append("learned trading hours")
    reads = rep.get("reads") or {}
    if not reads.get("H1"):
        out.append("H1 indicator values")
    out.append("actual economic release figures (calendar has none)")
    return out


def plan(rep: dict, cand: dict, decision: dict, evidence: dict | None, kora: dict) -> str:
    d = int(rep.get("digits") or 2)
    risk = abs(float(cand["entry"]) - float(cand["stop"])) or None
    atr = rep.get("atr")
    sz = cand.get("precision") if cand.get("fit") == "precision" else cand.get("sizing") or {}
    lines = [
        f"KORA'S PLAN on {rep['code']} {cand.get('timeframe') or rep.get('exec_tf')}: {cand.get('setup_name') or cand.get('setup')}",
        f"Direction {cand['direction']}, {cand.get('entry_type', 'market')} entry {_fmt(cand['entry'], d)}, stop {_fmt(cand['stop'], d)}, "
        f"target 1 {_fmt(cand['tp1'], d)}" + (f", target 2 {_fmt(cand['tp2'], d)}" if cand.get("tp2") else "")
        + (f". Planned reward:risk {cand['rr1']}" if cand.get("rr1") else "") + ".",
        (f"Stop distance {risk / atr:.2f} ATR." if risk and atr else ""),
        f"Kora's reasons for: {'; '.join(kora.get('key_points') or []) or 'none listed'}.",
        f"Kora's reasons against: {'; '.join(kora.get('objections') or []) or 'none listed'}.",
        f"Trigger: {cand.get('trigger') or '-'}. Invalidation: {cand.get('invalidation') or '-'}.",
        f"Setup score {cand.get('score', cand.get('confidence'))} (a ranking score, not a probability).",
        f"POLICY DECISION: {decision.get('label')} - "
        + ("; ".join(r['message'] for r in decision.get('reasons') or []) or "no blocking reasons"),
        f"Sizing (display only): risk {sz.get('risk_pct')}% of equity at the broker's minimum size, fit {cand.get('fit') or '-'}."
        if sz.get("risk_pct") is not None else "Sizing: not computed.",
    ]
    ev = evidence or {}
    if ev.get("n"):
        lines.append(f"FORWARD EVIDENCE (this setup on this market, current simulator): {ev.get('label')}. "
                     f"Severe-cost mean {ev.get('mean_severe_r')}, max drawdown {ev.get('max_drawdown_r')}R, "
                     f"halves {ev.get('first_half_mean')} / {ev.get('second_half_mean')}.")
    else:
        lines.append("FORWARD EVIDENCE: none yet on the current simulator.")
    if ev.get("failed"):
        lines.append("Not yet qualified because: " + "; ".join(ev["failed"]) + ".")
    return "\n".join(x for x in lines if x)


def news_for(calendar: list[dict], currencies: list[str], now: datetime) -> list[dict]:
    out = []
    for e in calendar or []:
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if e.get("impact") == "High" and e.get("currency") in set(currencies or []) and now <= t <= now + timedelta(hours=24):
            out.append(e)
    return out
