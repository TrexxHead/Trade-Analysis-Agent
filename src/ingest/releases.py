"""Actual US release figures from the Bureau of Labor Statistics (X1): free, official, no account needed.

ForexFactory's calendar gives forecast and previous but no actual, so Kora couldn't see the number itself. This polls
the BLS public API only in the hours after a scheduled release of a mapped event, and stores each figure with the
moment Kora first saw it (`first_seen_at`): the honest "first available" time for anything built on it.

Budget: one request fetches every series. The unregistered v1 API allows 25 requests a day per IP. Kora caps itself
at `MAX_DAILY` and stops for the day when BLS says the limit is reached. `BLS_API_KEY` (free registration) moves to
v2, with 500 a day. Nothing here can trade, and a figure never changes a decision by itself: it is shown next to the
calendar event.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

V1 = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
V2 = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
MAX_DAILY = 12
WINDOW = timedelta(hours=3)            # poll only in the 3 hours after a scheduled release
MIN_GAP = timedelta(minutes=2)          # and not more often than every 2 minutes

# series -> how Kora turns the level into the figure the calendar quotes
SERIES = {
    "CUSR0000SA0": {"label": "CPI", "derive": "pct_mom", "unit": "%"},
    "CUSR0000SA0L1E": {"label": "Core CPI", "derive": "pct_mom", "unit": "%"},
    "CES0000000001": {"label": "Non-farm payrolls", "derive": "diff_k", "unit": "K"},
    "LNS14000000": {"label": "Unemployment rate", "derive": "level", "unit": "%"},
    "CES0500000003": {"label": "Average hourly earnings", "derive": "pct_mom", "unit": "%"},
    "WPSFD4": {"label": "PPI", "derive": "pct_mom", "unit": "%"},
}
# ForexFactory titles (USD) -> series
EVENTS = {
    "CPI m/m": "CUSR0000SA0", "Core CPI m/m": "CUSR0000SA0L1E", "Non-Farm Employment Change": "CES0000000001",
    "Unemployment Rate": "LNS14000000", "Average Hourly Earnings m/m": "CES0500000003", "PPI m/m": "WPSFD4",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS release_actuals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, series_id TEXT NOT NULL, period TEXT NOT NULL, value REAL NOT NULL,
    figure REAL, unit TEXT, first_seen_at TEXT NOT NULL, source TEXT NOT NULL, raw_hash TEXT NOT NULL,
    UNIQUE (series_id, period, value)
);
CREATE TRIGGER IF NOT EXISTS release_actuals_ro BEFORE UPDATE ON release_actuals BEGIN SELECT RAISE(ABORT, 'release_actuals is append-only'); END;
CREATE TRIGGER IF NOT EXISTS release_actuals_nd BEFORE DELETE ON release_actuals BEGIN SELECT RAISE(ABORT, 'release_actuals is append-only'); END;
"""
STATE = "release_poll"


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def http_post(url: str, body: dict, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "kora-releases"})
    with urllib.request.urlopen(req, timeout=timeout) as r:       # noqa: S310 - fixed https host
        return json.loads(r.read().decode())


def due_events(calendar: list[dict], now: datetime) -> list[dict]:
    """Mapped USD events released within the last WINDOW."""
    out = []
    for e in calendar or []:
        if e.get("currency") != "USD" or e.get("title") not in EVENTS:
            continue
        try:
            t = datetime.fromisoformat(e["time"])
        except (KeyError, ValueError):
            continue
        if t <= now <= t + WINDOW:
            out.append(e)
    return out


def expected_period(event: dict) -> str:
    """Every mapped release reports the previous calendar month (CPI, PPI, jobs report)."""
    t = datetime.fromisoformat(event["time"])
    y, m = (t.year, t.month - 1) if t.month > 1 else (t.year - 1, 12)
    return f"{y}-{m:02d}"


def _period(d: dict) -> str | None:
    p = d.get("period") or ""
    if not p.startswith("M") or p == "M13":
        return None
    return f"{d['year']}-{p[1:]}"


def derive(kind: str, cur: float, prev: float | None) -> float | None:
    if kind == "level":
        return round(cur, 1)
    if prev is None:
        return None
    if kind == "pct_mom":
        return round((cur / prev - 1) * 100, 1)
    if kind == "diff_k":
        return round(cur - prev, 0)
    return None


def parse(js: dict) -> list[dict]:
    """BLS response -> [{series_id, period, value, figure, unit}] for the newest month of each series."""
    if js.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError("; ".join(js.get("message") or ["BLS request failed"]))
    out = []
    for s in (js.get("Results") or {}).get("series") or []:
        sid = s.get("seriesID")
        spec = SERIES.get(sid)
        rows = sorted(((p, float(d["value"])) for d in s.get("data") or [] if (p := _period(d)) and d.get("value") not in (None, "-")),
                      reverse=True)
        if not spec or not rows:
            continue
        cur_p, cur_v = rows[0]
        prev_v = rows[1][1] if len(rows) > 1 else None
        out.append({"series_id": sid, "period": cur_p, "value": cur_v, "figure": derive(spec["derive"], cur_v, prev_v),
                    "unit": spec["unit"]})
    return out


def record(conn, rows: list[dict], source: str, raw: dict, now=None) -> int:
    ensure(conn)
    h = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16]
    n = 0
    for r in rows:
        cur = conn.execute("INSERT OR IGNORE INTO release_actuals (series_id, period, value, figure, unit, first_seen_at, source, raw_hash) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (r["series_id"], r["period"], r["value"], r["figure"], r["unit"],
                                                               _now(now).isoformat(timespec="seconds"), source, h))
        n += cur.rowcount
    conn.commit()
    return n


def poll(conn, calendar: list[dict], now=None, http=http_post) -> dict:
    """Fetch only when a mapped release happened in the last 3 hours, within the daily cap. Returns what happened."""
    from src.store.db import kv_get, kv_set
    t = _now(now)
    ev = due_events(calendar, t)
    if not ev:
        return {"polled": False, "why": "no mapped release in the last 3 hours"}
    st = kv_get(conn, STATE, {}) or {}
    day = t.date().isoformat()
    if st.get("day") != day:
        st = {"day": day, "calls": 0}
    if st.get("stopped"):
        return {"polled": False, "why": f"stopped for today: {st['stopped']}"}
    if st["calls"] >= MAX_DAILY:
        return {"polled": False, "why": f"daily cap of {MAX_DAILY} requests reached"}
    if st.get("last") and t - datetime.fromisoformat(st["last"]) < MIN_GAP:
        return {"polled": False, "why": "polled under 2 minutes ago"}
    have = {(r[0], r[1]) for r in conn.execute("SELECT series_id, period FROM release_actuals")} if _table(conn) else set()
    if all((EVENTS[e["title"]], expected_period(e)) in have for e in ev):
        return {"polled": False, "why": "already have the figures for these releases"}
    key = os.environ.get("BLS_API_KEY")
    body = {"seriesid": list(SERIES), "startyear": str(t.year - 1), "endyear": str(t.year)}
    if key:
        body["registrationkey"] = key
    st["calls"] += 1
    st["last"] = t.isoformat()
    try:
        js = http(V2 if key else V1, body)
        rows = parse(js)
        n = record(conn, rows, "BLS v2" if key else "BLS v1", js, now=t)
        res = {"polled": True, "new": n, "series": len(rows)}
    except Exception as e:
        msg = str(e)
        if "threshold" in msg or "daily" in msg.lower():
            st["stopped"] = "BLS daily limit reached"
        res = {"polled": True, "error": msg[:200]}
    kv_set(conn, STATE, st)
    return res


def _table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_actuals'").fetchone() is not None


def actual_for(conn, event: dict) -> dict | None:
    """The figure Kora first saw after this calendar event's scheduled time (None if not seen yet)."""
    sid = EVENTS.get(event.get("title")) if event.get("currency") == "USD" else None
    if not sid or not _table(conn):
        return None
    # the month this release reports, first seen at or after the scheduled time (a figure seen before it is a
    # leftover from the previous release and never counts)
    r = conn.execute("SELECT * FROM release_actuals WHERE series_id = ? AND period = ? AND first_seen_at >= ? "
                     "ORDER BY first_seen_at LIMIT 1", (sid, expected_period(event), event["time"])).fetchone()
    if not r:
        return None
    d = dict(r)
    fig = d["figure"]
    d["text"] = None if fig is None else (f"{fig:+.0f}K" if d["unit"] == "K" else f"{fig:.1f}%")
    d["lag_s"] = int((datetime.fromisoformat(d["first_seen_at"]) - datetime.fromisoformat(event["time"])).total_seconds())
    return d
