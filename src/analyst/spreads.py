"""Spread at entry time.

A tight-stop trade can be half-eaten by the spread before it starts, and
spreads aren't constant: they widen at rollover, in the Asian session and
around news. Kora samples the live bid/ask of every watched market every few
minutes and keeps a rolling record per UTC hour, so a setup can show both the
spread right now and the spread you usually pay at the hour it's likely to
fill.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

KEY = "spread_log"
EVERY_S = 300          # one sample per market per 5 minutes is plenty
KEEP = 40              # samples per market per hour of day
WARN_PCT = 10          # spread above this % of the stop gets a warning
_last = 0.0


def record(conn, quotes: dict, now: datetime | None = None, force: bool = False) -> bool:
    global _last
    if not force and time.time() - _last < EVERY_S:
        return False
    _last = time.time()
    hour = f"{(now or datetime.now(timezone.utc)).astimezone(timezone.utc).hour:02d}"
    log = kv_get(conn, KEY, {}) or {}
    n = 0
    for code, q in (quotes or {}).items():
        bid, ask = q.get("bid"), q.get("ask")
        if not bid or not ask or ask <= bid:
            continue
        log.setdefault(code, {}).setdefault(hour, []).append(round(ask - bid, 8))
        log[code][hour] = log[code][hour][-KEEP:]
        n += 1
    if n:
        kv_set(conn, KEY, log)
    return bool(n)


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def typical(conn, code: str, hour: int | None = None, log: dict | None = None) -> float | None:
    """Median spread for a market at an hour of day (UTC), or over all hours."""
    per = (log if log is not None else kv_get(conn, KEY, {}) or {}).get(code) or {}
    if hour is not None and len(per.get(f"{hour:02d}", [])) >= 3:
        return _median(per[f"{hour:02d}"])
    return _median([x for v in per.values() for x in v])


def now_spread(conn, code: str) -> float | None:
    from src.store.db import get_quotes
    q = get_quotes(conn).get(code) or {}
    if q.get("bid") and q.get("ask") and q["ask"] > q["bid"]:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(q["updated_at"])).total_seconds()
        except (KeyError, ValueError, TypeError):
            age = 0
        if age < 900:
            return q["ask"] - q["bid"]
    return None


def line(conn, code: str, cand: dict, entry_hour_utc: int, digits: int = 2, log: dict | None = None) -> str | None:
    """'Spread 0.32 now · usually 0.25 at 14:00 (3% of the stop)', with a warning when it's a real cost."""
    stop = abs(cand["entry"] - cand["stop"]) or None
    now_s = now_spread(conn, code)
    typ = typical(conn, code, entry_hour_utc, log)
    if now_s is None and typ is None:
        from src.analyst.research import DEFAULT_SPREAD
        typ = DEFAULT_SPREAD.get(code)
        if not typ:
            return None
        parts = [f"~{typ:.{digits}f} typical (no live quote yet)"]
    else:
        parts = []
        if now_s is not None:
            parts.append(f"{now_s:.{digits}f} now")
        if typ is not None and (now_s is None or abs(typ - now_s) > 0.15 * max(now_s, 1e-12)):
            parts.append(f"usually {typ:.{digits}f} at {entry_hour_utc:02d}:00 UTC")
    worst = max(x for x in (now_s, typ) if x is not None)
    pct = worst / stop * 100 if stop else None
    s = "Spread " + " · ".join(parts) + (f" · {pct:.0f}% of the stop" if pct is not None else "")
    if pct is not None and pct >= WARN_PCT:
        s = "⚠ " + s + " - a real cost on this stop; prefer the limit entry or skip at news/rollover"
    return s
