"""Local candle store: Kora keeps every candle she downloads, so her history grows over time.

Feeds only return so much at once (Deriv ~70 days of M5, ~7 months of M15). Every candle fetched by
the live cycle, a chart, a backtest or research is saved here (data/candles.db, separate from your
trades database), and research reads from here first - so each month the samples get bigger and
the statistics more trustworthy, without re-downloading.

Kept per data source, because MT5 and Deriv quotes differ slightly.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

DB = Path(__file__).resolve().parents[2] / "data" / "candles.db"
_LOCK = threading.Lock()
_READY: set = set()


def _conn(path: Path | None = None) -> sqlite3.Connection:
    import os
    path = Path(path or os.environ.get("KORA_CANDLES_DB") or DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=20, check_same_thread=False)
    if str(path) not in _READY:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""CREATE TABLE IF NOT EXISTS candles (
                       src TEXT NOT NULL, code TEXT NOT NULL, tf TEXT NOT NULL, time TEXT NOT NULL,
                       open REAL, high REAL, low REAL, close REAL, volume REAL,
                       PRIMARY KEY (src, code, tf, time)) WITHOUT ROWID""")
        c.commit()
        _READY.add(str(path))
    return c


def save(src: str, code: str, tf: str, candles: list[dict], path: Path | None = None) -> int:
    if not candles or not src or src == "sim":
        return 0
    rows = [(src, code, tf, x["time"], x["open"], x["high"], x["low"], x["close"], x.get("volume")) for x in candles
            if x.get("time") and x.get("close") is not None]
    with _LOCK:
        c = _conn(path)
        c.executemany("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
        c.close()
    return len(rows)


def load(src: str, code: str, tf: str, bars: int | None = None, path: Path | None = None) -> list[dict]:
    c = _conn(path)
    q = "SELECT time, open, high, low, close, volume FROM candles WHERE src=? AND code=? AND tf=? ORDER BY time DESC"
    rows = c.execute(q + (" LIMIT ?" if bars else ""), (src, code, tf, bars) if bars else (src, code, tf)).fetchall()
    c.close()
    return [{"time": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]} for r in reversed(rows)]


def stats(path: Path | None = None) -> list[dict]:
    c = _conn(path)
    rows = c.execute("SELECT src, code, tf, COUNT(*), MIN(time), MAX(time) FROM candles GROUP BY src, code, tf ORDER BY code, tf").fetchall()
    c.close()
    return [{"src": r[0], "code": r[1], "tf": r[2], "bars": r[3], "from": r[4], "to": r[5]} for r in rows]


def merge(old: list[dict], new: list[dict]) -> list[dict]:
    by = {x["time"]: x for x in old}
    by.update({x["time"]: x for x in new})
    return [by[k] for k in sorted(by)]
