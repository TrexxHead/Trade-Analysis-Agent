#!/usr/bin/env python
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from src.store.db import get_connection, list_proposals
from src.strategy.execution import EXECUTION_REMOVED, reject_proposal

load_dotenv()


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="list pending proposals")
    group.add_argument("--approve", type=int, metavar="ID", help="removed: Kora never places trades")
    group.add_argument("--reject", type=int, metavar="ID")
    parser.add_argument("--note", default=None, help="reason, recorded with a rejection")
    args = parser.parse_args()

    conn = get_connection()

    if args.list:
        for p in list_proposals(conn, status="pending"):
            spec = json.loads(p["order_spec_json"])
            print(f"#{p['id']} [{p['platform']}] {p['symbol']} {p['direction']}")
            print(f"    {p['rationale']}")
            print(f"    order: {spec}")
        return

    if args.approve is not None:
        print(EXECUTION_REMOVED)
        sys.exit(2)

    if args.reject is not None:
        reject_proposal(conn, args.reject, note=args.note)
        print(f"Rejected proposal #{args.reject}")


if __name__ == "__main__":
    main()
