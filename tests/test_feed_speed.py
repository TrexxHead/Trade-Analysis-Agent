"""Feed lag (Dec 2026): prices in the hub froze and the feed chip's "ms" climbed into the thousands.

Causes found: mt5_local.tick() slept up to 3 s for every market with no price (closed, or not on the account) on
every 2 s tick; the feed polled / streamed every catalogue market, watched or not; and the chip showed the candle
download time, not how old the prices were. These tests keep the feed fast and honest."""
import asyncio
import json
import sys
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import pytest

from src.analyst.config import instruments
from src.store.db import get_connection, kv_set
from tests.test_sources import fake_mt5_module


@pytest.fixture
def mt5(monkeypatch):
    mod = fake_mt5_module()
    monkeypatch.setitem(sys.modules, "MetaTrader5", mod)
    from src.ingest import mt5_local
    monkeypatch.setattr(mt5_local, "_mt5", None)
    mt5_local._NO_TICK.clear()
    return mt5_local, mod


def test_a_market_with_no_price_never_stalls_the_feed(mt5):
    mt5_local, mod = mt5
    selects = []
    mod.symbol_info_tick = lambda s: None                      # closed, or not on this account
    mod.symbol_select = lambda s, on: selects.append(s) or True
    t0 = time.perf_counter()
    for _ in range(5):                                          # five feed ticks in a row
        assert mt5_local.tick("Japan 225") is None
    assert time.perf_counter() - t0 < 0.2                       # was 5 x 3 s = 15 s
    assert selects == ["Japan 225"]                             # asked into Market Watch once a minute, not every tick


def test_mt5_feed_reads_only_the_live_markets(mt5):
    mt5_local, mod = mt5
    asked = []
    Tick = namedtuple("Tick", "time bid ask")
    mod.symbol_info_tick = lambda s: asked.append(s) or Tick(1764000000, 10.0, 10.2)
    from src.live.sources import MT5Source
    src = MT5Source(instruments())
    src.set_live({"XAUUSD", "V75"})
    asyncio.run(src.start())
    snap = src.snapshot()
    assert set(snap["quotes"]) == {"XAUUSD", "V75"}
    assert set(asked) <= {"XAUUSD", "Volatility 75 Index"}      # nothing else polled every 2 s
    src.set_live({"XAUUSD", "V75", "BOOM1000"})                  # a market joins (you opened its chart)
    snap = src.snapshot()
    assert "BOOM1000" in snap["quotes"] and "BOOM1000" in snap["specs"]


class _WS:
    def __init__(self):
        self.sent = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))


def test_deriv_streams_ticks_only_for_the_live_markets():
    from src.live.sources import DerivSource
    src = DerivSource(instruments())
    src.ws = _WS()
    src.set_live({"V75", "XAUUSD"})
    asyncio.run(src.apply_live())
    subs = {m["ticks"] for m in src.ws.sent if "ticks" in m}
    assert subs == {"R_75", "frxXAUUSD"}
    src.ws.sent.clear()
    asyncio.run(src.apply_live())                               # nothing changed: no re-subscribe
    assert src.ws.sent == []
    src.set_live({"V75"})
    asyncio.run(src.apply_live())
    assert src.ws.sent[0] == {"forget_all": "ticks"} and [m["ticks"] for m in src.ws.sent[1:]] == ["R_75"]


def _svc(tmp_path):
    from src.analyst import service as S
    svc = S.KoraService.__new__(S.KoraService)
    svc.conn = get_connection(tmp_path / "t.db")
    svc.all_instruments = instruments()
    return svc


def test_live_set_is_the_scan_list_plus_positions_and_open_charts(tmp_path):
    svc = _svc(tmp_path)
    kv_set(svc.conn, "settings", {"watchlist": ["XAUUSD", "V75"]})
    kv_set(svc.conn, "positions", [{"id": "1", "code": "BOOM1000", "direction": "buy"}])
    now = datetime.now(timezone.utc)
    kv_set(svc.conn, "chart_views", {"GBPUSD": now.isoformat(), "EURUSD": (now - timedelta(hours=2)).isoformat()})
    live = svc.live_codes()
    assert {"XAUUSD", "V75", "BOOM1000", "GBPUSD"} <= live
    assert "EURUSD" not in live                                 # looked at two hours ago: no longer streamed
    assert "CRASH500" not in live                               # in the catalogue, not needed live
    svc.conn.close()


def test_a_long_scan_keeps_prices_flowing(tmp_path):
    svc = _svc(tmp_path)
    wrote = []
    svc.write_feed = lambda: wrote.append(1) or setattr(svc, "_last_feed", time.monotonic())
    svc._last_feed = time.monotonic() - 10                       # a scan has been running 10 s
    asyncio.run(svc.breathe())
    asyncio.run(svc.breathe())                                   # straight after: not due again
    assert wrote == [1]
    svc.conn.close()


def test_the_feed_chip_says_how_old_prices_are():
    from src.dashboard.data import price_freshness
    assert price_freshness(2) == "live"
    assert price_freshness(25) == "updated 25 s ago"
    assert price_freshness(600) == "updated 10 min ago"
