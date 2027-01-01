"""Incremental candles (src/ingest/history.py): the same bars as a full download, at a fraction of the data."""
import asyncio
from datetime import datetime, timedelta, timezone

from src.ingest import history as H
from src.store import candles as CS

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


class Feed:
    """A deterministic H1 feed whose forming bar moves as time passes; records how many bars each call asked for."""
    def __init__(self, gap_after: int | None = None):
        self.calls, self.gap_after = [], gap_after

    def bars_until(self, now):
        n = int((now - T0).total_seconds() // 3600) + 1
        out = []
        for i in range(n):
            if self.gap_after is not None and self.gap_after <= i < self.gap_after + 24 * 6:
                continue                                  # the market was shut for six days
            t = T0 + timedelta(hours=i)
            px = 100 + (i % 17) - (i % 5) * 0.5
            forming = i == n - 1
            c = px + (now.minute / 60 if forming else 0.3)
            out.append({"time": t.isoformat(), "open": px, "high": max(px, c) + 1, "low": min(px, c) - 1, "close": c, "volume": 1})
        return out

    def fetch(self, now):
        def f(n):
            self.calls.append(n)
            return self.bars_until(now)[-n:]
        return f


def test_tail_download_gives_the_same_bars_as_a_full_one(tmp_path):
    p = tmp_path / "c.db"
    feed = Feed()
    now = T0 + timedelta(days=30, minutes=10)
    bars, info = H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(now), now=now, path=p)
    assert info["mode"] == "full" and feed.calls == [400]
    for step in (20, 40, 70, 125):                       # four later scans, the forming bar moving each time
        later = now + timedelta(minutes=step)
        bars, info = H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(later), now=later, path=p)
        assert info["mode"] == "tail" and feed.calls[-1] <= 6        # a handful of bars, not 400
        assert bars == feed.bars_until(later)[-400:]                   # identical to downloading everything again


def test_async_path_matches(tmp_path):
    p = tmp_path / "c.db"
    feed = Feed()
    now = T0 + timedelta(days=30, minutes=5)

    def af(now):
        f = feed.fetch(now)

        async def g(n):
            return f(n)
        return g
    asyncio.run(H.get("mt5", "V75", "H1", 300, af(now), now=now, path=p))
    later = now + timedelta(hours=3, minutes=7)
    bars, info = asyncio.run(H.get("mt5", "V75", "H1", 300, af(later), now=later, path=p))
    assert info["mode"] == "tail" and bars == feed.bars_until(later)[-300:]


def test_short_old_or_holed_store_downloads_in_full(tmp_path):
    p = tmp_path / "c.db"
    feed = Feed()
    now = T0 + timedelta(days=30)
    H.get_sync("deriv", "X", "H1", 200, feed.fetch(now), now=now, path=p)
    _, info = H.get_sync("deriv", "X", "H1", 400, feed.fetch(now), now=now, path=p)      # store too short
    assert info["mode"] == "full"
    much_later = now + timedelta(days=40)                                               # 960 bars behind
    _, info = H.get_sync("deriv", "X", "H1", 400, feed.fetch(much_later), now=much_later, path=p)
    assert info["mode"] == "full"
    holed = tmp_path / "h.db"                                                            # a six-day hole in the store
    CS.save("deriv", "Y", "H1", Feed(gap_after=200).bars_until(now), path=holed)
    _, info = H.get_sync("deriv", "Y", "H1", 400, feed.fetch(now), now=now, path=holed)
    assert info["mode"] == "full"


def test_sim_is_never_stored_or_trimmed(tmp_path):
    p = tmp_path / "c.db"
    feed = Feed()
    now = T0 + timedelta(days=30)
    for _ in range(2):
        _, info = H.get_sync("sim", "X", "H1", 100, feed.fetch(now), now=now, path=p)
        assert info["mode"] == "full"
    assert CS.load("sim", "X", "H1", path=p) == []


class WindowFeed(Feed):
    """Like Deriv for markets that close: asked for n bars it returns the bars inside the last n bar-lengths of time,
    which over weekends is fewer than n."""
    def bars_until(self, now):
        out = []
        for i in range(int((now - T0).total_seconds() // 3600) + 1):
            t = T0 + timedelta(hours=i)
            if t.weekday() >= 5:
                continue                                         # shut at the weekend
            px = 100 + (i % 13)
            out.append({"time": t.isoformat(), "open": px, "high": px + 1, "low": px - 1, "close": px + 0.5, "volume": 1})
        return out

    def fetch(self, now):
        def f(n):
            self.calls.append(n)
            start = now - timedelta(hours=n - 1)
            return [b for b in self.bars_until(now) if datetime.fromisoformat(b["time"]) >= start.replace(minute=0)]
        return f


def test_markets_that_close_still_go_incremental(tmp_path):
    p = tmp_path / "c.db"
    feed = WindowFeed()
    now = T0 + timedelta(days=30, hours=14)                     # a Thursday afternoon
    bars, info = H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(now), now=now, path=p)
    assert info["mode"] == "full" and len(bars) < 400            # fewer bars than asked: the weekends
    later = now + timedelta(hours=2)
    bars2, info = H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(later), now=later, path=p)
    assert info["mode"] == "tail" and feed.calls[-1] <= 6
    assert bars2[-1]["time"] == feed.bars_until(later)[-1]["time"]
    assert [b["time"] for b in bars2[-300:]] == [b["time"] for b in feed.bars_until(later)[-300:]]


def test_window_opening_on_a_weekend_still_counts_as_covered(tmp_path):
    feed = WindowFeed()
    for hours in range(0, 24 * 7, 5):                            # every start of the window across a whole week
        p = tmp_path / f"c{hours}.db"
        now = T0 + timedelta(days=30, hours=hours)
        H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(now), now=now, path=p)
        later = now + timedelta(hours=1)
        _, info = H.get_sync("deriv", "XAUUSD", "H1", 400, feed.fetch(later), now=later, path=p)
        assert info["mode"] == "tail", hours
