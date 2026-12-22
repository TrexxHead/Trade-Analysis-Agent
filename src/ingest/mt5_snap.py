"""Screenshots of your real MT5 charts, via the KoraSnap Expert Advisor.

The MetaTrader5 Python package can't take screenshots, so a tiny EA
(mql5/KoraSnap.mq5, never trades) does it: we drop a request file into the
terminal's MQL5\\Files folder, the EA opens that chart with your template,
draws Kora's plan and saves a PNG back into the same folder.

If the EA isn't running we stop asking for 10 minutes, so alerts are never
held up waiting for it.
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

_SKIP_UNTIL = 0.0
LAST_ERROR: str | None = None


def files_dir() -> Path | None:
    try:
        from src.ingest import mt5_local
        info = mt5_local.connect().terminal_info()
        return Path(info.data_path) / "MQL5" / "Files" if info else None
    except Exception:
        return None


def capture(symbol: str, tf: str, cand: dict | None = None, digits: int = 2, title: str = "",
            timeout: float = 9.0) -> bytes | None:
    """PNG of the MT5 chart (with Kora's levels drawn on it), or None."""
    global _SKIP_UNTIL, LAST_ERROR
    if time.time() < _SKIP_UNTIL:
        return None
    folder = files_dir()
    if folder is None:
        LAST_ERROR = "MT5 terminal not connected"
        return None
    folder.mkdir(parents=True, exist_ok=True)
    rid = uuid.uuid4().hex[:10]
    c = cand or {}
    f = lambda k: f"{c[k]:.{digits}f}" if c.get(k) is not None else ""   # noqa: E731
    fields = [rid, symbol, tf, f("entry"), f("stop"), f("tp1"), f("tp2"), c.get("direction", ""),
              title.replace("|", "/")[:120]]
    req, tmp = folder / "kora_snap_req.txt", folder / f"kora_snap_req.{rid}.tmp"
    png, done = folder / f"kora_snap_{rid}.png", folder / f"kora_snap_{rid}.done"
    tmp.write_text("|".join(fields), encoding="ascii", errors="replace")
    os.replace(tmp, req)                         # atomic: the EA never reads half a request
    end = time.time() + timeout
    while time.time() < end and not done.exists():
        time.sleep(0.25)
    try:
        if not done.exists():
            LAST_ERROR = "KoraSnap EA didn't answer - is it attached to a chart in MT5?"
            _SKIP_UNTIL = time.time() + 600
            req.unlink(missing_ok=True)
            return None
        status = done.read_text(errors="replace").strip()
        if status != "ok" or not png.exists():
            LAST_ERROR = status
            return None
        LAST_ERROR = None
        return png.read_bytes()
    finally:
        for p in (png, done):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
