#!/usr/bin/env python
"""Starts the local dashboard at http://127.0.0.1:<port> (default 5000).

Binds to 127.0.0.1 only, on purpose - this serves your trade history and
account P&L, so it isn't meant to be reachable from anywhere but your own
machine.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

load_dotenv()  # needed for METAAPI_TOKEN/METAAPI_ACCOUNT_ID/DASHBOARD_PASSWORD when
# launched without a shell that already has them exported (e.g. Task Scheduler) -
# must run before importing src.dashboard.app, which reads DASHBOARD_PASSWORD
# at import time.

from src.dashboard.app import app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--host", default="127.0.0.1",
                        help="127.0.0.1 = this machine only (default). The cloud server runs behind Caddy on 127.0.0.1 too.")
    args = parser.parse_args()

    from src.analyst import llm, strategy_fixes
    from src.store.db import kora_connection
    try:
        for msg in (strategy_fixes.apply(kora_connection()), strategy_fixes.add_gold_daily(kora_connection()),
                    strategy_fixes.update_gold_daily(kora_connection()),
                    strategy_fixes.gold_daily_retest(kora_connection())):
            if msg:
                print(msg)
    except Exception as e:
        print(f"strategy update skipped: {e}")
    llm.warm_up()   # load the Claude SDK in the background so Kora's first answer isn't slow
    print(f"Dashboard running at http://{args.host}:{args.port} (Ctrl+C to stop)")
    try:
        from waitress import serve   # production-grade, multi-threaded, works on Windows and Linux
        serve(app, host=args.host, port=args.port, threads=12, channel_timeout=60, ident="kora")
    except ImportError:
        app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
