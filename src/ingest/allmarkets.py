"""Keep every Deriv market's history in the local candle store, quietly, in the background.

Why: so any market can be opened, researched or added to a list at any time with its chart already there, without
streaming 95 live prices (about 1.5 GB a day). This keeps H1, H4 and D1 for all of them, refreshed hourly, a few
requests at a time on its own Deriv connection, so it never holds up the live feed or the scan. After the first fill
(about 7 MB once) it downloads only the bars since the last visit (src/ingest/history.py): roughly 3 MB a day.

It also keeps a small board (kv market_board: last close and the day's change per market, as of the last finished
bar it fetched) for the Markets page, and refreshes Deriv's market list once a day (src/ingest/catalog.py).
Prices only: the Deriv feed never sees your account.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

from src.ingest import history as HIST

TFS = {"H1": (400, 3600), "H4": (300, 4 * 3600), "D1": (220, 12 * 3600)}   # bars kept, how often refreshed (s)
PER_STEP = 6                                     # requests per step; a step runs about once a minute
PACE_S = 0.3                                     # gap between requests: well inside Deriv's rate limits
CATALOG_EVERY_S = 24 * 3600


class Sweep:
    def __init__(self, metas: list[dict]):
        self.metas = [m for m in metas if m.get("deriv_symbol")]
        self.src = None
        self.done: dict[tuple, float] = {}        # (code, tf) -> monotonic time of the last refresh
        self.failed: dict[tuple, float] = {}
        self.catalog_at: float | None = None      # monotonic time of the last market-list refresh (None = never)
        self.task: asyncio.Task | None = None
        self.stats = {"requests": 0, "bars": 0, "errors": 0}

    def due(self, now_m: float | None = None) -> list[tuple]:
        """(code, tf) pairs due for a refresh, never refreshed first, then the stalest."""
        now_m = time.monotonic() if now_m is None else now_m
        out = []
        for m in self.metas:
            for tf, (_, every) in TFS.items():
                k = (m["code"], tf)
                if now_m - self.failed.get(k, -1e12) < 3600:
                    continue
                last = self.done.get(k)
                if last is None or now_m - last >= every:
                    out.append((last if last is not None else -1e12, k))
        return [k for _, k in sorted(out)]

    async def _source(self):
        if self.src is None:
            from src.live.sources import DerivSource
            self.src = DerivSource(self.metas)
            self.src.set_live(set())               # no tick streams on this connection: history only
            await self.src.start()
        return self.src

    def kick(self, conn) -> None:
        """Start one step in the background unless one is still running (never awaited by the service loop)."""
        if self.task is not None and not self.task.done():
            return
        self.task = asyncio.get_running_loop().create_task(self.step(conn))

    async def step(self, conn, n: int = PER_STEP) -> int:
        todo = self.due()[:n]
        catalog_due = self.catalog_at is None or time.monotonic() - self.catalog_at >= CATALOG_EVERY_S
        if not todo and not catalog_due:
            return 0
        try:
            src = await self._source()
        except Exception as e:
            print(f"all-markets history: Deriv unreachable ({e}); will retry", flush=True)
            self.src = None
            return 0
        if catalog_due:
            self.catalog_at = time.monotonic()
            try:
                from src.ingest import catalog as DC
                await DC.refresh(conn, src._call)
            except Exception as e:
                print(f"Deriv market list refresh skipped: {e}", flush=True)
        by = {m["code"]: m for m in self.metas}
        moved = 0
        for code, tf in todo:
            m = by[code]
            count = TFS[tf][0]
            try:
                bars, info = await HIST.get("deriv", code, tf, count, lambda k, m=m, tf=tf: src.candles(m["deriv_symbol"], tf, k))
                self.done[(code, tf)] = time.monotonic()
                self.stats["requests"] += 1
                self.stats["bars"] += info.get("downloaded") or 0
                moved += 1
                if tf == "D1" and bars:
                    self._board(conn, code, bars)
            except Exception as e:
                # one miss ends the step: Deriv drops a connection after a run of failed requests, and the market
                # is retried in an hour. A closed connection is reopened next step.
                self.failed[(code, tf)] = time.monotonic()
                self.stats["errors"] += 1
                self.stats["last_error"] = f"{code} {tf}: {e}"[:200]
                if "closed" in str(e).lower() or "ConnectionClosed" in type(e).__name__ or self.src.reader is None \
                        or self.src.reader.done():
                    self.src = None
                break
            await asyncio.sleep(PACE_S)
        return moved

    @staticmethod
    def _board(conn, code: str, d1: list[dict]) -> None:
        from src.store.db import kv_get, kv_set
        last = d1[-1]
        prev = d1[-2]["close"] if len(d1) > 1 else None
        board = kv_get(conn, "market_board", {}) or {}
        board[code] = {"close": last["close"], "bar": last["time"],
                       "change_pct": round((last["close"] / prev - 1) * 100, 2) if prev else None,
                       "at": datetime.now(timezone.utc).isoformat()}
        kv_set(conn, "market_board", board)

    async def close(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
        if self.src is not None:
            await self.src.close()
