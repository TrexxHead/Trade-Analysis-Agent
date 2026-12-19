#!/usr/bin/env python
"""Feedback mirror tools (Notion / Google Sheets). Sync is OFF until you turn it on in settings.

    py -3.13 scripts/feedback_sync.py --plan          # dry run: the exact Notion database and Sheets tab it would need
    py -3.13 scripts/feedback_sync.py --status        # queue health per destination
    py -3.13 scripts/feedback_sync.py --run           # send what's due (only destinations you enabled and configured)
    py -3.13 scripts/feedback_sync.py --replay        # put dead-lettered items back in the queue (or --replay 12)

See docs/feedback_sync.md before connecting anything.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true")
    g.add_argument("--status", action="store_true")
    g.add_argument("--run", action="store_true")
    g.add_argument("--replay", nargs="?", const="all")
    a = ap.parse_args()
    from src.feedback import provision
    if a.plan:
        print(provision.text())
        return
    from src.feedback import outbox
    from src.store.db import kora_connection
    conn = kora_connection()
    if a.status:
        print(json.dumps(outbox.health(conn), indent=1))
    elif a.run:
        from src.feedback import adapters
        ad = adapters.from_settings(conn)
        if not ad:
            print("Nothing to send to: feedback sync is off, or no destination is configured. See docs/feedback_sync.md.")
            return
        print(json.dumps(outbox.run_once(conn, ad)))
    else:
        n = outbox.replay(conn, None if a.replay == "all" else int(a.replay))
        print(f"{n} item(s) back in the queue.")


if __name__ == "__main__":
    main()
