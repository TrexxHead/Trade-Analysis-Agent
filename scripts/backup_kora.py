#!/usr/bin/env python
"""Kora backups: snapshot, verify, restore (into a new folder only), list, prune, make a key.

    py -3.13 scripts/backup_kora.py --now              # snapshot trades.db + candles.db now
    py -3.13 scripts/backup_kora.py --verify latest    # restore-test the newest snapshot in a scratch folder
    py -3.13 scripts/backup_kora.py --restore latest --to ~/kora_restore_test
    py -3.13 scripts/backup_kora.py --list
    py -3.13 scripts/backup_kora.py --new-key          # prints a key for KORA_BACKUP_KEY (put it in .env + your password manager)
    py -3.13 scripts/backup_kora.py --check-key        # is the key in .env usable? (never prints it)
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

from src.ops import backup as BK  # noqa: E402

load_dotenv()


def _pick(name: str) -> Path:
    snaps = BK.list_snapshots()
    if not snaps:
        sys.exit("no snapshots yet - run with --now first")
    if name == "latest":
        return snaps[-1]
    p = Path(name)
    return p if p.is_absolute() else BK.DEFAULT_DIR / name


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--now", action="store_true")
    g.add_argument("--verify", metavar="SNAPSHOT")
    g.add_argument("--restore", metavar="SNAPSHOT")
    g.add_argument("--list", action="store_true")
    g.add_argument("--prune", action="store_true")
    g.add_argument("--new-key", action="store_true")
    g.add_argument("--check-key", action="store_true", help="check KORA_BACKUP_KEY in .env without backing up")
    g.add_argument("--drill", nargs="?", const="latest", metavar="SNAPSHOT",
                   help="timed restore drill into a throwaway folder (never touches live data)")
    ap.add_argument("--to", help="empty folder to restore into")
    ap.add_argument("--trades-only", action="store_true")
    a = ap.parse_args()
    if a.new_key:
        try:
            key = BK.new_key()
        except ImportError:
            sys.exit("Install the encryption package first: py -3.13 -m pip install --user cryptography")
        print(f"KORA_BACKUP_KEY={key}")
        print("\nReplace the KORA_BACKUP_KEY line in .env with the whole line above (nothing else on that line), "
              "save the key in your password manager, then restart Kora. Without it, encrypted backups can't be restored.",
              file=sys.stderr)
    elif a.now:
        dbs = {"trades": BK.DATA / "trades.db"} if a.trades_only else None
        try:
            snap = BK.snapshot(dbs, label="manual")
        except RuntimeError as e:          # bad key, missing package, disk too full: say why, no traceback
            sys.exit(f"Backup not made: {e}")
        man = json.loads((snap / BK.MANIFEST).read_text(encoding="utf-8"))
        print(f"snapshot: {snap}")
        for n, e in man["files"].items():
            stored = e.get("stored_bytes")
            print(f"  {n}: {e['bytes'] / 1e6:.1f} MB"
                  + (f" -> {stored / 1e6:.1f} MB compressed" if stored else "")
                  + f", integrity {e['integrity']}, {sum(e['counts'].values())} rows, "
                  f"{'encrypted' if e.get('encrypted') else 'NOT encrypted'}")
        if man.get("offsite"):
            print(f"  offsite: {man['offsite']}")
    elif a.verify:
        res = BK.verify(_pick(a.verify))
        print(json.dumps(res, indent=2))
        sys.exit(0 if res.get("ok") else 1)
    elif a.drill:
        res = BK.drill(None if a.drill == "latest" else _pick(a.drill))
        if res.get("error"):
            sys.exit(res["error"])
        print(res["note"])
        for n, f in res["files"].items():
            print(f"  {n}: {'ok' if f.get('ok') else 'FAILED'}" + ("" if f.get("rows_match") in (None, True) else " (row counts differ)")
                  + (f" - {f['error']}" if f.get("error") else ""))
        sys.exit(0 if res["ok"] else 1)
    elif a.check_key:
        prob = BK.key_problem()
        print(prob or ("Backup key OK - new backups will be encrypted." if os.environ.get("KORA_BACKUP_KEY")
                       else "No KORA_BACKUP_KEY set - backups are compressed but NOT encrypted (fine if they stay on this PC)."))
        sys.exit(1 if prob else 0)
    elif a.restore:
        if not a.to:
            sys.exit("--to <new empty folder> is required")
        print(json.dumps(BK.restore(_pick(a.restore), Path(a.to).expanduser()), indent=2))
    elif a.list:
        for p in BK.list_snapshots():
            m = json.loads((p / BK.MANIFEST).read_text(encoding="utf-8"))
            v = m.get("verified") or {}
            print(f"{p.name}  {', '.join(m['files'])}  {'enc' if m.get('encrypted') else 'plain'}  "
                  f"{'verified ' + v['checked_at'][:16] if v.get('ok') else ('VERIFY FAILED' if v else 'not verified')}")
    elif a.prune:
        print("\n".join(BK.prune()) or "nothing to prune")


if __name__ == "__main__":
    main()
