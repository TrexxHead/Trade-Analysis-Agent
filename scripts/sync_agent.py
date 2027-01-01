#!/usr/bin/env python
"""PC sync agent - mirrors your MT5 account to the Kora cloud server.

Runs on the Windows PC next to the MT5 terminal. Every 15 s it pushes balance,
equity, open positions, pending orders and symbol specs; every 5 minutes it
pushes closed trades. When the PC is off the cloud keeps analysing on the
Deriv feed and shows the last synced account with a "synced X ago" label.

Needs in .env on the PC:
    KORA_CLOUD_URL=https://kora.yourdomain.com
    KORA_SYNC_TOKEN=<the same long random value as on the server>

    python scripts/sync_agent.py              # run (Ctrl+C to stop)
    python scripts/sync_agent.py --once       # one push, then exit (test)
    python scripts/sync_agent.py --days 365   # first run: send a year of history
"""
import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv

load_dotenv()

FAST, SLOW = 15, 300   # seconds: account/positions, closed trades


def post(url: str, token: str, body: dict) -> dict:
    data = json.dumps(body, default=str).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/sync", data=data, method="POST",
                                 headers={"Content-Type": "application/json", "X-Kora-Sync-Token": token,
                                          "User-Agent": "kora-sync/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--days", type=int, default=30, help="closed-trade history to send on start (default 30)")
    ap.add_argument("--path", help="terminal64.exe of a SECOND MT5 install (e.g. your demo) to read instead of the default one")
    ap.add_argument("--local", action="store_true", help="write into this PC's Kora database instead of the cloud server")
    ap.add_argument("--demo", action="store_true", help="read the terminal at MT5_DEMO_PATH from .env (your demo install)")
    args = ap.parse_args()
    if args.demo:
        args.path = args.path or os.environ.get("MT5_DEMO_PATH")
        if not args.path:
            raise SystemExit("Set MT5_DEMO_PATH in .env to your demo terminal64.exe (see docs/alerts_setup.md, 'Live + demo').")
    if args.path:
        os.environ["MT5_PATH"] = args.path
        os.environ["KORA_MT5_PATH_LOCKED"] = "1"
        for k in ("MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER"):   # those belong to the main terminal
            os.environ.pop(k, None)
    url, token = os.environ.get("KORA_CLOUD_URL"), os.environ.get("KORA_SYNC_TOKEN")
    if args.local or not url:
        if not args.local:
            print("No KORA_CLOUD_URL set - writing into this PC's database (same as --local).")
        args.local = True
    elif not url or not token:
        raise SystemExit("Set KORA_CLOUD_URL and KORA_SYNC_TOKEN in .env first (see docs/cloud_setup.md).")
    if not args.local and not url.startswith("https://") and "127.0.0.1" not in url and "localhost" not in url:
        raise SystemExit("KORA_CLOUD_URL must start with https:// so your account data is encrypted in transit.")

    from src.analyst.config import instruments
    from src.ingest import mt5_local
    from src.live.sources import MT5Source
    import asyncio

    from src.analyst import keepawake
    keepawake.enable()
    src = MT5Source([m for m in instruments() if not m.get("auto")])   # the core markets, not all 95 Deriv ones
    host = socket.gethostname()
    last_trades, days, started = 0.0, args.days, False
    print(f"Kora sync agent -> {url}  (every {FAST}s; Ctrl+C to stop)")
    while True:
        try:
            if not started:
                asyncio.run(src.start())
                started = True
            snap = src.snapshot()
            body = {"account": snap["account"], "positions": snap["positions"], "orders": snap.get("orders", []),
                    "symbol_specs": snap.get("specs") or {}, "quotes": snap.get("quotes", {}), "host": host, "terminal": True}
            if time.time() - last_trades > SLOW:
                now = datetime.now(timezone.utc)
                body["trades"] = mt5_local.fetch_trades(now - timedelta(days=days), now + timedelta(days=1))
                body["days"] = days
            if args.local:
                from src.store import accounts
                from src.store.db import kora_connection
                where = accounts.apply_snapshot(kora_connection(), body["account"], body["positions"], body["orders"],
                                                None, body.get("trades"), via="local-agent")
                r = {"trades": len(body.get("trades") or []), "stored_as": where}
            else:
                r = post(url, token, body)
            if "trades" in body:
                last_trades, days = time.time(), 3   # after the first full send, only recent days
                kind = "DEMO" if (body["account"] or {}).get("type") in ("DEMO", "CONTEST") else "LIVE"
                print(f"{datetime.now():%H:%M:%S} synced {kind} account {body['account'].get('login')} + {r.get('trades', 0)} trades")
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:200]
            print(f"{datetime.now():%H:%M:%S} server said {e.code}: {msg}", file=sys.stderr)
            if e.code == 403:
                raise SystemExit("The server rejected the sync token - make KORA_SYNC_TOKEN match the server's .env.")
        except Exception as e:   # MT5 closed, no internet, server restarting... keep trying
            print(f"{datetime.now():%H:%M:%S} sync failed: {e}", file=sys.stderr)
            started = started and "terminal" not in str(e).lower()
        if args.once:
            break
        time.sleep(FAST)


if __name__ == "__main__":
    main()
