"""X3: deeper history. The backfill pages backwards politely, keeps every page, survives a rate limit and resumes."""
import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.store import candles as CS

_spec = importlib.util.spec_from_file_location("backfill_history", Path("scripts/backfill_history.py"))
BF = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(BF)

END = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _feed(n_total):
    """All the M5 bars the fake feed has, oldest first."""
    t0 = END - timedelta(minutes=5 * n_total)
    return [{"time": (t0 + timedelta(minutes=5 * i)).isoformat(), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0,
             "volume": 0} for i in range(n_total)]


class FakeDeriv:
    calls = []
    rate_limit_once = True
    bars = []

    def __init__(self, metas):
        self.instruments = metas

    async def _connect(self):
        pass

    async def close(self):
        pass

    async def candles(self, symbol, tf, count, end):
        FakeDeriv.calls.append(end)
        if FakeDeriv.rate_limit_once and len(FakeDeriv.calls) == 2:
            FakeDeriv.rate_limit_once = False
            raise RuntimeError("Rate limit reached")
        older = [c for c in FakeDeriv.bars if end is None or datetime.fromisoformat(c["time"]) <= end]
        return older[-min(count, 2000):]


def test_backfill_pages_back_survives_rate_limit_and_resumes(tmp_path, monkeypatch):
    db = tmp_path / "candles.db"
    monkeypatch.setenv("KORA_CANDLES_DB", str(db))
    import src.live.sources as S
    monkeypatch.setattr(S, "DerivSource", FakeDeriv)
    slept = []

    async def nosleep(s):
        slept.append(s)
    monkeypatch.setattr(BF.asyncio, "sleep", nosleep)
    FakeDeriv.bars, FakeDeriv.calls, FakeDeriv.rate_limit_once = _feed(5000), [], True
    meta = {"code": "XAUUSD", "symbol": "frxXAUUSD"}
    added = asyncio.run(BF.backfill(meta, "M5", pages=2, pause=0, log=lambda *_: None))
    assert added == 4000                                   # two pages; the rate limit cost a wait, not a page of data
    assert 65 in slept
    rows = CS.load("deriv", "XAUUSD", "M5")
    assert len(rows) == 4000 and rows[-1]["time"] == FakeDeriv.bars[-1]["time"]
    # run again later: it carries on from the oldest stored candle and stops when the feed has nothing older
    added2 = asyncio.run(BF.backfill(meta, "M5", pages=5, pause=0, log=lambda *_: None))
    rows = CS.load("deriv", "XAUUSD", "M5")
    assert added2 == 1000 and len(rows) == 5000 and rows[0]["time"] == FakeDeriv.bars[0]["time"]
    assert FakeDeriv.calls[-1] < datetime.fromisoformat(FakeDeriv.bars[0]["time"])   # asked for older, got none


def test_depth_report_says_how_far_back_each_series_goes(tmp_path):
    from src.ingest import quality as Q
    db = tmp_path / "c.db"
    CS.save("deriv", "XAUUSD", "M5", _feed(288 * 3), path=db)
    rep = Q.coverage(path=db, max_age_s=0)
    row = next(r for r in rep if r["code"] == "XAUUSD" and r["tf"] == "M5")
    assert row["days"] == 3.0 and row["src"] == "deriv"
