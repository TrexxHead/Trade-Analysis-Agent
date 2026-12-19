"""Backfill Kora's local candle store politely from the free Deriv feed (X3: more history depth).

    py -3.13 scripts/backfill_history.py XAUUSD M5 M15
    py -3.13 scripts/backfill_history.py XAUUSD XAGUSD --tf M5 --pages 40

Read-only market data. It pages backwards 2,000 candles at a time, saves every page as it arrives (so a rate limit or a
closed laptop loses nothing), waits between pages, and backs off for a minute when Deriv says "rate limit". Run it again
later and it carries on from the oldest candle already stored. Deriv only keeps so much history (about 3 months of M5),
so the store grows deeper over weeks mainly because Kora keeps saving new candles; this fills what the feed still has.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.analyst.config import by_code  # noqa: E402
from src.store import candles as CS  # noqa: E402

TFS = ("M5", "M15", "M30", "H1", "H4", "D1")


async def backfill(meta: dict, tf: str, pages: int, pause: float, log=print) -> int:
    from src.live.sources import DerivSource
    have = CS.load("deriv", meta["code"], tf)
    end = datetime.fromisoformat(have[0]["time"]).astimezone(timezone.utc) - timedelta(seconds=1) if have else None
    added = 0
    src = DerivSource([meta])
    src.instruments = []
    await src._connect()
    try:
        done = waits = 0
        while done < pages:            # a rate-limit wait does not use up a page
            try:
                chunk = await src.candles(meta["symbol"], tf, 2000, end)
            except RuntimeError as e:
                if "rate limit" in str(e).lower() and waits < 5:
                    waits += 1
                    log(f"  {meta['code']} {tf}: rate limited, waiting 65 s")
                    await asyncio.sleep(65)
                    continue
                raise
            if end is not None:
                chunk = [c for c in chunk if datetime.fromisoformat(c["time"]) <= end]
            if not chunk:
                log(f"  {meta['code']} {tf}: no older candles on the feed")
                break
            CS.save("deriv", meta["code"], tf, chunk)
            added += len(chunk)
            end = datetime.fromisoformat(chunk[0]["time"]).astimezone(timezone.utc) - timedelta(seconds=1)
            done += 1
            log(f"  {meta['code']} {tf}: +{len(chunk)} back to {chunk[0]['time'][:16]}")
            await asyncio.sleep(pause)
    finally:
        await src.close()
    return added


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="+", help="instrument codes and/or timeframes, e.g. XAUUSD M5 M15")
    ap.add_argument("--tf", action="append", default=[])
    ap.add_argument("--pages", type=int, default=30)
    ap.add_argument("--pause", type=float, default=4.0)
    a = ap.parse_args(argv)
    tfs = [x for x in a.codes if x.upper() in TFS] + a.tf or ["M5"]
    codes = [x.upper() for x in a.codes if x.upper() not in TFS]
    cat = by_code()
    for code in codes:
        if code not in cat or not cat[code].get("deriv_symbol"):
            print(f"{code}: no Deriv symbol configured, skipped")
            continue
        for tf in dict.fromkeys(t.upper() for t in tfs):
            t0 = time.time()
            n = asyncio.run(backfill(cat[code], tf, a.pages, a.pause))
            rows = CS.load("deriv", code, tf)
            span = f"{rows[0]['time'][:10]} to {rows[-1]['time'][:10]}" if rows else "empty"
            print(f"{code} {tf}: {n} fetched, {len(rows)} stored ({span}) in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
