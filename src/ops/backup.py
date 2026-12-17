"""Consistent backups, verification and isolated restore (K04).

* Uses SQLite's online backup API (safe while Kora is writing; copying the live WAL file is not).
* Every snapshot gets a manifest: UTC time, app commit, schema/policy/engine versions, per-file SHA-256,
  integrity_check result, row counts per table and the ledger's high-water marks.
* Optional encryption (Fernet, from the `cryptography` package) when KORA_BACKUP_KEY is set. Without a key
  the copy is NOT encrypted, and the manifest says so - don't point an unencrypted copy at a cloud folder.
* Optional offsite copy: KORA_BACKUP_OFFSITE_DIR (or settings.backup.offsite_dir) - e.g. a OneDrive or
  Google Drive *desktop-synced* folder. Kora never calls a cloud API or changes any sharing.
* restore() only ever writes into a NEW, empty directory. Swapping a restored copy in for the live database
  is a manual step with Kora stopped (docs/governance/runbook_backup_restore.md).

Retention: 24 hourly, 7 daily, 4 weekly, 6 monthly snapshots.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "backups"
DATA = ROOT / "data"
MANIFEST = "manifest.json"
KEEP = {"hourly": 24, "daily": 7, "weekly": 4, "monthly": 6}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except Exception:
        return None


def _fernet():
    key = os.environ.get("KORA_BACKUP_KEY")
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError as e:
        raise RuntimeError("KORA_BACKUP_KEY is set but the 'cryptography' package isn't installed "
                           "(py -3.13 -m pip install cryptography)") from e
    return Fernet(key.encode() if isinstance(key, str) else key)


def new_key() -> str:
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


def db_facts(path: Path) -> dict:
    """integrity_check, row counts and ledger high-water marks of one SQLite file (opened read-only)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(tables)}
        marks = {}
        for t, col in (("gov_decisions", "evaluated_at"), ("gov_signals", "first_seen_at"), ("gov_lifecycle_events", "created_at"),
                       ("kora_plans", "created_at"), ("trades", "close_time")):
            if t in tables:
                marks[t] = con.execute(f'SELECT MAX("{col}") FROM "{t}"').fetchone()[0]
        schema = hashlib.sha256("\n".join(r[0] or "" for r in con.execute(
            "SELECT sql FROM sqlite_master ORDER BY type, name")).encode()).hexdigest()[:16]
        return {"integrity": ok, "counts": counts, "high_water": marks, "schema_hash": schema}
    finally:
        con.close()


def snapshot(dbs: dict[str, Path] | None = None, out_root: Path | None = None, label: str = "hourly",
             offsite: str | None = None) -> Path:
    """Back up each database with the online backup API into backups/<UTC stamp>_<label>/ and write a manifest."""
    from src.governance.policy import versions
    dbs = dbs or {"trades": DATA / "trades.db", "candles": DATA / "candles.db"}
    out_root = Path(out_root or DEFAULT_DIR)
    stamp = _now().strftime("%Y%m%dT%H%M%SZ")
    dest = out_root / f"{stamp}_{label}"
    tmp = out_root / f".{stamp}_{label}.partial"
    tmp.mkdir(parents=True, exist_ok=False)
    fer = _fernet()
    files = {}
    try:
        for name, src in dbs.items():
            src = Path(src)
            if not src.exists():
                continue
            plain = tmp / f"{name}.db"
            s, d = sqlite3.connect(str(src), timeout=30), sqlite3.connect(str(plain))
            try:
                s.backup(d, pages=4096)
            finally:
                d.close()
                s.close()
            facts = db_facts(plain)
            if facts["integrity"] != "ok":
                raise RuntimeError(f"{name}: integrity_check failed on the snapshot: {facts['integrity']}")
            entry = {"file": plain.name, "sha256": _sha(plain), "bytes": plain.stat().st_size, **facts}
            if fer:
                enc = tmp / f"{name}.db.enc"
                enc.write_bytes(fer.encrypt(plain.read_bytes()))
                plain.unlink()
                entry.update(file=enc.name, encrypted=True, sha256_encrypted=_sha(enc))
            files[name] = entry
        man = {"created_at": _now().isoformat(), "label": label, "app_commit": _commit(), **versions(),
               "encrypted": bool(fer), "files": files,
               "note": None if fer else "NOT encrypted - set KORA_BACKUP_KEY before copying offsite"}
        (tmp / MANIFEST).write_text(json.dumps(man, indent=2))
        tmp.rename(dest)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    off = offsite or os.environ.get("KORA_BACKUP_OFFSITE_DIR")
    if off:
        if not fer:
            man["offsite"] = "skipped: refusing to copy an unencrypted backup offsite (set KORA_BACKUP_KEY)"
        else:
            target = Path(off) / dest.name
            shutil.copytree(dest, target)
            man["offsite"] = str(target)
        (dest / MANIFEST).write_text(json.dumps(man, indent=2))
    return dest


def list_snapshots(out_root: Path | None = None) -> list[Path]:
    root = Path(out_root or DEFAULT_DIR)
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if p.is_dir() and (p / MANIFEST).exists()), key=lambda p: p.name)


def verify(snap: Path, workdir: Path | None = None) -> dict:
    """Decrypt (if needed) into a scratch dir, re-hash, integrity-check, compare counts, and check that a
    sample signal -> decision -> forward-outcome chain still joins. Writes the result into the manifest."""
    import tempfile
    snap = Path(snap)
    man = json.loads((snap / MANIFEST).read_text())
    fer = _fernet() if man.get("encrypted") else None
    if man.get("encrypted") and not fer:
        return {"ok": False, "error": "snapshot is encrypted but KORA_BACKUP_KEY isn't set"}
    res = {"ok": True, "checked_at": _now().isoformat(), "files": {}}
    with tempfile.TemporaryDirectory(dir=workdir) as td:
        for name, e in man["files"].items():
            src = snap / e["file"]
            plain = Path(td) / f"{name}.db"
            if e.get("encrypted"):
                if _sha(src) != e["sha256_encrypted"]:
                    res["files"][name] = {"ok": False, "error": "encrypted file hash mismatch"}
                    res["ok"] = False
                    continue
                plain.write_bytes(fer.decrypt(src.read_bytes()))
            else:
                shutil.copy2(src, plain)
            r = {"sha256": _sha(plain) == e["sha256"]}
            facts = db_facts(plain)
            r["integrity"] = facts["integrity"] == "ok"
            r["counts"] = facts["counts"] == e["counts"]
            if name == "trades":
                r["chain"] = _chain_ok(plain)
            r["ok"] = all(v for k, v in r.items() if k != "chain") and r.get("chain", True) is not False
            res["files"][name] = r
            res["ok"] = res["ok"] and r["ok"]
    man["verified"] = res
    (snap / MANIFEST).write_text(json.dumps(man, indent=2))
    return res


def _chain_ok(path: Path):
    """True if a recent decision joins its signal (and a forward plan joins its signal), None if there's
    nothing to check yet, False if a link is broken."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "gov_decisions" not in tabs:
            return None
        row = con.execute("SELECT d.signal_id, s.signal_id FROM gov_decisions d LEFT JOIN gov_signals s ON s.signal_id = d.signal_id "
                          "WHERE d.signal_id IS NOT NULL ORDER BY d.evaluated_at DESC LIMIT 1").fetchone()
        if row is None:
            return None
        if row[1] is None:
            return False
        cols = {r[1] for r in con.execute("PRAGMA table_info(kora_plans)")} if "kora_plans" in tabs else set()
        if "signal_id" in cols:
            bad = con.execute("SELECT COUNT(*) FROM kora_plans p LEFT JOIN gov_signals s ON s.signal_id = p.signal_id "
                              "WHERE p.signal_id IS NOT NULL AND s.signal_id IS NULL").fetchone()[0]
            if bad:
                return False
        return True
    finally:
        con.close()


def restore(snap: Path, to_dir: Path) -> dict:
    """Restore a snapshot into a NEW empty directory (never over the live data)."""
    snap, to_dir = Path(snap), Path(to_dir)
    if to_dir.exists() and any(to_dir.iterdir()):
        raise FileExistsError(f"{to_dir} isn't empty - restore only into a new, empty directory")
    if to_dir.resolve() == DATA.resolve():
        raise PermissionError("won't restore over the live data directory; stop Kora and swap files by hand")
    man = json.loads((snap / MANIFEST).read_text())
    fer = _fernet() if man.get("encrypted") else None
    if man.get("encrypted") and not fer:
        raise RuntimeError("snapshot is encrypted but KORA_BACKUP_KEY isn't set")
    to_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, e in man["files"].items():
        dst = to_dir / f"{name}.db"
        src = snap / e["file"]
        dst.write_bytes(fer.decrypt(src.read_bytes()) if e.get("encrypted") else src.read_bytes())
        ok = _sha(dst) == e["sha256"] and db_facts(dst)["integrity"] == "ok"
        out[name] = {"path": str(dst), "ok": ok}
    return out


def prune(out_root: Path | None = None, keep: dict | None = None) -> list[str]:
    """Keep the newest N per bucket (hourly / daily / weekly / monthly); delete only Kora's own snapshot dirs."""
    keep = keep or KEEP
    snaps = list_snapshots(out_root)
    keepers: set = set()
    buckets = {"hourly": lambda d: d.strftime("%Y%m%d%H"), "daily": lambda d: d.strftime("%Y%m%d"),
               "weekly": lambda d: d.strftime("%G%V"), "monthly": lambda d: d.strftime("%Y%m")}
    for b, fn in buckets.items():
        seen = []
        for p in reversed(snaps):
            try:
                d = datetime.strptime(p.name.split("_")[0], "%Y%m%dT%H%M%SZ")
            except ValueError:
                continue
            k = fn(d)
            if k not in seen:
                seen.append(k)
                if len(seen) <= keep.get(b, 0):
                    keepers.add(p)
    gone = []
    for p in snaps:
        if p not in keepers:
            shutil.rmtree(p)
            gone.append(p.name)
    return gone


def status(out_root: Path | None = None) -> dict:
    snaps = list_snapshots(out_root)
    if not snaps:
        return {"last": None, "age_h": None, "verified_at": None, "count": 0, "encrypted": None}
    man = json.loads((snaps[-1] / MANIFEST).read_text())
    ver = None
    for p in reversed(snaps):
        m = json.loads((p / MANIFEST).read_text())
        if (m.get("verified") or {}).get("ok"):
            ver = m["verified"]["checked_at"]
            break
    age = (_now() - datetime.fromisoformat(man["created_at"])).total_seconds() / 3600
    return {"last": snaps[-1].name, "age_h": round(age, 2), "verified_at": ver, "count": len(snaps),
            "encrypted": man.get("encrypted"), "offsite": man.get("offsite")}
