"""Your feedback on Kora (K05): a local, append-only ledger that is the source of truth.

Every capture keeps its original note forever. Triage changes (status, severity, a linked experiment) are written as
revisions - who, when, what changed and why - so the history can always be replayed. Notion and Google Sheets are
optional mirrors fed from an outbox; nothing here needs them, and nothing leaves this PC unless you turn sync on.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone

CATEGORIES = {
    "helpful": "Helpful", "unclear": "Unclear", "incorrect": "Incorrect", "missed_setup": "Missed setup",
    "disagree": "Disagree", "idea": "Idea", "bug": "Something broke",
}
STATUSES = {"new": "New", "triaged": "Triaged", "accepted": "Accepted", "testing": "Being tested",
            "done": "Done", "rejected": "Not acting on it"}
SEVERITIES = ("low", "medium", "high")
TARGETS = ("decision", "signal", "alert", "chart", "position", "journal", "brief", "page", "general")
ORIGINS = ("hub", "telegram", "notion", "sheets")
MUTABLE = ("status", "severity", "experiment_id", "category")
# S6.06: links that tie a note to the thing it is about. All optional: a note typed while the hub or a feed is down
# is captured unlinked and linked later (each link is a revision, so who linked what, and when, is kept).
LINKS = ("candidate_id", "rule_version", "decision_id", "incident_id", "reviewer", "hypothesis", "experiment_id",
         "resolution")
LINK_COLUMNS = {k: "TEXT" for k in LINKS if k != "experiment_id"} | {"note_version": "INTEGER NOT NULL DEFAULT 0"}
RESOLUTIONS = ("fixed", "no_change", "experiment", "duplicate", "not_reproducible", "wont_fix")

SCHEMA = """
CREATE TABLE IF NOT EXISTS fb_items (
    capture_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, origin TEXT NOT NULL, category TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'low', rating INTEGER, note TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT 'general', target_id TEXT, code TEXT, signal_id TEXT, page TEXT,
    status TEXT NOT NULL DEFAULT 'new', experiment_id TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fb_status ON fb_items(status, created_at);
CREATE TRIGGER IF NOT EXISTS fb_items_original BEFORE UPDATE ON fb_items
WHEN NEW.capture_id IS NOT OLD.capture_id OR NEW.created_at IS NOT OLD.created_at OR NEW.origin IS NOT OLD.origin
  OR NEW.note IS NOT OLD.note OR NEW.target_kind IS NOT OLD.target_kind OR NEW.target_id IS NOT OLD.target_id
  OR NEW.signal_id IS NOT OLD.signal_id OR NEW.rating IS NOT OLD.rating
BEGIN SELECT RAISE(ABORT, 'fb_items: the original capture is immutable - change it through a revision'); END;
CREATE TRIGGER IF NOT EXISTS fb_items_no_delete BEFORE DELETE ON fb_items
BEGIN SELECT RAISE(ABORT, 'fb_items is append-only'); END;

CREATE TABLE IF NOT EXISTS fb_revisions (
    rev_id INTEGER PRIMARY KEY AUTOINCREMENT, capture_id TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL,
    origin TEXT NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT, why TEXT
);
CREATE INDEX IF NOT EXISTS idx_fb_rev ON fb_revisions(capture_id, rev_id);
CREATE TRIGGER IF NOT EXISTS fb_rev_immutable BEFORE UPDATE ON fb_revisions
BEGIN SELECT RAISE(ABORT, 'fb_revisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS fb_rev_no_delete BEFORE DELETE ON fb_revisions
BEGIN SELECT RAISE(ABORT, 'fb_revisions is append-only'); END;

CREATE TABLE IF NOT EXISTS fb_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL, destination TEXT NOT NULL, capture_id TEXT,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', last_error TEXT, sent_at TEXT, remote_id TEXT,
    UNIQUE (event_key, destination)
);
CREATE INDEX IF NOT EXISTS idx_fb_out ON fb_outbox(status, next_at);

CREATE TABLE IF NOT EXISTS fb_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, remote_key TEXT NOT NULL, capture_id TEXT,
    payload_json TEXT NOT NULL, received_at TEXT NOT NULL, result TEXT NOT NULL, note TEXT,
    UNIQUE (source, remote_key)
);
CREATE TRIGGER IF NOT EXISTS fb_inbox_no_delete BEFORE DELETE ON fb_inbox
BEGIN SELECT RAISE(ABORT, 'fb_inbox is append-only'); END;
"""

_READY: set = set()


def ensure(conn) -> None:
    try:
        k = conn.execute("PRAGMA database_list").fetchone()[2] or f"mem:{id(conn)}"
    except Exception:
        k = f"mem:{id(conn)}"
    if k in _READY and not k.startswith("mem:"):
        return
    conn.executescript(SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(fb_items)")}
    for col, typ in LINK_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE fb_items ADD COLUMN {col} {typ}")
    conn.commit()
    _READY.add(k)


def _now(now=None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def new_capture_id() -> str:
    """Stable, globally unique, safe to show: 'fb_' + 12 random hex characters."""
    return "fb_" + secrets.token_hex(6)


class FeedbackError(ValueError):
    pass


def capture(conn, category: str, note: str = "", *, origin: str = "hub", target_kind: str = "general",
            target_id: str | None = None, code: str | None = None, signal_id: str | None = None, page: str | None = None,
            severity: str | None = None, rating: int | None = None, capture_id: str | None = None, now=None,
            links: dict | None = None) -> dict:
    """Record one piece of feedback. Idempotent on capture_id (a retried tap never makes a duplicate).
    `links` (S6.06) are optional; unlinked notes are always accepted."""
    ensure(conn)
    if category not in CATEGORIES:
        raise FeedbackError(f"unknown category {category!r}")
    if origin not in ORIGINS:
        raise FeedbackError(f"unknown origin {origin!r}")
    target_kind = target_kind if target_kind in TARGETS else "general"
    sev = severity if severity in SEVERITIES else ("medium" if category in ("incorrect", "bug", "missed_setup") else "low")
    if rating is not None and not (1 <= int(rating) <= 5):
        raise FeedbackError("rating must be 1-5")
    note = (note or "").strip()[:4000]
    cid = capture_id or new_capture_id()
    have = conn.execute("SELECT * FROM fb_items WHERE capture_id = ?", (cid,)).fetchone()
    if have:
        return dict(have)
    t = _now(now)
    conn.execute("INSERT INTO fb_items (capture_id, created_at, origin, category, severity, rating, note, target_kind, target_id, "
                 "code, signal_id, page, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (cid, t, origin, category, sev, rating, note, target_kind, target_id, code, signal_id, page, t))
    links = {k: str(v).strip()[:200] for k, v in (links or {}).items() if k in LINKS and v not in (None, "")}
    if links.get("resolution") and links["resolution"] not in RESOLUTIONS:
        raise FeedbackError("unknown resolution")
    if links:
        conn.execute(f"UPDATE fb_items SET {', '.join(k + ' = ?' for k in links)} WHERE capture_id = ?", [*links.values(), cid])
    conn.commit()
    item = get(conn, cid)
    try:
        from src.feedback import outbox
        outbox.enqueue_item(conn, item, "created", now=now)
    except Exception:
        pass
    return item


def get(conn, capture_id: str) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM fb_items WHERE capture_id = ?", (capture_id,)).fetchone()
    return dict(r) if r else None


def revise(conn, capture_id: str, changes: dict, why: str, actor: str = "you", origin: str = "hub", now=None) -> dict:
    """Change triage fields. Each changed field becomes a revision row; the original note never changes."""
    ensure(conn)
    item = get(conn, capture_id)
    if not item:
        raise FeedbackError("no such feedback")
    bad = set(changes) - set(MUTABLE) - set(LINKS)
    if bad:
        raise FeedbackError(f"can't change {', '.join(sorted(bad))}")
    if "status" in changes and changes["status"] not in STATUSES:
        raise FeedbackError("unknown status")
    if "severity" in changes and changes["severity"] not in SEVERITIES:
        raise FeedbackError("unknown severity")
    if "category" in changes and changes["category"] not in CATEGORIES:
        raise FeedbackError("unknown category")
    if changes.get("resolution") not in (None, *RESOLUTIONS):
        raise FeedbackError("unknown resolution")
    changes = {k: (None if v in (None, "") else (v if k in MUTABLE and k != "experiment_id" else str(v).strip()[:200]))
               for k, v in changes.items()}
    t = _now(now)
    changed = {k: v for k, v in changes.items() if item.get(k) != v}
    if not changed:
        return item
    for k, v in changed.items():
        conn.execute("INSERT INTO fb_revisions (capture_id, at, actor, origin, field, old, new, why) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (capture_id, t, actor, origin, k, None if item.get(k) is None else str(item.get(k)), None if v is None else str(v),
                      (why or "").strip()[:500]))
    sets = ", ".join(f"{k} = ?" for k in changed)
    conn.execute(f"UPDATE fb_items SET {sets}, updated_at = ? WHERE capture_id = ?", [*changed.values(), t, capture_id])
    conn.commit()
    item = get(conn, capture_id)
    if origin == "hub" or origin == "telegram":       # changes that came FROM a mirror aren't echoed back to it
        try:
            from src.feedback import outbox
            outbox.enqueue_item(conn, item, "revised", now=now)
        except Exception:
            pass
    return item


def link(conn, capture_id: str, links: dict, why: str = "linked", actor: str = "you", origin: str = "hub", now=None) -> dict:
    """Attach (or correct) links later - the usual path for a note captured unlinked during downtime."""
    bad = set(links) - set(LINKS)
    if bad:
        raise FeedbackError(f"unknown link {', '.join(sorted(bad))}")
    return revise(conn, capture_id, links, why, actor=actor, origin=origin, now=now)


def correct(conn, capture_id: str, text: str, why: str, actor: str = "you", now=None) -> dict:
    """A versioned correction of the note. The raw note in fb_items never changes; each correction is a revision
    (field 'note', version n) and current_note() shows the latest. Corrections need a reason."""
    ensure(conn)
    item = get(conn, capture_id)
    if not item:
        raise FeedbackError("no such feedback")
    text = (text or "").strip()[:4000]
    if not text or len((why or "").strip()) < 5:
        raise FeedbackError("a correction needs the new text and a reason")
    ver = int(item.get("note_version") or 0) + 1
    t = _now(now)
    conn.execute("INSERT INTO fb_revisions (capture_id, at, actor, origin, field, old, new, why) VALUES (?, ?, ?, 'hub', ?, ?, ?, ?)",
                 (capture_id, t, actor, f"note@v{ver}", current_note(conn, item), text, why.strip()[:500]))
    conn.execute("UPDATE fb_items SET note_version = ?, updated_at = ? WHERE capture_id = ?", (ver, t, capture_id))
    conn.commit()
    item = get(conn, capture_id)
    try:
        from src.feedback import outbox
        outbox.enqueue_item(conn, item, "corrected", now=now)
    except Exception:
        pass
    return item


def current_note(conn, item: dict) -> str:
    """The latest corrected text (or the raw note when it was never corrected)."""
    if not int(item.get("note_version") or 0):
        return item.get("note") or ""
    r = conn.execute("SELECT new FROM fb_revisions WHERE capture_id = ? AND field LIKE 'note@v%' ORDER BY rev_id DESC LIMIT 1",
                     (item["capture_id"],)).fetchone()
    return r[0] if r else (item.get("note") or "")


def revisions(conn, capture_id: str) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM fb_revisions WHERE capture_id = ? ORDER BY rev_id", (capture_id,))]


def items(conn, status: str | None = None, category: str | None = None, code: str | None = None, limit: int = 200) -> list[dict]:
    ensure(conn)
    q, a = "SELECT * FROM fb_items WHERE 1 = 1", []
    for col, v in (("status", status), ("category", category), ("code", code)):
        if v:
            q += f" AND {col} = ?"
            a.append(v)
    return [dict(r) for r in conn.execute(q + " ORDER BY created_at DESC LIMIT ?", a + [limit])]


def counts(conn) -> dict:
    ensure(conn)
    out = {"total": 0, "by_status": {}, "by_category": {}}
    for st, cat, n in conn.execute("SELECT status, category, COUNT(*) FROM fb_items GROUP BY status, category"):
        out["total"] += n
        out["by_status"][st] = out["by_status"].get(st, 0) + n
        out["by_category"][cat] = out["by_category"].get(cat, 0) + n
    return out


# ------------------------------------------------------------------ privacy (K05-k)
def pseudonym(value: str | None, salt: str) -> str | None:
    if not value:
        return None
    return "acct_" + hashlib.sha256(f"{salt}|{value}".encode()).hexdigest()[:10]


def export_row(item: dict, opt_in: dict | None = None) -> dict:
    """What a mirror may see. Account numbers, balances and P/L never leave unless you opt in per field; the note is
    included because it's yours and is the point of the feedback - say so in the onboarding doc."""
    opt_in = opt_in or {}
    row = {"capture_id": item["capture_id"], "created_at": item["created_at"], "origin": item["origin"],
           "category": CATEGORIES.get(item["category"], item["category"]), "severity": item["severity"],
           "rating": item.get("rating"), "note": item.get("note") or "", "target": item.get("target_kind"),
           "market": item.get("code"), "signal_id": item.get("signal_id") if opt_in.get("signal_ids", True) else None,
           "status": STATUSES.get(item["status"], item["status"]), "experiment_id": item.get("experiment_id"),
           "updated_at": item["updated_at"]}
    for k in LINKS:
        row.setdefault(k, item.get(k))
    row["note_version"] = int(item.get("note_version") or 0)
    if item.get("_current_note") is not None:
        row["note"] = item["_current_note"]
    # S6.07: never mirror secrets, broker/account identifiers or results from a reserved (held-out) window
    for k in ("note", "hypothesis", "resolution", "candidate_id", "reviewer"):
        if row.get(k):
            row[k] = scrub(row[k])
    for k in LINKS:                                    # reserved-window ids ("win-...") stay local
        if str(row.get(k) or "").startswith("win-"):
            row[k] = None
    return row


_SECRET_RX = [
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}"), "[secret removed]"),
    (re.compile(r"\b(?:xox[abp]|ghp|gho|ntn|secret)_[A-Za-z0-9_\-]{10,}", re.I), "[secret removed]"),
    (re.compile(r"\b\d{7,}:[A-Za-z0-9_\-]{20,}"), "[secret removed]"),                    # bot tokens
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "[secret removed]"),
    (re.compile(r"(?i)\b(account|acct|login|ticket|deal|order|position)\s*(?:no\.?|number|#|id)?\s*[:#]?\s*\d{5,}"),
     r"\1 [id removed]"),
    (re.compile(r"\b\d{7,}\b"), "[number removed]"),                                       # bare broker-sized ids
    (re.compile(r"(?i)\b(held[- ]?out|holdout|reserved window)\b[^.\n]*?[-+]?\d+(?:\.\d+)?\s*R\b"),
     r"\1 [held-out result removed]"),
]


def scrub(text: str) -> str:
    """Remove things a mirror must never see: API keys/tokens, account/ticket/deal numbers, held-out results."""
    out = str(text)
    for rx, rep in _SECRET_RX:
        out = rx.sub(rep, out)
    return out


def sync_version(item: dict) -> str:
    """A fingerprint of the fields a mirror can change. Used for echo protection on the way back in."""
    return hashlib.sha256(json.dumps({k: item.get(k) for k in ("status", "severity", "experiment_id", "category")
                                      + tuple(k for k in LINKS if k != "experiment_id" and item.get(k) is not None)},
                                     sort_keys=True).encode()).hexdigest()[:12]
