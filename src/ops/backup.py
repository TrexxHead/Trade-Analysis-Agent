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

* Snapshots are gzip-compressed (then encrypted, when a key is set). Kora's trades.db is mostly JSON, so this
  usually shrinks a copy several times over. Snapshots made before compression are still read normally.
* A snapshot is refused when the disk is too full to hold it safely (never fills your drive).

Retention: 24 hourly, 7 daily, 4 weekly, 6 monthly snapshots.
"""
from __future__ import annotations

import gzip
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
# K04-a targets (proposed; yours to confirm - see docs/governance/runbook_backup_restore.md)
RPO_LOCAL_H = 1.0       # at most 1 hour of data lost when restoring from this PC's own snapshots
RPO_OFFSITE_H = 24.0    # at most 24 hours lost if the PC itself is gone (once an offsite folder is set)
RTO_H = 2.0             # back up and running within 2 hours, following the runbook
DRILL_FILE = "last_drill.json"
MIN_FREE_BYTES = 2 * 1024 ** 3          # always leave at least 2 GB free on the backup drive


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


class BackupKeyError(RuntimeError):
    """KORA_BACKUP_KEY is set but unusable. The message never contains the key."""


def _fernet():
    key = (os.environ.get("KORA_BACKUP_KEY") or "").strip().strip('"').strip("'").strip()
    if key.startswith("KORA_BACKUP_KEY="):          # the whole .env line pasted as the value
        key = key.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError as e:
        raise BackupKeyError("KORA_BACKUP_KEY is set but the 'cryptography' package isn't installed "
                             "(py -3.13 -m pip install --user cryptography)") from e
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        raise BackupKeyError(
            f"KORA_BACKUP_KEY in .env isn't a valid backup key (it has {len(key)} characters; a real one is the "
            "44-character line that `py -3.13 scripts/backup_kora.py --new-key` prints, ending in '='). "
            "Make a new one, replace the whole KORA_BACKUP_KEY line with it, then restart Kora. "
            "Nothing was backed up with the bad key.") from None


def key_problem() -> str | None:
    """Why the configured backup key can't be used, or None if it's fine / not set."""
    try:
        _fernet()
        return None
    except BackupKeyError as e:
        return str(e)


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
    fer = _fernet()                       # a bad key stops here, before anything is written
    need = sum(Path(p).stat().st_size for p in dbs.values() if Path(p).exists())
    out_root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(out_root).free
    if free < 2 * need + MIN_FREE_BYTES:
        raise RuntimeError(f"not enough free disk for a backup: {free / 1e9:.1f} GB free, need about "
                           f"{(2 * need + MIN_FREE_BYTES) / 1e9:.1f} GB. Free some space or prune old snapshots.")
    tmp.mkdir(parents=True, exist_ok=False)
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
            gz = tmp / f"{name}.db.gz"
            with open(plain, "rb") as fi, gzip.open(gz, "wb", compresslevel=6) as fo:
                shutil.copyfileobj(fi, fo, 1 << 20)
            plain.unlink()
            stored = gz
            if fer:
                stored = tmp / f"{name}.db.gz.enc"
                stored.write_bytes(fer.encrypt(gz.read_bytes()))
                gz.unlink()
            entry.update(file=stored.name, compressed=True, encrypted=bool(fer), sha256_stored=_sha(stored),
                         stored_bytes=stored.stat().st_size)
            files[name] = entry
        man = {"created_at": _now().isoformat(), "label": label, "app_commit": _commit(), **versions(),
               "encrypted": bool(fer), "files": files,
               "note": None if fer else "NOT encrypted - set KORA_BACKUP_KEY before copying offsite"}
        (tmp / MANIFEST).write_text(json.dumps(man, indent=2), encoding="utf-8")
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
        (dest / MANIFEST).write_text(json.dumps(man, indent=2), encoding="utf-8")
    return dest


def list_snapshots(out_root: Path | None = None) -> list[Path]:
    root = Path(out_root or DEFAULT_DIR)
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if p.is_dir() and (p / MANIFEST).exists()), key=lambda p: p.name)


def _materialize(snap: Path, e: dict, fer, dst: Path) -> str | None:
    """Write one snapshot file back out as a plain .db at dst. Returns an error string, or None if fine.
    Handles every format Kora has written: plain, encrypted (old), gzip, gzip + encrypted."""
    src = snap / e["file"]
    want = e.get("sha256_stored") or e.get("sha256_encrypted")
    if want and _sha(src) != want:
        return "stored file hash mismatch (the backup file was changed or damaged)"
    data_path = src
    if e.get("encrypted"):
        if not fer:
            return "snapshot is encrypted but KORA_BACKUP_KEY isn't set"
        dec = dst.with_suffix(".dec")
        try:
            dec.write_bytes(fer.decrypt(src.read_bytes()))
        except Exception:
            return "can't decrypt: the key in .env isn't the key this backup was made with"
        data_path = dec
    if e.get("compressed"):
        with gzip.open(data_path, "rb") as fi, open(dst, "wb") as fo:
            shutil.copyfileobj(fi, fo, 1 << 20)
    else:
        shutil.copyfile(data_path, dst)
    if data_path != src:
        data_path.unlink()
    return None


def verify(snap: Path, workdir: Path | None = None) -> dict:
    """Decrypt (if needed) into a scratch dir, re-hash, integrity-check, compare counts, and check that a
    sample signal -> decision -> forward-outcome chain still joins. Writes the result into the manifest."""
    import tempfile
    snap = Path(snap)
    man = json.loads((snap / MANIFEST).read_text(encoding="utf-8"))
    try:
        fer = _fernet() if man.get("encrypted") else None
    except BackupKeyError as e:
        return {"ok": False, "error": str(e)}
    if man.get("encrypted") and not fer:
        return {"ok": False, "error": "snapshot is encrypted but KORA_BACKUP_KEY isn't set"}
    res = {"ok": True, "checked_at": _now().isoformat(), "files": {}}
    with tempfile.TemporaryDirectory(dir=workdir) as td:
        for name, e in man["files"].items():
            plain = Path(td) / f"{name}.db"
            err = _materialize(snap, e, fer, plain)
            if err:
                res["files"][name] = {"ok": False, "error": err}
                res["ok"] = False
                continue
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
    (snap / MANIFEST).write_text(json.dumps(man, indent=2), encoding="utf-8")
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
    man = json.loads((snap / MANIFEST).read_text(encoding="utf-8"))
    fer = _fernet() if man.get("encrypted") else None
    if man.get("encrypted") and not fer:
        raise RuntimeError("snapshot is encrypted but KORA_BACKUP_KEY isn't set")
    to_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, e in man["files"].items():
        dst = to_dir / f"{name}.db"
        err = _materialize(snap, e, fer, dst)
        if err:
            out[name] = {"path": str(dst), "ok": False, "error": err}
            continue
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
    man = json.loads((snaps[-1] / MANIFEST).read_text(encoding="utf-8"))
    ver = None
    for p in reversed(snaps):
        m = json.loads((p / MANIFEST).read_text(encoding="utf-8"))
        if (m.get("verified") or {}).get("ok"):
            ver = m["verified"]["checked_at"]
            break
    age = (_now() - datetime.fromisoformat(man["created_at"])).total_seconds() / 3600
    size = sum(f.stat().st_size for p in snaps for f in p.iterdir() if f.is_file())
    return {"last": snaps[-1].name, "age_h": round(age, 2), "verified_at": ver, "count": len(snaps),
            "encrypted": man.get("encrypted"), "offsite": man.get("offsite"), "total_mb": round(size / 1e6, 1),
            "drill": last_drill(out_root)}


def drill(snap: Path | None = None, out_root: Path | None = None, now: datetime | None = None) -> dict:
    """K04-a restore drill: restore the newest (or given) snapshot into a throwaway folder, check every file's hash,
    integrity and row counts against the manifest, time it, and compare with the RPO/RTO targets. Never touches the
    live data. The result is saved next to the snapshots (last_drill.json) so health can show it."""
    import tempfile
    import time
    root = Path(out_root) if out_root else DEFAULT_DIR
    snaps = list_snapshots(root)
    if snap is None and not snaps:
        return {"ok": False, "error": "no snapshots yet - run scripts/backup_kora.py --now first"}
    snap = Path(snap) if snap else snaps[-1]
    man = json.loads((snap / MANIFEST).read_text(encoding="utf-8"))
    t0 = time.monotonic()
    work = Path(tempfile.mkdtemp(prefix="kora-drill-"))
    try:
        res = restore(snap, work / "restored")
        counts_ok = True
        for name, e in man["files"].items():
            got = res.get(name) or {}
            if got.get("ok"):
                facts = db_facts(Path(got["path"]))
                got["rows_match"] = facts.get("counts") == e.get("counts")
                counts_ok = counts_ok and got["rows_match"]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    secs = round(time.monotonic() - t0, 2)
    t = now or _now()
    age_h = round((t - datetime.fromisoformat(man["created_at"])).total_seconds() / 3600, 2)
    ok = bool(res) and all(v.get("ok") for v in res.values()) and counts_ok
    out = {"at": t.isoformat(), "snapshot": snap.name, "ok": ok, "restore_seconds": secs, "snapshot_age_h": age_h,
           "rpo_target_h": RPO_LOCAL_H, "rpo_met": age_h <= RPO_LOCAL_H, "rto_target_h": RTO_H,
           "files": {k: {kk: v.get(kk) for kk in ("ok", "rows_match", "error")} for k, v in res.items()},
           "note": ("Restore checks passed" if ok else "Restore FAILED - see files") + f" in {secs:g}s. "
                   + (f"Newest snapshot was {age_h:g} h old (target {RPO_LOCAL_H:g} h)." if age_h > RPO_LOCAL_H
                      else f"Newest snapshot was {age_h:g} h old, within the {RPO_LOCAL_H:g} h target.")
                   + f" The {RTO_H:g} h recovery target also covers stopping Kora and swapping files by hand (runbook)."}
    try:
        (root / DRILL_FILE).write_text(json.dumps(out, indent=2), encoding="utf-8")
    except OSError:
        pass
    return out


def last_drill(out_root: Path | None = None) -> dict | None:
    p = (Path(out_root) if out_root else DEFAULT_DIR) / DRILL_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
