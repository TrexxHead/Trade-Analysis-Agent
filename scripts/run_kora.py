#!/usr/bin/env python
"""Runs Kora, the market-analysis agent: live feed + scheduled multi-timeframe
analysis of the watchlist + alerts. Kora never places orders.

    python scripts/run_kora.py                    # real data via MetaApi (needs .env)
    KORA_DATA_SOURCE=sim python scripts/run_kora.py   # simulated data, for demos
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

load_dotenv()

from src.analyst.service import KoraService  # noqa: E402

if __name__ == "__main__":
    from src.ops import instance
    _held = instance.claim()
    if _held is None:
        raise SystemExit("Kora is already running on this PC (another window, or the log-in autostart). "
                         "Close the extra window: two copies fight over the database and the Telegram bot.")
    try:
        asyncio.run(KoraService().run())
    except KeyboardInterrupt:
        print("\nKora stopped.")
