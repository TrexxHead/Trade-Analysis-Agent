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
    f = snap / "trades.db.gz"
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
    assert (enc / "trades.db.gz.enc").exists() and not (enc / "trades.db").exists() and not (enc / "trades.db.gz").exists()
    assert b"SQLite format" not in (enc / "trades.db.gz.enc").read_bytes()[:64]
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


def test_bad_key_is_a_clear_error_and_writes_nothing(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    p, _ = _db(tmp_path)
    monkeypatch.setenv("KORA_BACKUP_KEY", "my-secret-password")
    with pytest.raises(BK.BackupKeyError) as e:
        BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    assert "18 characters" in str(e.value) and "my-secret-password" not in str(e.value)   # never echoes the key
    assert not (tmp_path / "bk").exists() or not list((tmp_path / "bk").iterdir())
    assert BK.key_problem() and "--new-key" in BK.key_problem()
    good = BK.new_key()
    for pasted in (f'"{good}"', f"  {good}  ", f"KORA_BACKUP_KEY={good}"):      # common .env paste slips still work
        monkeypatch.setenv("KORA_BACKUP_KEY", pasted)
        assert BK.key_problem() is None


def test_wrong_key_says_so(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    p, _ = _db(tmp_path)
    monkeypatch.setenv("KORA_BACKUP_KEY", BK.new_key())
    snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    monkeypatch.setenv("KORA_BACKUP_KEY", BK.new_key())
    res = BK.verify(snap)
    assert not res["ok"] and "isn't the key this backup was made with" in res["files"]["trades"]["error"]


def test_compressed_and_old_uncompressed_snapshots_both_restore(tmp_path, monkeypatch):
    import shutil
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, conn = _db(tmp_path)
    from src.store.db import kv_set
    for i in range(400):
        kv_set(conn, f"k{i}", {"text": "analysis " * 60, "i": i})
    snap = BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    e = json.loads((snap / BK.MANIFEST).read_text())["files"]["trades"]
    assert e["compressed"] and e["stored_bytes"] < e["bytes"] / 3          # JSON-heavy DBs shrink a lot
    assert BK.verify(snap)["ok"]
    assert BK.restore(snap, tmp_path / "r1")["trades"]["ok"]
    # an old-format snapshot (plain .db, no compression fields), as written before this change
    old = tmp_path / "bk" / "20261201T000000Z_hourly"
    old.mkdir()
    shutil.copy(p, old / "trades.db")
    man = {"created_at": "2026-12-01T00:00:00+00:00", "encrypted": False,
           "files": {"trades": {"file": "trades.db", "sha256": BK._sha(old / "trades.db"), **BK.db_facts(old / "trades.db")}}}
    (old / BK.MANIFEST).write_text(json.dumps(man))
    assert BK.verify(old)["ok"] and BK.restore(old, tmp_path / "r2")["trades"]["ok"]


def test_refuses_when_disk_is_too_full(tmp_path, monkeypatch):
    import collections
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    p, _ = _db(tmp_path)
    Usage = collections.namedtuple("Usage", "total used free")
    monkeypatch.setattr(BK.shutil, "disk_usage", lambda _p: Usage(10, 10, 100 * 1024 ** 2))
    with pytest.raises(RuntimeError, match="not enough free disk"):
        BK.snapshot({"trades": p}, out_root=tmp_path / "bk")
    assert not list((tmp_path / "bk").iterdir())


def test_service_records_a_backup_failure_once_and_health_shows_it(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    import types
    from src.analyst import service as SV
    from src.ops import health as HL
    from src.store.db import get_connection, kv_get
    data = tmp_path / "data"
    data.mkdir()
    db = data / "trades.db"
    get_connection(db).close()
    monkeypatch.setattr(SV, "kora_connection", lambda: get_connection(db))
    monkeypatch.setattr(BK, "DATA", data)
    monkeypatch.setattr(BK, "DEFAULT_DIR", tmp_path / "bk")
    monkeypatch.setenv("KORA_BACKUP_KEY", "not-a-real-key")
    fake = types.SimpleNamespace()
    SV.KoraService._backup_bg(fake)
    SV.KoraService._backup_bg(fake)                       # the 10-minute retry must not spam the feed
    conn = get_connection(db)
    assert "isn't a valid backup key" in kv_get(conn, "backup_state")["error"]
    n = conn.execute("SELECT COUNT(*) FROM decisions WHERE action = 'BACKUP — failed'").fetchone()[0]
    assert n == 1
    h = HL.health(conn)
    assert any("backup key invalid" in p for p in h["problems"]) and h["backup"]["key_problem"]
    monkeypatch.setenv("KORA_BACKUP_KEY", BK.new_key())   # fixed key: next run backs up and clears the error
    SV.KoraService._backup_bg(fake)
    assert "error" not in kv_get(conn, "backup_state") and BK.status()["encrypted"]


def test_same_idea_is_not_logged_twice_when_atr_shifts(tmp_path):
    from src.store.db import get_connection, record_plan, similar_plan_exists
    conn = get_connection(tmp_path / "p.db")
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "grade": "A", "confidence": 72,
            "entry_type": "limit", "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0, "tp2": 2690.0, "rr1": 2.0}
    assert not similar_plan_exists(conn, "XAUUSD", "trend_pullback", "long", 2650.0, 2.5)
    assert record_plan(conn, "XAUUSD:trend_pullback:long:265", "XAUUSD", cand, 2, None)
    assert similar_plan_exists(conn, "XAUUSD", "trend_pullback", "long", 2651.0, 2.5)        # same idea, new ATR bucket
    assert not similar_plan_exists(conn, "XAUUSD", "trend_pullback", "long", 2660.0, 2.5)    # a genuinely new level
    assert not similar_plan_exists(conn, "XAUUSD", "trend_pullback", "short", 2650.0, 2.5)


def test_restore_drill_times_itself_and_checks_rows(tmp_path, monkeypatch):
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    root = tmp_path / "bk"
    assert "no snapshots" in BK.drill(out_root=root)["error"]
    p, conn = _db(tmp_path)
    snap = BK.snapshot({"trades": p}, out_root=root)
    res = BK.drill(out_root=root)
    assert res["ok"] and res["files"]["trades"]["rows_match"] and res["restore_seconds"] >= 0
    assert res["rpo_met"] and res["rpo_target_h"] == BK.RPO_LOCAL_H and res["rto_target_h"] == BK.RTO_H
    assert BK.status(root)["drill"]["snapshot"] == snap.name          # health can show the last drill
    late = BK.drill(out_root=root, now=datetime.now(timezone.utc) + timedelta(hours=3))
    assert not late["rpo_met"] and "target" in late["note"]
    assert list(tmp_path.glob("kora-drill-*")) == []                   # nothing left behind
