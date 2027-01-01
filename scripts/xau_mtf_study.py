"""Run the XAUUSD multi-timeframe study (research only) and write the report.

    py -3.13 scripts/backfill_history.py XAUUSD H4 H1 M15 M5     # first, if the candle store is thin
    py -3.13 scripts/xau_mtf_study.py                            # reads the local candle store (Deriv or MT5)

It preregisters the comparison series in Kora's experiment registry, records every comparison as a trial and writes
docs/research/xau_mtf_study.json plus the numbers block of docs/research/xau_mtf_study.md. Nothing it finds changes
any live setting: every variant stays research-only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.analyst import mtf_study as MS  # noqa: E402
from src.analyst.research import DEFAULT_SPREAD  # noqa: E402
from src.store import candles as CS  # noqa: E402
from src.store.db import get_connection  # noqa: E402

OUT_JSON = os.path.join(ROOT, "docs", "research", "xau_mtf_study.json")


def _f(x, fmt="{:+.3f}"):
    return "n/a" if x is None else fmt.format(x)


def summary_lines(res: dict, md: dict) -> list[str]:
    b = res["baseline"]["metrics"]
    L = [f"Data: {res['range']['from'][:10]} to {res['range']['to'][:10]} (15m), source {res['source']}; spread {res['spread']} "
         f"charged at the conservative scenario (1.5x spread, 0.05 ATR stop slippage).",
         f"Parents (15m pullbacks with agreeing closed 4H/1H trends): {res['parents']} - " +
         ", ".join(f"{k} {v}" for k, v in sorted(res["fates"].items())) + ".",
         f"B0 baseline: {res['baseline']['n']} trades, {_f(b['expectancy_per_fill'])}R per trade, win rate "
         f"{_f(b['win_rate'], '{:.0%}')}, worst {_f(b['worst_r'], '{:+.2f}')}R, max drawdown {_f(b['max_drawdown_r'], '{:.1f}')}R, "
         f"severe costs {_f(b['severe_cost_mean_r'])}R; first half {_f(res['baseline']['first_half'])}R, second half "
         f"{_f(res['baseline']['second_half'])}R; mean without the best day {_f(b['mean_ex_best_day'])}R.",
         "By direction: " + "; ".join(f"{k} {v['n']} at {_f(v['mean_r'])}R" for k, v in b["by_direction"].items()) +
         ". By ADX strength: " + "; ".join(f"{k} {v['n']} at {_f(v['mean_r'])}R" for k, v in b["by_regime"].items()) + ".",
         "",
         "| Component (vs B0, paired per original opportunity) | n | Mean difference | 95% range (day-clustered) | p (better) | Holm |",
         "|---|---|---|---|---|---|"]
    for k, c in res["components"].items():
        if "n" not in c:
            L.append(f"| {k} | - | {c.get('status', '')} | | | |")
            continue
        L.append(f"| {c.get('label', k)} | {c['n']} | {_f(c.get('mean_diff'))}R | {_f(c.get('lo'))} to {_f(c.get('hi'))}R | "
                 f"{_f(c.get('p_better'), '{:.3f}')} | {'yes' if c.get('holm_significant') else 'no'} |")
    m5 = res["components"].get("m5_confirm") or {}
    if m5.get("n") is not None:
        L += ["", f"5m confirmation detail: {m5.get('filled')} filled, {m5.get('no_fill')} no-fill "
                  f"({m5.get('avoided_losses')} avoided losses, {m5.get('missed_winners')} missed winners), {m5.get('no_data')} without "
                  f"5m data; mean latency {_f(m5.get('latency_min'), '{:.0f}')} min; cost change {_f(m5.get('cost_change_r'))}R; "
                  f"MFE change {_f(m5.get('mfe_change'))}R; MAE change {_f(m5.get('mae_change'))}R."]
    L += ["", f"Model D comparator (unchanged, separately versioned): {md.get('n')} trades at {_f(md.get('expectancy'))}R on {md.get('engine')}."]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=None, help="candle store source (deriv or mt5); default: whichever has more 15m bars")
    ap.add_argument("--db", default=None, help="SQLite file for the experiment registry (default: Kora's own)")
    a = ap.parse_args(argv)
    srcs = [a.source] if a.source else ["mt5", "deriv"]
    best = max(srcs, key=lambda s: len(CS.load(s, "XAUUSD", "M15")))
    data = {tf: CS.load(best, "XAUUSD", tf) for tf in ("H4", "H1", "M15", "M5")}
    if len(data["M15"]) < 2000 or len(data["H4"]) < 200:
        print(f"Not enough XAUUSD history in the {best} store ({ {k: len(v) for k, v in data.items()} }). "
              f"Run scripts/backfill_history.py XAUUSD H4 H1 M15 M5 first.")
        return 1
    conn = get_connection(a.db) if a.db else get_connection()
    spread = DEFAULT_SPREAD["XAUUSD"]
    res = MS.run_series(data, spread, conn=conn)
    res["source"] = best
    res["bars"] = {k: len(v) for k, v in data.items()}
    res["ran_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    md = MS.model_d(data["M15"], spread)
    res["model_d"] = md
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1, default=str)
    print("\n".join(summary_lines(res, md)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
