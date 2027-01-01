"""Check the implementation tracker (docs/implementation/tasks.yaml).

    python scripts/check_implementation.py                 # report; exit 1 on errors or stale proofs
    python scripts/check_implementation.py --stamp S1.02   # record the proof for VERIFIED tasks (after their tests pass)
    python scripts/check_implementation.py --stamp all     # re-stamp every VERIFIED task
    python scripts/check_implementation.py --write         # also write the status block and sign-off ticks into docs/KORA-IMPLEMENTATION.md
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.ops import tracker as T  # noqa: E402

TASKS = os.path.join(ROOT, "docs", "implementation", "tasks.yaml")
DOC = os.path.join(ROOT, "docs", "KORA-IMPLEMENTATION.md")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stamp", nargs="*", default=None)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--file", default=TASKS)
    a = ap.parse_args()
    data = T.load(a.file)
    if a.stamp is not None:
        ids = ["*"] if (not a.stamp or a.stamp == ["all"]) else a.stamp
        env = f"{platform.system()} sandbox, Python {platform.python_version()}"
        done = T.stamp(data, ids, ROOT, env)
        T.save(a.file, data)
        print("stamped:", ", ".join(done) or "nothing")
    res = T.check(data, ROOT)
    out = T.render(res)
    print(out)
    if a.write and os.path.exists(DOC):
        txt = open(DOC, encoding="utf-8").read()
        block = "<!-- tracker:start -->\n```\n" + out + "\n```\n<!-- tracker:end -->"
        txt = re.sub(r"<!-- tracker:start -->.*?<!-- tracker:end -->", lambda m: block, txt, flags=re.S)
        txt = T.signoff(txt, data, res)          # sign-off lines tick only when all their tasks are VERIFIED
        open(DOC, "w", encoding="utf-8").write(txt)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
