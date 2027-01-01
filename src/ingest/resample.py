"""Build longer candles from shorter ones, causally.

Deriv's candle feed stops at one day, so the chart's weekly view (W1) is built here from daily bars.
A week starts Monday 00:00 UTC, the same boundary MT5 and most charting tools use. The newest week is
still forming until its last day has closed: `forming(...)` says so, and the chart labels it that way.
Only bars inside a week go into that week: nothing from a later bar ever reaches an earlier candle.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

WEEK_S = 7 * 86400


def _dt(t: str) -> datetime:
    d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def week_start(t: str) -> datetime:
    d = _dt(t).astimezone(timezone.utc)
    d = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return d - timedelta(days=d.weekday())


def weekly(daily: list[dict]) -> list[dict]:
    """Daily candles (oldest first) -> weekly candles keyed by the Monday they start on."""
    out: list[dict] = []
    cur_key = None
    for c in daily:
        k = week_start(c["time"])
        if k != cur_key:
            cur_key = k
            out.append({"time": k.isoformat(), "open": c["open"], "high": c["high"], "low": c["low"],
                        "close": c["close"], "volume": c.get("volume") or 0, "bars": 1})
            continue
        w = out[-1]
        w["high"] = max(w["high"], c["high"])
        w["low"] = min(w["low"], c["low"])
        w["close"] = c["close"]
        w["volume"] = (w.get("volume") or 0) + (c.get("volume") or 0)
        w["bars"] += 1
    return out


def forming(candle: dict, tf_seconds: int, now: datetime | None = None) -> bool:
    """True while the bar that opened at candle['time'] has not closed yet."""
    now = now or datetime.now(timezone.utc)
    return _dt(candle["time"]) + timedelta(seconds=tf_seconds) > now
