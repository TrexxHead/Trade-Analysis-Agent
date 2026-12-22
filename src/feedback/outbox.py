"""Outbox for the optional Notion / Sheets mirrors (K05-e, K05-j).

One row per (event, destination). A background worker - never the scan loop - sends due rows through an adapter,
backs off exponentially on failure (honouring Retry-After), and parks a row as 'dead' after MAX_ATTEMPTS so you can
replay it once the cause is fixed. Nothing is queued unless sync is switched on for that destination, so with sync
off this module does nothing at all.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.feedback import store as S

MAX_ATTEMPTS = 8
BASE_DELAY_S = 60
MAX_DELAY_S = 6 * 3600
DESTINATIONS = ("notion", "sheets")


class RetryLater(Exception):
    """An adapter's way of saying 'not now' (rate limit, 5xx, timeout). `after` is seconds, from Retry-After if given."""

    def __init__(self, message: str, after: float | None = None):
        super().__init__(message)
        self.after = after


class Permanent(Exception):
    """A request the destination will never accept as it is (bad schema, 400, 401/403): dead-letter immediately."""


def _t(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def enabled_destinations(conn) -> list[str]:
    from src.analyst.config import get_settings
    cfg = (get_settings(conn).get("feedback_sync") or {})
    if not cfg.get("enabled"):
        return []
    return [d for d in cfg.get("destinations") or [] if d in DESTINATIONS]


def enqueue_item(conn, item: dict, event: str, destinations: list[str] | None = None, now=None) -> int:
    S.ensure(conn)
    dests = destinations if destinations is not None else enabled_destinations(conn)
    if not dests:
        return 0
    from src.analyst.config import get_settings
    opt = (get_settings(conn).get("feedback_sync") or {}).get("share") or {}
    payload = {"event": event, "row": S.export_row({**item, "_current_note": S.current_note(conn, item)}, opt),
               "sync_version": S.sync_version(item)}
    key = f"{item['capture_id']}:{event}:{item['updated_at']}"
    t = _t(now).isoformat()
    n = 0
    for d in dests:
        cur = conn.execute("INSERT OR IGNORE INTO fb_outbox (event_key, destination, capture_id, payload_json, created_at, next_at) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (key, d, item["capture_id"], json.dumps(payload), t, t))
        n += cur.rowcount
    conn.commit()
    return n


def backoff(attempts: int, after: float | None = None) -> float:
    if after is not None:
        return max(1.0, min(float(after), MAX_DELAY_S))
    return float(min(MAX_DELAY_S, BASE_DELAY_S * 2 ** max(0, attempts - 1)))


def run_once(conn, adapters: dict, now=None, limit: int = 50) -> dict:
    """Send what's due. `adapters` maps destination -> object with .upsert(row, sync_version) -> remote_id."""
    S.ensure(conn)
    t = _t(now)
    due = [dict(r) for r in conn.execute("SELECT * FROM fb_outbox WHERE status = 'pending' AND next_at <= ? ORDER BY id LIMIT ?",
                                         (t.isoformat(), limit))]
    res = {"sent": 0, "retry": 0, "dead": 0, "skipped": 0}
    for row in due:
        ad = adapters.get(row["destination"])
        if ad is None:
            res["skipped"] += 1
            continue
        p = json.loads(row["payload_json"])
        attempts = row["attempts"] + 1
        try:
            rid = ad.upsert(p["row"], p.get("sync_version"))
            conn.execute("UPDATE fb_outbox SET status = 'sent', attempts = ?, sent_at = ?, remote_id = ?, last_error = NULL WHERE id = ?",
                         (attempts, t.isoformat(), None if rid is None else str(rid), row["id"]))
            res["sent"] += 1
        except Permanent as e:
            conn.execute("UPDATE fb_outbox SET status = 'dead', attempts = ?, last_error = ? WHERE id = ?",
                         (attempts, f"permanent: {e}"[:500], row["id"]))
            res["dead"] += 1
        except Exception as e:      # RetryLater, timeouts, anything unexpected
            after = getattr(e, "after", None)
            if attempts >= MAX_ATTEMPTS:
                conn.execute("UPDATE fb_outbox SET status = 'dead', attempts = ?, last_error = ? WHERE id = ?",
                             (attempts, str(e)[:500] or type(e).__name__, row["id"]))
                res["dead"] += 1
            else:
                nxt = (t + timedelta(seconds=backoff(attempts, after))).isoformat()
                conn.execute("UPDATE fb_outbox SET attempts = ?, next_at = ?, last_error = ? WHERE id = ?",
                             (attempts, nxt, str(e)[:500] or type(e).__name__, row["id"]))
                res["retry"] += 1
        conn.commit()
    return res


def replay(conn, row_id: int | None = None, destination: str | None = None, now=None) -> int:
    """Put dead rows back in the queue (one, all for a destination, or all)."""
    S.ensure(conn)
    q, a = "UPDATE fb_outbox SET status = 'pending', attempts = 0, next_at = ? WHERE status = 'dead'", [_t(now).isoformat()]
    if row_id is not None:
        q += " AND id = ?"
        a.append(row_id)
    if destination:
        q += " AND destination = ?"
        a.append(destination)
    n = conn.execute(q, a).rowcount
    conn.commit()
    return n


def restore(conn, destination: str, now=None) -> int:
    """S6.07: rebuild a mirror from the local ledger (after it was wiped, or a new sheet/database was connected).
    Every item's current state is queued once for that destination; upserts are keyed on the capture ID, so running it
    twice never makes duplicate rows. The local ledger stays the source of truth."""
    S.ensure(conn)
    t = _t(now).isoformat()
    n = 0
    for r in conn.execute("SELECT * FROM fb_items ORDER BY created_at").fetchall():
        item = dict(r)
        n += enqueue_item(conn, item, f"restore@{t}", destinations=[destination], now=now)
    return n


def health(conn, now=None) -> dict:
    """Pending count, oldest queued item, last success, failures and dead letters - per destination."""
    S.ensure(conn)
    t = _t(now)
    out = {"enabled": enabled_destinations(conn), "destinations": {}}
    for d in DESTINATIONS:
        pend = conn.execute("SELECT COUNT(*), MIN(created_at) FROM fb_outbox WHERE destination = ? AND status = 'pending'", (d,)).fetchone()
        dead = conn.execute("SELECT COUNT(*) FROM fb_outbox WHERE destination = ? AND status = 'dead'", (d,)).fetchone()[0]
        last = conn.execute("SELECT MAX(sent_at) FROM fb_outbox WHERE destination = ? AND status = 'sent'", (d,)).fetchone()[0]
        failing = conn.execute("SELECT COUNT(*) FROM fb_outbox WHERE destination = ? AND status = 'pending' AND attempts > 0",
                               (d,)).fetchone()[0]
        err = conn.execute("SELECT last_error FROM fb_outbox WHERE destination = ? AND last_error IS NOT NULL ORDER BY id DESC LIMIT 1",
                           (d,)).fetchone()
        oldest_min = None
        if pend[1]:
            oldest_min = round((t - datetime.fromisoformat(pend[1])).total_seconds() / 60)
        out["destinations"][d] = {"pending": pend[0], "oldest_min": oldest_min, "dead": dead, "failing": failing,
                                  "last_success": last, "last_error": err[0] if err else None}
    out["ok"] = all(v["dead"] == 0 and (v["oldest_min"] or 0) < 24 * 60 for v in out["destinations"].values())
    return out
