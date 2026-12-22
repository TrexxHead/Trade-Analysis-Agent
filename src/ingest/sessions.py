"""Each market's real trading hours, learned from its own candle history.

Why: Deriv's index feeds (US30, NAS100, US500, GER40) close every night, gold has a daily break, and the USD basket
doesn't trade at weekends. A fixed "FX closes Friday 21:00" rule can't know that, so a closed market used to look like
a broken feed ("Data unavailable"). Here every hour of the week (Monday 00:00 UTC = slot 0, up to 167) counts as open
only if the market printed an H1 bar in that hour in at least a third of the recent weeks we have. A stray bar or a
holiday doesn't move the map.

Everything is in UTC, like the candles. When there isn't enough history (under 3 weeks) the caller falls back to
the asset-class rule (`briefing.market_open`).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

KEY = "trading_hours"
WEEKS = 6
MIN_WEEKS = 3


def _slot(t: datetime) -> int:
    return t.weekday() * 24 + t.hour


def _week(t: datetime) -> int:
    return (t - datetime(1970, 1, 5, tzinfo=timezone.utc)).days // 7      # 1970-01-05 was a Monday


def _parse(s) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def learn(bars_h1: list[dict], now: datetime, weeks: int = WEEKS) -> dict | None:
    """Hour-of-week map from finished H1 bars. None if the history is too short to trust."""
    start, end = now - timedelta(weeks=weeks), now - timedelta(hours=1)
    times = [t for t in (_parse(b.get("time")) for b in bars_h1 or []) if t and start <= t < end]
    if not times or (end - min(times)).days < 7 * MIN_WEEKS:
        return None
    covered = len({_week(t) for t in times})
    need = max(1, math.ceil(covered / 3))
    seen: dict[int, set] = {}
    for t in times:
        seen.setdefault(_slot(t), set()).add(_week(t))
    slots = sorted(s for s, w in seen.items() if len(w) >= need)
    return {"slots": slots, "weeks": covered, "learned_at": now.isoformat(timespec="seconds"), "bars": len(times)}


def is_open(hmap: dict, now: datetime) -> bool:
    return _slot(now) in set(hmap.get("slots") or [])


def next_open(hmap: dict, now: datetime) -> datetime | None:
    slots = set(hmap.get("slots") or [])
    t = now.replace(minute=0, second=0, microsecond=0)
    for _ in range(24 * 8):
        t += timedelta(hours=1)
        if _slot(t) in slots:
            return t
    return None


def market_open(code: str, kind: str, now: datetime, hours: dict | None) -> bool:
    """Learned hours when we have them, else the asset-class rule."""
    h = (hours or {}).get(code)
    if h and h.get("slots"):
        return is_open(h, now)
    from src.analyst.briefing import market_open as by_class
    return by_class(kind or "", now)


def reopens(code: str, now: datetime, hours: dict | None) -> str | None:
    h = (hours or {}).get(code)
    t = next_open(h, now) if h and h.get("slots") else None
    return t.strftime("%a %H:%M UTC") if t else None


def summary(hmap: dict | None) -> str:
    """Plain words for the Data health page, e.g. 'Mon–Fri 06:00–21:00 UTC' or '24/7'."""
    if not hmap or not hmap.get("slots"):
        return "not learned yet"
    s = set(hmap["slots"])
    if len(s) == 168:
        return "24/7"
    days = "Mon Tue Wed Thu Fri Sat Sun".split()
    open_days = [d for d in range(7) if any(d * 24 + h in s for h in range(24))]
    full = [d for d in open_days if all(d * 24 + h in s for h in range(24))]
    closed_h = sorted({h for d in range(1, 4) for h in range(24) if d * 24 + h not in s})    # Tue–Thu: no weekend edges
    span = f"{days[open_days[0]]}–{days[open_days[-1]]}" if open_days else "never"
    if not closed_h:
        return f"{span}, around the clock" if len(full) >= 3 else span
    return f"{span}, closed {_ranges(closed_h)} UTC each day"


def _ranges(hours: list[int]) -> str:
    if hours and hours[0] == 0 and hours[-1] == 23 and len(hours) < 24:     # a close that runs past midnight
        k = next(i for i in range(1, len(hours)) if hours[i] != hours[i - 1] + 1)
        hours = hours[k:] + hours[:k]
    out, i = [], 0
    while i < len(hours):
        j = i
        while j + 1 < len(hours) and hours[j + 1] == (hours[j] + 1) % 24:
            j += 1
        out.append(f"{hours[i]:02d}:00–{(hours[j] + 1) % 24:02d}:00")
        i = j + 1
    return ", ".join(out)


def refresh(conn, codes: list[str], sources: list[str], now: datetime | None = None, path=None) -> dict:
    """Re-learn every market from the local candle store (newest source first) and save it in kv."""
    from src.store import candles as CS
    from src.store.db import kv_get, kv_set
    now = now or datetime.now(timezone.utc)
    out = dict(kv_get(conn, KEY, {}) or {})
    for code in codes:
        for src in sources:
            try:
                h = learn(CS.load(src, code, "H1", 24 * 7 * (WEEKS + 1), path=path), now)
            except Exception:
                h = None
            if h:
                out[code] = {**h, "src": src}
                break
    kv_set(conn, KEY, out)
    return out
