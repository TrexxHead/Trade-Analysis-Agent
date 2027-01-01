#!/usr/bin/env python
"""K00 runtime audit: measures what can only be measured on your PC. Read-only, no network.

    py -3.13 scripts/kora_audit.py            # readable report
    py -3.13 scripts/kora_audit.py --json     # same, as JSON (safe to share: no account numbers, balances or secrets)

Reports: database sizes, row counts, candle coverage per market/timeframe, scan timing (p50/p95), duplicate
plans, forward outcomes on the current simulator vs legacy, decisions by status and lifecycle states.
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data"


def _ro(path: Path):
    """Open read-only so the audit can never change anything (works while Kora is running)."""
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 2)


def _tables(con):
    return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def audit() -> dict:
    out: dict = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "files": {}}
    for f in sorted(DATA.glob("*.db*")):
        out["files"][f.name] = round(f.stat().st_size / 1e6, 2)          # MB
    tdb, cdb = DATA / "trades.db", DATA / "candles.db"
    if tdb.exists():
        con = _ro(tdb)
        tabs = _tables(con)
        out["rows"] = {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tabs}
        if "kora_plans" in tabs:
            cols = {r[1] for r in con.execute("PRAGMA table_info(kora_plans)")}
            out["plans_by_status"] = dict(con.execute("SELECT status, COUNT(*) FROM kora_plans GROUP BY status").fetchall())
            out["duplicate_plans"] = con.execute(
                "SELECT COUNT(*) FROM (SELECT code, setup, direction, round(entry, 4) e, substr(created_at, 1, 13) h, COUNT(*) n "
                "FROM kora_plans GROUP BY 1,2,3,4,5 HAVING n > 1)").fetchone()[0]
            if "engine_version" in cols:
                out["outcomes"] = {
                    "engine": dict(con.execute("SELECT COALESCE(engine_version,'legacy'), COUNT(*) FROM kora_plans "
                                               "WHERE status IN ('won','lost','expired') GROUP BY 1").fetchall())}
        if "gov_scan_stats" in tabs:
            secs = [r[0] for r in con.execute("SELECT seconds FROM gov_scan_stats WHERE seconds IS NOT NULL")]
            out["scan_seconds"] = {"n": len(secs), "p50": _pct(secs, 0.5), "p95": _pct(secs, 0.95), "max": max(secs) if secs else None}
        if "gov_decisions" in tabs:
            out["decisions_by_status"] = dict(con.execute("SELECT status, COUNT(*) FROM gov_decisions GROUP BY status").fetchall())
        if "gov_lifecycle_events" in tabs:
            cur = {r[0]: "SHADOW" for r in con.execute("SELECT DISTINCT scope FROM gov_lifecycle_events")}   # default state
            # same rule as lifecycle.state(): the last transition/migration with a target wins
            for r in con.execute("SELECT scope, to_state FROM gov_lifecycle_events WHERE kind IN ('transition','migration') "
                                 "AND to_state IS NOT NULL ORDER BY created_at, rowid"):
                cur[r["scope"]] = r["to_state"]
            states: dict = {}
            for st in cur.values():
                states[st] = states.get(st, 0) + 1
            out["lifecycle_states"] = states
        row = con.execute("SELECT value FROM kv WHERE key='last_cycle'").fetchone() if "kv" in tabs else None
        if row:
            lc = json.loads(row[0])
            out["last_cycle"] = {"at": lc.get("at"), "seconds": lc.get("seconds"), "errors": len(lc.get("errors") or [])}
        out["integrity"] = con.execute("PRAGMA quick_check").fetchone()[0]
        con.close()
    if cdb.exists():
        con = _ro(cdb)
        cov = {}
        for r in con.execute("SELECT src, code, tf, COUNT(*) n, MIN(time) a, MAX(time) b FROM candles GROUP BY 1,2,3 ORDER BY 2,3"):
            cov[f"{r['code']} {r['tf']} ({r['src']})"] = {"bars": r["n"], "from": r["a"][:10], "to": r["b"][:16]}
        out["candle_coverage"] = cov
        con.close()
    try:
        from src.ops import backup
        st = backup.status()
        out["backup"] = {k: st.get(k) for k in ("last", "age_h", "verified_at", "count", "encrypted")}
    except Exception as e:
        out["backup"] = {"error": str(e)}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not (DATA / "trades.db").exists():
        sys.exit(f"no database at {DATA / 'trades.db'} - run this on the PC where Kora runs")
    r = audit()
    if a.json:
        print(json.dumps(r, indent=2, default=str))
        return
    print(f"Kora runtime audit · {r['at']}")
    print("\nFiles (MB): " + ", ".join(f"{k} {v}" for k, v in r["files"].items()))
    print("Integrity: " + str(r.get("integrity")))
    if r.get("scan_seconds"):
        s = r["scan_seconds"]
        print(f"Scan time: p50 {s['p50']}s · p95 {s['p95']}s · max {s['max']}s over {s['n']} cycles")
    if r.get("last_cycle"):
        print(f"Last cycle: {r['last_cycle']}")
    print("\nRows: " + ", ".join(f"{k} {v}" for k, v in sorted((r.get("rows") or {}).items())))
    for k in ("plans_by_status", "outcomes", "duplicate_plans", "decisions_by_status", "lifecycle_states", "backup"):
        if k in r:
            print(f"{k.replace('_', ' ').capitalize()}: {r[k]}")
    if r.get("candle_coverage"):
        print("\nCandle coverage:")
        for k, v in r["candle_coverage"].items():
            print(f"  {k:<32} {v['bars']:>7} bars  {v['from']} → {v['to']}")


if __name__ == "__main__":
    main()
