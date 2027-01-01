"""Incremental candles: read what Kora already stored, download only the bars since.

Before (Dec 2026) every 15-minute scan re-downloaded the full history of every market and timeframe (220 D1, 300 H4,
400 H1, 400-600 M5/M15 bars), about 0.8 MB a scan for five markets, and every chart opened a new connection and
downloaded its candles again. Now the local store (data/candles.db) answers first and the feed is asked only for the
bars after the last stored one, plus the bar before it (it may have closed since) and the forming bar.

Same bars either way: the tail overwrites the stored forming bar, and a store that is too short, too old or has a
hole gets a full download, exactly as before. Sim data is never stored, so it always takes the full path.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.store import candles as CS

MAX_TAIL = 500          # further behind than this: download in full (a long gap; the old path)
OVERLAP = 2             # bars before the last stored one that are fetched again
HOLE_DAYS = 4           # a gap between stored bars longer than this (weekends are ~2 days) means a hole: full download


def _t(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _has_hole(bars: list[dict]) -> bool:
    lim = timedelta(days=HOLE_DAYS)
    return any(_t(b["time"]) - _t(a["time"]) > lim for a, b in zip(bars, bars[1:]))


def plan(src: str | None, code: str, tf: str, count: int, now: datetime | None = None, path=None) -> tuple[list[dict], int]:
    """(stored bars, how many to download). 0 stored bars or a full count means a full download."""
    if not src or src == "sim":
        return [], count
    have = CS.load(src, code, tf, count, path=path)
    step = CS.TF_MIN.get(tf, 60) * 60
    now = now or datetime.now(timezone.utc)
    # Complete enough: `count` bars, or (markets that close) everything back to the start of the window a full
    # download covers. Deriv answers "count" with a time window, so gold asked for 220 D1 bars gets ~159 trading days.
    # (3 days of slack: the window may open on a weekend or holiday, when there is no bar)
    covers = bool(have) and _t(have[0]["time"]) <= now - timedelta(seconds=step * (count - 1)) + timedelta(days=3)
    if not have or (len(have) < count and not covers) or _has_hole(have):
        return have, count
    behind = int((now - _t(have[-1]["time"])).total_seconds() // step) + 1 + OVERLAP
    if behind > MAX_TAIL:
        return have, count
    return have, max(OVERLAP + 1, behind)


def combine(src: str | None, code: str, tf: str, count: int, have: list[dict], got: list[dict], need: int,
            path=None) -> tuple[list[dict], dict]:
    """Merge a download into the stored bars, save it, and return the latest `count` bars with what happened."""
    if need >= count or not have:
        out = got
        info = {"mode": "full", "downloaded": len(got)}
    elif got and _t(got[0]["time"]) <= _t(have[-1]["time"]):
        out = CS.merge(have, got)
        info = {"mode": "tail", "downloaded": len(got)}
    else:                       # nothing came back: what is stored is still the best we have
        out = have
        info = {"mode": "stored", "downloaded": 0}
    if src and src != "sim" and got:
        try:
            CS.save(src, code, tf, got, path=path)
        except Exception:
            pass
    return out[-count:], info


async def get(src: str | None, code: str, tf: str, count: int, fetch, now: datetime | None = None, path=None):
    """Async: fetch(n) downloads the latest n bars. Returns (bars, info)."""
    have, need = plan(src, code, tf, count, now, path)
    got = await fetch(need)
    if need < count and have and got and _t(got[0]["time"]) > _t(have[-1]["time"]):
        got = await fetch(count)          # the tail didn't overlap the store: fall back to a full download
        need = count
    return combine(src, code, tf, count, have, got or [], need, path)


def get_sync(src: str | None, code: str, tf: str, count: int, fetch, now: datetime | None = None, path=None):
    """The same for synchronous callers (the dashboard's charts): fetch(n) is a plain function."""
    have, need = plan(src, code, tf, count, now, path)
    got = fetch(need)
    if need < count and have and got and _t(got[0]["time"]) > _t(have[-1]["time"]):
        got = fetch(count)
        need = count
    return combine(src, code, tf, count, have, got or [], need, path)

