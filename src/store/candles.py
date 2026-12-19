"""Local candle store: Kora keeps every candle she downloads, so her history grows over time.

Feeds only return so much at once (Deriv ~70 days of M5, ~7 months of M15). Every candle fetched by
the live cycle, a chart, a backtest or research is saved here (data/candles.db, separate from your
trades database), and research reads from here first - so each month the samples get bigger and
the statistics more trustworthy, without re-downloading.

Kept per data source, because MT5 and Deriv quotes differ slightly.

Provenance (brief S2, Dec 2026, additive columns):
* ingested_at   when Kora first stored the bar (any state)
* available_at  the first time Kora stored it already FINISHED (open time + timeframe <= ingestion time). A decision
                at time t may only use bars whose available_at <= t. NULL means stored before provenance existed:
                its arrival time is unknown and any replay labels it a reconstruction.
* revision      how many times a finished bar's values changed after it became available; each change keeps the old
                values in candle_revisions (append-only), so a replay at time t sees exactly what was known at t.
A forming bar changing from scan to scan is not a revision.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB = Path(__file__).resolve().parents[2] / "data" / "candles.db"
TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
PROV_COLUMNS = {"ingested_at": "TEXT", "available_at": "TEXT", "revision": "INTEGER DEFAULT 0", "revised_at": "TEXT"}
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
        have = {r[1] for r in c.execute("PRAGMA table_info(candles)")}
        for col, typ in PROV_COLUMNS.items():
            if col not in have:
                c.execute(f"ALTER TABLE candles ADD COLUMN {col} {typ}")
        c.executescript("""CREATE TABLE IF NOT EXISTS candle_revisions (
                       src TEXT NOT NULL, code TEXT NOT NULL, tf TEXT NOT NULL, time TEXT NOT NULL, revised_at TEXT NOT NULL,
                       open REAL, high REAL, low REAL, close REAL, volume REAL,
                       new_open REAL, new_high REAL, new_low REAL, new_close REAL, new_volume REAL);
                     CREATE INDEX IF NOT EXISTS idx_crev ON candle_revisions(src, code, tf, time, revised_at);
                     CREATE TRIGGER IF NOT EXISTS crev_ro BEFORE UPDATE ON candle_revisions
                     BEGIN SELECT RAISE(ABORT, 'candle_revisions is append-only'); END;
                     CREATE TRIGGER IF NOT EXISTS crev_nd BEFORE DELETE ON candle_revisions
                     BEGIN SELECT RAISE(ABORT, 'candle_revisions is append-only'); END;""")
        c.commit()
        _READY.add(str(path))
    return c


def _finished(t: str, tf: str, at: datetime) -> bool:
    try:
        return datetime.fromisoformat(t) + timedelta(minutes=TF_MIN.get(tf, 60)) <= at
    except ValueError:
        return False


_VALS = ("open", "high", "low", "close", "volume")


def _same(a, b) -> bool:
    for x, y in zip(a, b):
        if x is None or y is None:
            if x is not y:
                return False
        elif abs(float(x) - float(y)) > 1e-9 * max(1.0, abs(float(x))):
            return False
    return True


def save(src: str, code: str, tf: str, candles: list[dict], path: Path | None = None, now: datetime | None = None) -> int:
    """Store bars with provenance. New bar: ingested now (available now if already finished). Known bar still
    forming: overwritten (not a revision). Known finished bar with new values: the old values go to
    candle_revisions and the revision count goes up. Identical bars change nothing (their first-seen times stay)."""
    if not candles or not src or src == "sim":
        return 0
    at = now or datetime.now(timezone.utc)
    ts = at.isoformat()
    rows = [x for x in candles if x.get("time") and x.get("close") is not None]
    if not rows:
        return 0
    with _LOCK:
        c = _conn(path)
        lo, hi = min(r["time"] for r in rows), max(r["time"] for r in rows)
        have = {r[0]: r for r in c.execute(
            "SELECT time, open, high, low, close, volume, available_at, ingested_at, revision FROM candles "
            "WHERE src=? AND code=? AND tf=? AND time BETWEEN ? AND ?", (src, code, tf, lo, hi))}
        for x in rows:
            new = tuple(x.get(k) for k in _VALS)
            fin = _finished(x["time"], tf, at)
            old = have.get(x["time"])
            if old is None:
                c.execute("INSERT OR REPLACE INTO candles (src, code, tf, time, open, high, low, close, volume, ingested_at, "
                          "available_at, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                          (src, code, tf, x["time"], *new, ts, ts if fin else None))
                continue
            if _same(old[1:6], new):
                if fin and old[6] is None and old[7] is not None:      # first time we see it finished
                    c.execute("UPDATE candles SET available_at=? WHERE src=? AND code=? AND tf=? AND time=?",
                              (ts, src, code, tf, x["time"]))
                continue
            if old[6] is not None:                                    # a finished, available bar changed: a revision
                c.execute("INSERT INTO candle_revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (src, code, tf, x["time"], ts, *old[1:6], *new))
                c.execute("UPDATE candles SET open=?, high=?, low=?, close=?, volume=?, revision=COALESCE(revision,0)+1, "
                          "revised_at=? WHERE src=? AND code=? AND tf=? AND time=?", (*new, ts, src, code, tf, x["time"]))
            else:                                                     # forming bar update, or a legacy row
                c.execute("UPDATE candles SET open=?, high=?, low=?, close=?, volume=?, available_at=? "
                          "WHERE src=? AND code=? AND tf=? AND time=?",
                          (*new, ts if (fin and old[7] is not None) else None, src, code, tf, x["time"]))
        c.commit()
        c.close()
    return len(rows)


def load(src: str, code: str, tf: str, bars: int | None = None, path: Path | None = None) -> list[dict]:
    c = _conn(path)
    q = "SELECT time, open, high, low, close, volume FROM candles WHERE src=? AND code=? AND tf=? ORDER BY time DESC"
    rows = c.execute(q + (" LIMIT ?" if bars else ""), (src, code, tf, bars) if bars else (src, code, tf)).fetchall()
    c.close()
    return [{"time": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]} for r in reversed(rows)]


def load_as_of(src: str, code: str, tf: str, t: datetime, bars: int | None = None, path: Path | None = None,
               assume_delay_s: float | None = 0.0) -> tuple[list[dict], dict]:
    """Bars exactly as Kora could have known them at time t: finished by t, available by t, and with the values they
    had at t (revisions made later are undone). Bars stored before provenance existed have no arrival time: they are
    included only as a labelled reconstruction (close + assume_delay_s <= t), or left out entirely when
    assume_delay_s is None (strict mode). Returns (bars, provenance summary)."""
    c = _conn(path)
    ts = t.isoformat()
    q = ("SELECT time, open, high, low, close, volume, available_at, ingested_at, revision FROM candles "
         "WHERE src=? AND code=? AND tf=? AND time <= ? ORDER BY time DESC")
    rows = c.execute(q + (" LIMIT ?" if bars else ""), (src, code, tf, ts, bars * 3) if bars else (src, code, tf, ts)).fetchall()
    revs: dict = {}
    if any(r[8] for r in rows):
        for r in c.execute("SELECT time, revised_at, open, high, low, close, volume FROM candle_revisions "
                           "WHERE src=? AND code=? AND tf=? AND revised_at > ? ORDER BY revised_at ASC", (src, code, tf, ts)):
            revs.setdefault(r[0], r)              # the earliest later revision holds the values known at t
    out, recon, late, unknown = [], 0, 0, 0
    for r in reversed(rows):
        if not _finished(r[0], tf, t):
            continue
        avail = r[6]
        if avail:
            if avail > ts:
                late += 1
                continue
        elif assume_delay_s is None:
            unknown += 1
            continue
        else:
            close_t = datetime.fromisoformat(r[0]) + timedelta(minutes=TF_MIN.get(tf, 60), seconds=assume_delay_s)
            if close_t > t:
                continue
            recon += 1
        vals = revs[r[0]][2:7] if r[0] in revs else r[1:6]
        out.append({"time": r[0], **dict(zip(_VALS, vals))})
    c.close()
    if bars:
        out = out[-bars:]
    return out, {"reconstructed": recon, "excluded_late": late, "excluded_unknown_arrival": unknown,
                 "revisions_undone": len(revs),
                 "assumption": f"arrival = close + {assume_delay_s:.0f}s for bars stored before provenance" if recon else None}


def revisions(src: str, code: str, tf: str, path: Path | None = None) -> list[dict]:
    c = _conn(path)
    rows = c.execute("SELECT * FROM candle_revisions WHERE src=? AND code=? AND tf=? ORDER BY revised_at", (src, code, tf))
    cols = [d[0] for d in rows.description]
    out = [dict(zip(cols, r)) for r in rows.fetchall()]
    c.close()
    return out


def stats(path: Path | None = None) -> list[dict]:
    c = _conn(path)
    rows = c.execute("SELECT src, code, tf, COUNT(*), MIN(time), MAX(time) FROM candles GROUP BY src, code, tf ORDER BY code, tf").fetchall()
    c.close()
    return [{"src": r[0], "code": r[1], "tf": r[2], "bars": r[3], "from": r[4], "to": r[5]} for r in rows]


def merge(old: list[dict], new: list[dict]) -> list[dict]:
    by = {x["time"]: x for x in old}
    by.update({x["time"]: x for x in new})
    return [by[k] for k in sorted(by)]
