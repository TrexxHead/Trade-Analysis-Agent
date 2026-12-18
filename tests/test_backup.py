"""Consistent snapshot while writing, verify (hash, integrity, counts, chain), isolated restore, retention, crypto."""
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.governance import gate as G
from src.governance import ledger as L
from src.ops import backup as BK
from src.ops import health as HL
from src.store.db import get_connection, kv_set


def _db(tmp_path):
    p = tmp_path / "data" / "trades.db"
    conn = get_connection(p)
    L.ensure(conn)
    sig = L.upsert_signal(conn, "k", {"scope": "x|XAUUSD", "code": "XAUUSD", "direction": "long", "entry": 1, "stop": 0.9, "tp1": 1.2}, 3600)
    L.record_decision(conn, {"code": "XAUUSD", "signal_id": sig["signal_id"], "status": "WATCH", "reasons": [],
                             "evaluated_at": datetime.now(timezone.utc).isoformat(), "policy_version": "P", "engine_version": "E"})
    kv_set(conn, "hello", {"a": 1})
    return p, conn


def test_snapshot_verify_restore_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, conn = _db(tmp_path)
    snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    man = json.loads((snap / BK.MANIFEST).read_text())
    assert man["files"]["trades"]["integrity"] == "ok" and man["policy_version"] and man["encrypted"] is False
    assert "NOT encrypted" in man["note"]
    res = BK.verify(snap)
    assert res["ok"] and res["files"]["trades"]["chain"] is True
    out = BK.restore(snap, tmp_path / "restored")
    assert out["trades"]["ok"]
    r = sqlite3.connect(out["trades"]["path"])
    assert r.execute("SELECT COUNT(*) FROM gov_decisions").fetchone()[0] == 1


def test_restore_refuses_non_empty_or_live_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, _ = _db(tmp_path)
    snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("x")
    with pytest.raises(FileExistsError):
        BK.restore(snap, tmp_path / "busy")
    monkeypatch.setattr(BK, "DATA", tmp_path / "live")
    with pytest.raises(PermissionError):
        BK.restore(snap, tmp_path / "live")


def test_tampering_is_detected(tmp_path, monkeypatch):
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, _ = _db(tmp_path)
    snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    f = snap / "trades.db"
    data = bytearray(f.read_bytes())
    data[-100] ^= 0xFF
    f.write_bytes(bytes(data))
    assert not BK.verify(snap)["ok"]


def test_snapshot_is_consistent_while_kora_writes(tmp_path, monkeypatch):
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, conn = _db(tmp_path)
    stop = threading.Event()

    def writer():
        c = get_connection(p)
        i = 0
        while not stop.is_set():
            c.execute("INSERT INTO kv (key, value, updated_at) VALUES (?, '1', 'x')", (f"w{i}",))
            c.commit()
            i += 1
        c.close()

    th = threading.Thread(target=writer)
    th.start()
    time.sleep(0.1)
    try:
        snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    finally:
        stop.set()
        th.join()
    assert BK.verify(snap)["ok"]


def test_encrypted_backups_and_offsite_only_when_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    p, _ = _db(tmp_path)
    off = tmp_path / "cloud"
    off.mkdir()
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    plain = BK.snapshot({"trades": p}, out_root=tmp_path / "bk", offsite=str(off))
    assert "refusing" in json.loads((plain / BK.MANIFEST).read_text())["offsite"] and not list(off.iterdir())
    monkeypatch.setenv("KORA_BACKUP_KEY", BK.new_key())
    time.sleep(1.1)
    enc = BK.snapshot({"trades": p}, out_root=tmp_path / "bk", offsite=str(off))
    assert (enc / "trades.db.enc").exists() and not (enc / "trades.db").exists()
    assert b"SQLite format" not in (enc / "trades.db.enc").read_bytes()[:64]
    assert BK.verify(enc)["ok"] and list(off.iterdir())
    monkeypatch.delenv("KORA_BACKUP_KEY")
    assert not BK.verify(enc)["ok"]


def test_retention_keeps_buckets(tmp_path):
    root = tmp_path / "bk"
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for h in range(0, 24 * 40, 6):                      # 40 days of 6-hourly snapshots
        d = root / f"{(t0 + timedelta(hours=h)).strftime('%Y%m%dT%H%M%SZ')}_hourly"
        d.mkdir(parents=True)
        (d / BK.MANIFEST).write_text("{}")
    gone = BK.prune(root, {"hourly": 4, "daily": 3, "weekly": 2, "monthly": 2})
    kept = BK.list_snapshots(root)
    assert gone and 4 <= len(kept) <= 11
    assert kept[-1].name.startswith((t0 + timedelta(hours=24 * 40 - 6)).strftime("%Y%m%d"))


def test_health_reports_degraded_without_scans_or_backups(tmp_path, monkeypatch):
    monkeypatch.setattr(BK, "DEFAULT_DIR", tmp_path / "none")
    conn = get_connection(tmp_path / "h.db")
    h = HL.health(conn)
    assert h["state"] == "down" and "no scan yet" in h["problems"] and h["policy_version"]
    assert HL.ping(h, url=None) is False                   # no URL configured: nothing is sent


def test_env_load_never_crashes_on_empty_db(tmp_path):
    conn = get_connection(tmp_path / "e.db")
    env = G.Env.load(conn, source="deriv")
    assert env.account["mode"] is None
