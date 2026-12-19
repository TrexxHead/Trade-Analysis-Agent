"""Stop Windows from going to sleep while Kora is running (the screen can still turn off).

Uses the standard SetThreadExecutionState call - the same thing video players use.
It does NOT override closing the laptop lid; set "When I close the lid" to
"Do nothing" (plugged in) for that - see docs/alerts_setup.md.
Turn off with KORA_KEEP_AWAKE=0 in .env.
"""
from __future__ import annotations

import os
import sys

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def enable() -> bool:
    if sys.platform != "win32" or os.environ.get("KORA_KEEP_AWAKE", "1") == "0":
        return False
    try:
        import ctypes
        ok = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        if ok:
            print("Keeping the PC awake while Kora runs (the screen can still switch off).")
        return bool(ok)
    except Exception as e:
        print(f"Couldn't stop the PC sleeping: {e}", file=sys.stderr)
        return False
