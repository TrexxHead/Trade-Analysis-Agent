"""K13-b line alerts: touch / close beyond, once only, expiry, finished bars only, informational wording."""
from datetime import datetime, timedelta, timezone

import pytest

from src.analyst import line_alerts as LA
from src.store.db import get_connection

T0 = datetime(2026, 12, 18, 10, tzinfo=timezone.utc)


def _bar(t, c):
    return {"time": t.isoformat(), "open": c, "high": c + 0.5, "low": c - 0.5, "close": c}


def test_touch_fires_once_and_is_informational(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    a = LA.add(conn, "XAUUSD", 2650, "touch", current=2645, now=T0)
    assert LA.check(conn, {"XAUUSD": {"price": 2648}}, now=T0 + timedelta(minutes=1)) == []
    fired = LA.check(conn, {"XAUUSD": {"price": 2651}}, now=T0 + timedelta(minutes=2))
    assert len(fired) == 1 and fired[0]["id"] == a["id"] and "not a setup" in fired[0]["message"]
    assert LA.check(conn, {"XAUUSD": {"price": 2649}}, now=T0 + timedelta(minutes=3)) == []     # never twice
    assert LA.listing(conn)[0]["status"] == "fired"


def test_close_beyond_uses_finished_bars_only_and_expires(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    LA.add(conn, "XAUUSD", 2650, "close_above", tf="M15", hours=1, now=T0)
    forming = [_bar(T0 - timedelta(minutes=15), 2645), _bar(T0, 2655)]          # the bar above is still forming at T0+5m
    assert LA.check(conn, {}, lambda c, tf: forming, now=T0 + timedelta(minutes=5)) == []
    done = LA.check(conn, {}, lambda c, tf: forming, now=T0 + timedelta(minutes=16))
    assert len(done) == 1 and done[0]["fired_price"] == 2655
    b = LA.add(conn, "XAGUSD", 31, "close_below", hours=1, now=T0)
    LA.check(conn, {}, lambda c, tf: [], now=T0 + timedelta(hours=2))
    assert next(x for x in LA.listing(conn) if x["id"] == b["id"])["status"] == "expired"


def test_validation_and_remove(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    with pytest.raises(ValueError):
        LA.add(conn, "XAUUSD", 2650, "buy_now")
    with pytest.raises(ValueError):
        LA.add(conn, "XAUUSD", -1)
    a = LA.add(conn, "XAUUSD", 2650, hours=10 ** 6, now=T0)
    assert a["expires_at"] == (T0 + timedelta(hours=LA.MAX_HOURS)).isoformat()
    assert LA.remove(conn, a["id"]) and not LA.remove(conn, a["id"])


def test_replay_practice_is_stored_apart_and_labelled(tmp_path, monkeypatch):
    """K13-a: practice trades from replay go to their own kv, labelled practice, capped, never into trades/journal."""
    from src.dashboard import app as A
    from src.store.db import kv_get
    monkeypatch.setattr(A, "_conn", lambda: get_connection(tmp_path / "t.db"))
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["auth"] = True
    assert c.post("/api/replay-practice", data="x").status_code == 415
    assert c.post("/api/replay-practice", json={"code": "XAUUSD"}).status_code == 400
    r = c.post("/api/replay-practice", json={"code": "xauusd", "tf": "H1", "direction": "buy", "entry": 2600, "stop": 2590,
                                             "tp": 2620, "r": 2.0}).get_json()
    assert r["ok"] and r["summary"] == {"n": 1, "avg_r": 2.0, "wins": 1, "label": "practice"}
    conn = get_connection(tmp_path / "t.db")
    rows = kv_get(conn, "replay_practice", [])
    assert rows[0]["label"] == "practice" and rows[0]["code"] == "XAUUSD"
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
