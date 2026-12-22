#!/usr/bin/env python
"""Re-run Kora's results on the shared simulator (sim-1.0) and show them next to the old fill model.

Read-only: it reads candles from data/candles.db and your saved settings, and changes nothing in the database.
Use it once after updating, to see how much of each old result survives next-bar fills, bid/ask spread and stop
slippage. A big drop means the old number was flattered by the old fill model.

    py -3.13 scripts/rerun_sim.py                     # every watchlist market
    py -3.13 scripts/rerun_sim.py --code XAUUSD
    py -3.13 scripts/rerun_sim.py --json              # also save the report to reports_out/

Results from either column are history, not proof: under policy P1 only the fresh forward record counts.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.analyst import calibration as CAL  # noqa: E402
from src.analyst import rules as R  # noqa: E402
from src.analyst import strategies as ST  # noqa: E402
from src.analyst.config import by_code, get_settings, watchlist_codes  # noqa: E402
from src.sim.engine import ENGINE_VERSION  # noqa: E402
from src.store import candles as CS  # noqa: E402
from src.store.db import kora_connection, kv_get  # noqa: E402


def best_series(code: str, tf: str) -> list[dict]:
    """The longest stored series for this market and timeframe, from whichever source has the most bars."""
    rows = [r for r in CS.stats() if r["code"] == code and r["tf"] == tf]
    if not rows:
        return []
    src = max(rows, key=lambda r: r["bars"])["src"]
    return CS.load(src, code, tf)


def summary(rs: list[float]) -> dict:
    return {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 3) if rs else None, "total_r": round(sum(rs), 2)}


def spread_for(conn, code: str) -> float:
    try:
        from src.analyst import spreads
        return float(spreads.typical(conn, code) or 0.0)
    except Exception:
        return 0.0


def builtin(code: str, meta: dict, spread: float) -> list[dict]:
    h1 = best_series(code, "H1")
    if len(h1) < 400:
        return [{"what": "Built-in setups", "code": code, "note": f"only {len(h1)} H1 candles stored, skipped"}]
    old, new = {}, {}
    for t in CAL.replay(h1, meta, engine="legacy"):
        old.setdefault((t["setup"], t["direction"]), []).append(t["r"])
    for t in CAL.replay(h1, meta, spread=spread):
        new.setdefault((t["setup"], t["direction"]), []).append(t["r"])
    return [{"what": f"{k[0]} {k[1]}", "code": code, "tf": "H1", "legacy": summary(old.get(k, [])),
             "sim": summary(new.get(k, []))} for k in sorted(set(old) | set(new))]


def rule_rows(label: str, code: str, params: dict, meta: dict, spread: float) -> list[dict]:
    p = R.norm(params)
    c = best_series(code, p.get("entry_tf") or "H1")
    if len(c) < 300:
        return [{"what": label, "code": code, "note": f"only {len(c)} {p.get('entry_tf')} candles stored, skipped"}]
    a = R.run(c, p, meta, exits=[p["exit"]], cost=spread, engine="legacy")[0]
    b = R.run(c, p, meta, exits=[p["exit"]], cost=spread)[0]
    return [{"what": label, "code": code, "tf": p.get("entry_tf"), "dataset": b.get("dataset"),
             "legacy": summary([t["r"] for t in a["trades"]]), "sim": summary([t["r"] for t in b["trades"]])}]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", help="one market (default: your watchlist)")
    ap.add_argument("--json", action="store_true", help="also save the report to reports_out/")
    args = ap.parse_args()
    conn = kora_connection()
    settings = get_settings(conn)
    cat = by_code()
    codes = [args.code.upper()] if args.code else watchlist_codes(settings)
    rows = []
    for code in codes:
        meta = cat.get(code)
        if not meta:
            print(f"{code}: unknown market, skipped")
            continue
        spread = spread_for(conn, code)
        print(f"{code}: spread charged {spread:g} ({'typical logged' if spread else 'none logged yet: costs are slippage only'})")
        rows += builtin(code, meta, spread)
        for st in ST.saved(settings):
            if code not in (st.get("instruments") or [code]):
                continue
            params = st["params"] if ST.is_rules(st) else ST.to_rules(st)
            rows += rule_rows(f"Your strategy: {st['name']}", code, params, meta, spread)
        for s in kv_get(conn, "kora_strategies") or []:
            if s.get("code") == code and s.get("status") in ("training", "live"):
                rows += rule_rows(f"Lab: {s.get('label') or s.get('id')}", code, s["params"], meta, spread)

    def fmt(d):
        return "—" if not d or not d.get("n") else f"{d['avg_r']:+.2f}R × {d['n']}"
    print(f"\n{'Market':<10} {'Result':<44} {'Old fill model':>16} {ENGINE_VERSION:>16}  Change")
    for r in rows:
        if r.get("note"):
            print(f"{r['code']:<10} {r['what'][:44]:<44} {r['note']}")
            continue
        a, b = r["legacy"], r["sim"]
        ch = f"{b['avg_r'] - a['avg_r']:+.2f}R" if a.get("n") and b.get("n") else ""
        print(f"{r['code']:<10} {r['what'][:44]:<44} {fmt(a):>16} {fmt(b):>16}  {ch}")
    print("\nNothing was changed. Kora's live calibration moves to the new numbers at the next retrain "
          "(py -3.13 scripts/train_kora.py, or Retrain on the Lab page).")
    if args.json:
        out = Path(__file__).resolve().parents[1] / "reports_out"
        out.mkdir(exist_ok=True)
        path = out / f"rerun_sim_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json"
        path.write_text(json.dumps({"engine_version": ENGINE_VERSION, "at": datetime.now(timezone.utc).isoformat(),
                                    "rows": rows}, indent=1), encoding="utf-8")
        print(f"Saved {path}")


if __name__ == "__main__":
    main()
