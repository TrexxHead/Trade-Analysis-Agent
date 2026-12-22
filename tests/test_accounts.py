"""Live + demo accounts side by side."""
import os

os.environ.setdefault("KORA_SYNC_TOKEN", "test-token-123")

from src.store import accounts as AC  # noqa: E402
from src.store.db import get_connection, kv_get  # noqa: E402

LIVE = {"login": 62168356, "type": "REAL", "equity": 1.51, "balance": 1.51, "server": "Deriv-Server"}
DEMO = {"login": 40123456, "type": "DEMO", "equity": 10000.0, "balance": 10000.0, "server": "Deriv-Demo"}
POS = [{"id": "9", "code": "XAUUSD", "symbol": "XAUUSD", "direction": "buy", "volume": 0.1, "open_price": 2650.0,
        "current_price": 2655.0, "stop_loss": 2640.0, "take_profit": None, "profit": 50.0, "swap": 0.0, "digits": 2,
        "open_time": "2026-12-02T08:00:00+00:00"}]


def test_live_is_primary_demo_goes_alongside(tmp_path):
    conn = get_connection(tmp_path / "a.db")
    assert AC.apply_snapshot(conn, LIVE, [], []) == "primary"
    assert AC.apply_snapshot(conn, DEMO, POS, []) == "extra"
    assert kv_get(conn, "account")["login"] == LIVE["login"]          # live untouched by the demo
    ex = AC.extras(conn)
    assert ex[0]["login"] == str(DEMO["login"]) and ex[0]["positions"][0]["acct_kind"] == "demo"
    allp = AC.all_positions(conn)
    assert [p["acct_kind"] for p in allp] == ["demo"]
    assert AC.kind(conn, DEMO["login"]) == "demo" and AC.kind(conn, str(LIVE["login"])) == "live" and AC.kind(conn, "x") == ""


def test_demo_only_user_still_works(tmp_path):
    conn = get_connection(tmp_path / "a.db")
    assert AC.apply_snapshot(conn, DEMO, POS, []) == "primary"
    assert kv_get(conn, "positions")[0]["acct_kind"] == "demo"
    assert AC.apply_snapshot(conn, LIVE, [], []) == "primary"         # live appears later -> takes over
    assert AC.apply_snapshot(conn, DEMO, POS, []) == "extra"


def test_sync_endpoint_routes_demo(tmp_path, monkeypatch):
    from src.dashboard import app as A
    db = tmp_path / "s.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "SYNC_TOKEN", "test-token-123")
    c = A.app.test_client()
    h = {"X-Kora-Sync-Token": "test-token-123"}
    c.post("/api/sync", json={"account": LIVE, "positions": [], "orders": []}, headers=h)
    trade = {"id": "mt5:d1", "source": "mt5", "account_id": str(DEMO["login"]), "symbol": "XAUUSD", "direction": "buy",
             "open_time": "2026-12-01T10:00:00+00:00", "close_time": "2026-12-01T11:00:00+00:00", "pnl": 25.0}
    r = c.post("/api/sync", json={"account": DEMO, "positions": POS, "orders": [], "trades": [trade]}, headers=h).get_json()
    assert r["stored_as"] == "demo" and r["trades"] == 1
    conn = get_connection(db)
    assert kv_get(conn, "account")["login"] == LIVE["login"]


def test_pages_show_badges(tmp_path, monkeypatch):
    from src.dashboard import app as A
    from src.store.db import upsert_trades
    db = tmp_path / "p.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    conn = get_connection(db)
    AC.apply_snapshot(conn, LIVE, [], [])
    AC.apply_snapshot(conn, DEMO, POS, [])
    upsert_trades(conn, [{"id": "mt5:d1", "source": "mt5", "account_id": str(DEMO["login"]), "symbol": "XAUUSD", "direction": "buy",
                          "open_time": "2026-12-01T10:00:00+00:00", "close_time": "2026-12-01T11:00:00+00:00", "pnl": 25.0},
                         {"id": "mt5:l1", "source": "mt5", "account_id": str(LIVE["login"]), "symbol": "XAUUSD", "direction": "sell",
                          "open_time": "2026-12-01T12:00:00+00:00", "close_time": "2026-12-01T13:00:00+00:00", "pnl": -0.2}])
    c = A.app.test_client()
    j = c.get("/journal").get_data(as_text=True)
    assert 'class="akind demo"' in j and 'class="akind live"' in j
    only = c.get("/journal?acct=demo").get_data(as_text=True)
    assert "mt5:d1" in only and "mt5:l1" not in only
    p = c.get("/positions").get_data(as_text=True)
    assert "DEMO" in p and "40123456" in p          # demo position + sidebar demo line


def test_warns_when_terminal_is_the_demo(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from src.dashboard import app as A
    from src.store.db import kv_set
    db = tmp_path / "f.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    conn = get_connection(db)
    AC.apply_snapshot(conn, LIVE, [], [])
    kv_set(conn, "account_seen", {"at": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()})
    kv_set(conn, "terminal_account", {"login": DEMO["login"], "type": "DEMO", "at": datetime.now(timezone.utc).isoformat()})
    AC.apply_snapshot(conn, DEMO, POS, [])
    kv_set(conn, "heartbeat", {"ts": datetime.now(timezone.utc).isoformat(), "source": "mt5", "feed_ok": True})
    f = AC.freshness(conn)
    assert f["reading_demo_only"] and f["age_s"] > 1000
    page = A.app.test_client().get("/").get_data(as_text=True)
    assert "Kora is reading your DEMO terminal" in page and "updated" in page
