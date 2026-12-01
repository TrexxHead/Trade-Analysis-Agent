"""Cloud mode: the PC sync agent pushes the MT5 account to /api/sync."""
import os

os.environ.setdefault("KORA_SYNC_TOKEN", "test-token-123")

from src.dashboard import app as A  # noqa: E402
from src.store.db import get_connection, get_trades, kv_get  # noqa: E402


def _client(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "SYNC_TOKEN", "test-token-123")
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", "a-long-password")
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    return A.app.test_client(), db


TRADE = {"id": "mt5:1", "source": "mt5", "account_id": "62168356", "symbol": "XAUUSD", "direction": "buy", "volume": 0.01,
         "open_time": "2026-11-30T10:00:00+00:00", "close_time": "2026-11-30T11:00:00+00:00",
         "open_price": 2650.0, "close_price": 2655.0, "pnl": 5.0, "balance_after": 101.5}


def test_sync_rejects_bad_or_missing_token(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    assert c.post("/api/sync", json={"account": {}}).status_code == 403
    assert c.post("/api/sync", json={"account": {}}, headers={"X-Kora-Sync-Token": "nope"}).status_code == 403


def test_sync_disabled_without_server_token(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(A, "SYNC_TOKEN", None)
    assert c.post("/api/sync", json={}, headers={"X-Kora-Sync-Token": ""}).status_code == 403


def test_sync_writes_account_positions_and_trades(tmp_path, monkeypatch):
    c, db = _client(tmp_path, monkeypatch)
    body = {"account": {"login": 62168356, "equity": 101.5, "balance": 101.5, "type": "REAL"},
            "positions": [{"code": "XAUUSD", "symbol": "XAUUSD", "direction": "buy", "profit": 1.2}],
            "orders": [], "symbol_specs": {"XAUUSD": {"point": 0.01}}, "trades": [TRADE, {"id": "bad"}], "host": "PC"}
    r = c.post("/api/sync", json=body, headers={"X-Kora-Sync-Token": "test-token-123"})
    assert r.status_code == 200 and r.get_json()["trades"] == 1
    conn = get_connection(db)
    assert kv_get(conn, "account")["login"] == 62168356
    assert kv_get(conn, "positions")[0]["profit"] == 1.2
    assert kv_get(conn, "account_sync")["host"] == "PC"
    assert [t["id"] for t in get_trades(conn)] == ["mt5:1"]
    # the rest of the hub still needs the password
    assert c.get("/api/live").status_code == 401


def test_service_keeps_synced_account_on_deriv_feed(tmp_path, monkeypatch):
    from src.analyst import service as S
    from src.store.db import kv_set

    class FakeSource:
        name, latency_ms, errors = "deriv", 5, {}

        def snapshot(self):
            return {"quotes": {}, "account": {}, "positions": []}

    svc = S.KoraService.__new__(S.KoraService)
    svc.conn, svc.source, svc.day_open = get_connection(tmp_path / "s.db"), FakeSource(), {}
    svc.started_at, svc.last_cycle = S.now(), None
    kv_set(svc.conn, "account", {"login": 1, "equity": 50.0})
    kv_set(svc.conn, "positions", [{"code": "XAUUSD"}])
    kv_set(svc.conn, "account_sync", {"at": S.now().isoformat()})
    monkeypatch.setattr(svc, "paper_tick", lambda q: None, raising=False)
    monkeypatch.setattr(svc, "control", lambda: {"state": "RUNNING"}, raising=False)
    monkeypatch.setattr(svc, "next_cycle_at", lambda: S.now(), raising=False)
    svc.write_feed()
    assert kv_get(svc.conn, "account")["login"] == 1
    assert kv_get(svc.conn, "positions") == [{"code": "XAUUSD"}]
