#!/usr/bin/env python
"""Kora backups: snapshot, verify, restore (into a new folder only), list, prune, make a key.

    py -3.13 scripts/backup_kora.py --now              # snapshot trades.db + candles.db now
    py -3.13 scripts/backup_kora.py --verify latest    # restore-test the newest snapshot in a scratch folder
    py -3.13 scripts/backup_kora.py --restore latest --to ~/kora_restore_test
    py -3.13 scripts/backup_kora.py --list
    py -3.13 scripts/backup_kora.py --new-key          # prints a key for KORA_BACKUP_KEY (put it in .env + your password manager)
"""
import argparse
import json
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
    ap.add_argument("--to", help="empty folder to restore into")
    ap.add_argument("--trades-only", action="store_true")
    a = ap.parse_args()
    if a.new_key:
        print(BK.new_key())
        print("Add to .env as KORA_BACKUP_KEY=... and save it in your password manager - without it, encrypted backups can't be restored.",
              file=sys.stderr)
    elif a.now:
        dbs = {"trades": BK.DATA / "trades.db"} if a.trades_only else None
        snap = BK.snapshot(dbs, label="manual")
        man = json.loads((snap / BK.MANIFEST).read_text())
        print(f"snapshot: {snap}")
        for n, e in man["files"].items():
            print(f"  {n}: {e['bytes'] / 1e6:.1f} MB, integrity {e['integrity']}, {sum(e['counts'].values())} rows, "
                  f"{'encrypted' if e.get('encrypted') else 'NOT encrypted'}")
        if man.get("offsite"):
            print(f"  offsite: {man['offsite']}")
    elif a.verify:
        res = BK.verify(_pick(a.verify))
        print(json.dumps(res, indent=2))
        sys.exit(0 if res.get("ok") else 1)
    elif a.restore:
        if not a.to:
            sys.exit("--to <new empty folder> is required")
        print(json.dumps(BK.restore(_pick(a.restore), Path(a.to).expanduser()), indent=2))
    elif a.list:
        for p in BK.list_snapshots():
            m = json.loads((p / BK.MANIFEST).read_text())
            v = m.get("verified") or {}
            print(f"{p.name}  {', '.join(m['files'])}  {'enc' if m.get('encrypted') else 'plain'}  "
                  f"{'verified ' + v['checked_at'][:16] if v.get('ok') else ('VERIFY FAILED' if v else 'not verified')}")
    elif a.prune:
        print("\n".join(BK.prune()) or "nothing to prune")


if __name__ == "__main__":
    main()
