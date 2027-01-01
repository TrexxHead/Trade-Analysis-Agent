"""Edits coming back from a mirror (K05-h): an offline inbox.

Records pulled from Notion or Sheets (by a sync run you start) are applied to the local ledger only when it's safe:

* duplicate - the same remote edit was already processed (deduped on source + remote_key);
* invalid   - unknown capture ID, field or value: nothing is applied;
* echo      - the record matches what Kora already has (our own write coming back): ignored;
* conflict  - you changed it in the hub AND in the mirror since the last sync: queued for you, nothing applied;
* applied   - a clean edit made in the mirror: written as revisions with origin = the mirror (never echoed back);
* created   - a new note typed into the mirror: captured with a new capture ID (acknowledged back to the mirror).

Every record gets an acknowledgement so the mirror side can show what happened.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from src.feedback import store as S

EDITABLE = ("status", "severity", "experiment_id", "category")
_LABEL_TO_KEY = {
    "status": {v.lower(): k for k, v in S.STATUSES.items()},
    "category": {v.lower(): k for k, v in S.CATEGORIES.items()},
}


def _norm(field: str, v):
    if v in (None, ""):
        return None
    v = str(v).strip()
    if field in _LABEL_TO_KEY:
        return _LABEL_TO_KEY[field].get(v.lower(), v if v in (S.STATUSES if field == "status" else S.CATEGORIES) else "__bad__")
    if field == "severity":
        return v.lower() if v.lower() in S.SEVERITIES else "__bad__"
    return v[:120]


def _log(conn, source, remote_key, capture_id, rec, result, note=None):
    conn.execute("INSERT OR IGNORE INTO fb_inbox (source, remote_key, capture_id, payload_json, received_at, result, note) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (source, remote_key, capture_id, json.dumps(rec, default=str)[:4000],
                                                  datetime.now(timezone.utc).isoformat(timespec="seconds"), result, note))
    conn.commit()
    return {"remote_key": remote_key, "capture_id": capture_id, "result": result, "note": note}


def apply(conn, source: str, records: list[dict]) -> list[dict]:
    S.ensure(conn)
    if source not in ("notion", "sheets"):
        raise S.FeedbackError("unknown source")
    acks = []
    for rec in records:
        rk = str(rec.get("remote_key") or "").strip()
        if not rk:
            acks.append({"remote_key": None, "capture_id": rec.get("capture_id"), "result": "invalid", "note": "no remote_key"})
            continue
        if conn.execute("SELECT 1 FROM fb_inbox WHERE source = ? AND remote_key = ?", (source, rk)).fetchone():
            acks.append({"remote_key": rk, "capture_id": rec.get("capture_id"), "result": "duplicate", "note": None})
            continue
        cid = (rec.get("capture_id") or "").strip()
        if not cid:                                     # a new note typed straight into the mirror
            cat = _norm("category", rec.get("category")) or "idea"
            if cat == "__bad__" or not (rec.get("note") or "").strip():
                acks.append(_log(conn, source, rk, None, rec, "invalid", "a new row needs a note and a known category"))
                continue
            item = S.capture(conn, cat, rec["note"], origin=source, code=rec.get("market"))
            acks.append(_log(conn, source, rk, item["capture_id"], rec, "created"))
            continue
        item = S.get(conn, cid)
        if not item:
            acks.append(_log(conn, source, rk, cid, rec, "invalid", "unknown capture ID"))
            continue
        wanted = {}
        bad = []
        for f in EDITABLE:
            if f in rec:
                v = _norm(f, rec[f])
                if v == "__bad__":
                    bad.append(f)
                elif f == "status" and v is None:
                    bad.append(f)
                else:
                    wanted[f] = v
        if bad:
            acks.append(_log(conn, source, rk, cid, rec, "invalid", f"bad value for {', '.join(bad)}"))
            continue
        current = S.sync_version(item)
        if S.sync_version({**item, **wanted}) == current:
            acks.append(_log(conn, source, rk, cid, rec, "echo"))
            continue
        base = rec.get("sync_version")
        if base and base != current:
            acks.append(_log(conn, source, rk, cid, rec, "conflict",
                             "changed in the hub and in the mirror since the last sync - choose on the Knowledge page"))
            continue
        S.revise(conn, cid, wanted, why=f"edited in {source.title()}", actor=source, origin=source)
        acks.append(_log(conn, source, rk, cid, rec, "applied"))
    return acks


def conflicts(conn, limit: int = 50) -> list[dict]:
    S.ensure(conn)
    out = []
    for r in conn.execute("SELECT * FROM fb_inbox WHERE result = 'conflict' ORDER BY id DESC LIMIT ?", (limit,)):
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        out.append(d)
    return out
