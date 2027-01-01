"""M1: every Deriv market is in the catalogue, lists choose what Kora scans, and history is kept for all of them."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.ingest import allmarkets as AM
from src.ingest import catalog as DC


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("KORA_CANDLES_DB", str(tmp_path / "c.db"))
    from src.analyst import config as CFG
    CFG._DERIV_CACHE.clear()
    from src.dashboard.app import app
    return app.test_client()


def test_catalogue_has_every_deriv_market_once():
    from src.analyst.config import instruments, load_watchlist
    core = load_watchlist()["instruments"]
    cat = instruments()
    rows = DC.rows()
    assert len(rows) >= 90
    codes = [m["code"] for m in cat]
    assert len(codes) == len(set(codes))                                    # no clashes with the core codes
    syms = {m.get("deriv_symbol") for m in cat}
    assert all(r["deriv_symbol"] in syms for r in rows)                     # nothing Deriv offers is missing
    by = {m["code"]: m for m in cat}
    for m in core:                                                          # the hand-checked markets keep their codes
        assert by[m["code"]]["symbol"] == m["symbol"] and not by[m["code"]].get("auto")
    assert by["BOOM300"]["spikes"] == "up" and by["CRASH300"]["spikes"] == "down"
    assert by["EURJPY"]["kind"] == "Forex" and by["EURJPY"]["currencies"] == ["EUR", "JPY"]
    assert by["UK100"]["kind"] == "Indices" and by["UK100"]["currencies"] == ["GBP"]
    assert by["V15S"]["deriv_symbol"] == "1HZ15V" and by["JUMP50"]["kind"] == "Synthetics"


def test_codes_for_both_api_spellings():
    legacy = [{"symbol": "frxEURJPY", "display_name": "EUR/JPY", "market": "forex", "submarket": "major_pairs", "pip": 0.001}]
    new = [{"underlying_symbol": "R_50", "underlying_symbol_name": "Volatility 50 Index", "market": "synthetic_index",
            "submarket": "random_index", "pip_size": 0.0001}]
    got = DC.parse_active_symbols(legacy + new)
    assert [DC.instrument(r)["code"] for r in got] == ["EURJPY", "V50"]
    assert DC.instrument(got[1])["digits"] == 4


def test_only_the_scan_list_is_scanned_and_lists_switch_it(hub):
    from src.analyst.config import get_settings, in_view, watchlist_codes
    from src.store.db import kora_connection
    assert hub.post("/api/lists", json={"action": "save", "name": "Jumps", "codes": []}).json["ok"]
    assert hub.post("/api/lists", json={"action": "toggle", "name": "Jumps", "code": "JUMP25"}).json["lists"]["Jumps"] == ["JUMP25"]
    s = get_settings(kora_connection())
    assert "JUMP25" not in watchlist_codes(s)                                # saving a list doesn't change what's scanned
    hub.post("/api/lists", json={"action": "use", "name": "Jumps"})
    s = get_settings(kora_connection())
    assert watchlist_codes(s) == ["JUMP25"]
    assert "XAUUSD" in [m["code"] for m in in_view(s)]                       # the core markets stay listed
    assert len(in_view(s)) < 40                                              # the other ~70 stay on the Markets page
    hub.post("/api/lists", json={"action": "use", "name": "Watchlist"})
    assert watchlist_codes(get_settings(kora_connection()))[0] == "XAUUSD"
    assert hub.post("/api/lists", json={"action": "toggle", "name": "Nope", "code": "JUMP25"}).status_code == 404
    assert hub.post("/api/lists", json={"action": "toggle", "name": "Jumps", "code": "NOPE"}).status_code == 404


def test_markets_page_lists_everything_and_charts_open_for_any(hub):
    r = hub.get("/markets")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for code in ("XAUUSD", "JUMP100", "UK100", "EURNZD", "BOOM50", "STEP500"):
        assert f'data-code="{code}"' in html
    assert "not yet" in html                                                 # honest: no history stored in a fresh install
    assert hub.get("/charts?code=STEP500&tf=H1").status_code == 200


class FakeDeriv:
    def __init__(self):
        self.calls = []

    async def candles(self, sym, tf, n):
        self.calls.append((sym, tf, n))
        step = {"H1": 1, "H4": 4, "D1": 24}[tf]
        end = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        return [{"time": (end - timedelta(hours=step * i)).isoformat(), "open": 1.0, "high": 1.2, "low": 0.9,
                 "close": 1.0 + i / 100, "volume": None} for i in range(n)][::-1]

    async def _call(self, payload):
        return {"active_symbols": []}

    async def close(self):
        pass


def test_sweep_fills_every_market_a_few_at_a_time_then_rests(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("KORA_CANDLES_DB", str(tmp_path / "c.db"))
    from src.analyst.config import instruments
    from src.store import candles as CS
    from src.store.db import kora_connection, kv_get
    metas = instruments()
    sw = AM.Sweep(metas)
    sw.src, sw.catalog_at = FakeDeriv(), time.monotonic()
    monkeypatch.setattr(AM, "PACE_S", 0)
    conn = kora_connection()
    assert asyncio.run(sw.step(conn)) == AM.PER_STEP                         # a few requests a step, never all at once
    while asyncio.run(sw.step(conn, n=60)):
        pass
    assert not sw.due()
    n = len([m for m in metas if m.get("deriv_symbol")])
    assert len(sw.src.calls) == n * len(AM.TFS)
    assert len(kv_get(conn, "market_board")) == n
    assert len(CS.load("deriv", "JUMP75", "H4", path=tmp_path / "c.db")) == 300
    assert asyncio.run(sw.step(conn)) == 0                                   # nothing due: no network
    later = time.monotonic() + 3601
    assert {tf for _, tf in sw.due(later)} == {"H1"}                         # an hour on, only H1 is due again
    conn.close()


def test_sweep_stops_at_the_first_miss_and_refreshes_the_market_list(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("KORA_CANDLES_DB", str(tmp_path / "c.db"))
    monkeypatch.setattr(AM, "PACE_S", 0)
    from src.analyst.config import instruments
    from src.store.db import kora_connection, kv_get

    class Failing(FakeDeriv):
        reader = None

        async def candles(self, sym, tf, n):
            self.calls.append(sym)
            raise RuntimeError("Deriv: rate limit")

        async def _call(self, payload):
            assert payload == {"active_symbols": "brief"}
            return {"active_symbols": [{"underlying_symbol": f"R_{i}", "underlying_symbol_name": f"Volatility {i} Index",
                                        "market": "synthetic_index", "submarket": "random_index", "pip_size": 0.01}
                                       for i in range(10, 40)]}
    sw = AM.Sweep(instruments())
    sw.src = Failing()
    conn = kora_connection()
    assert asyncio.run(sw.step(conn)) == 0
    assert len(sw.src.calls if sw.src else []) <= 1 and sw.stats["errors"] == 1   # never a run of failed requests
    assert len(kv_get(conn, "deriv_catalog")["markets"]) == 30                      # first step refreshed Deriv's list
    conn.close()
