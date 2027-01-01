"""Who made a hypothesis, and who may challenge it (brief S1.02).

Kora leads interpretation and research; Atlas normally challenges evidence and execution assumptions. This
module records the author and contributors of each hypothesis or strategy scope (append-only) and answers who
the independent challenger is:

* Kora (or her lab) authored it  -> Atlas challenges; Atlas's review is independent.
* Atlas originated or tuned it    -> the challenge goes to Kora's deterministic review and you; Atlas's own review is
                                     recorded as NOT independent.
* both contributed                -> both are contributors and you must review it separately.
* you wrote it                    -> both agents may challenge it.
The isolated evaluator (the code that judges reserved holdout windows) is independent of every author, always.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS gov_authorship (
    entry_id TEXT PRIMARY KEY, ref TEXT NOT NULL, author TEXT NOT NULL, contributors_json TEXT NOT NULL,
    note TEXT, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gov_auth_ref ON gov_authorship(ref, at);
CREATE TRIGGER IF NOT EXISTS gov_auth_ro BEFORE UPDATE ON gov_authorship BEGIN SELECT RAISE(ABORT, 'gov_authorship is append-only'); END;
CREATE TRIGGER IF NOT EXISTS gov_auth_nd BEFORE DELETE ON gov_authorship BEGIN SELECT RAISE(ABORT, 'gov_authorship is append-only'); END;
"""
AUTHORS = ("kora", "atlas", "jowayne", "external")
EVALUATOR = "evaluator"


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


def record(conn, ref: str, author: str, contributors: list[str] | None = None, note: str = "", now=None) -> str:
    ensure(conn)
    if author not in AUTHORS:
        raise ValueError(f"author must be one of {AUTHORS}")
    contrib = sorted({c for c in (contributors or []) if c in AUTHORS} | {author})
    eid = uuid.uuid4().hex
    conn.execute("INSERT INTO gov_authorship (entry_id, ref, author, contributors_json, note, at) VALUES (?,?,?,?,?,?)",
                 (eid, ref, author, json.dumps(contrib), note[:500], (now or datetime.now(timezone.utc)).isoformat()))
    conn.commit()
    return eid


def default_for(setup: str, kora_made_ids: set | None = None) -> dict:
    """Authorship when nothing was recorded: built-in setups and research presets are Kora's; 'my:<id>' strategies are
    yours unless the lab made them."""
    s = setup.split("|", 1)[0]
    if s.startswith("my:"):
        sid = s[3:]
        if kora_made_ids and sid in kora_made_ids:
            return {"author": "kora", "contributors": ["kora"], "recorded": False}
        return {"author": "jowayne", "contributors": ["jowayne"], "recorded": False}
    return {"author": "kora", "contributors": ["kora"], "recorded": False}


def get(conn, ref: str, kora_made_ids: set | None = None) -> dict:
    ensure(conn)
    r = conn.execute("SELECT * FROM gov_authorship WHERE ref = ? ORDER BY at DESC, rowid DESC LIMIT 1", (ref,)).fetchone()
    if not r:
        return default_for(ref, kora_made_ids)
    return {"author": r["author"], "contributors": json.loads(r["contributors_json"]), "recorded": True, "at": r["at"]}


def reviewer_plan(auth: dict) -> dict:
    """Who challenges this hypothesis, and whether a separate human review is required."""
    who = set(auth.get("contributors") or [auth.get("author")])
    atlas_in, kora_in = "atlas" in who, "kora" in who
    if atlas_in and kora_in:
        return {"challenger": "jowayne", "atlas_independent": False, "kora_independent": False,
                "needs_separate_human_review": True, "evaluator": EVALUATOR,
                "why": "Kora and Atlas both helped design it: neither can be its independent reviewer."}
    if atlas_in:
        return {"challenger": "kora", "atlas_independent": False, "kora_independent": True,
                "needs_separate_human_review": False, "evaluator": EVALUATOR,
                "why": "Atlas originated or tuned it: Kora's deterministic review and you challenge it."}
    return {"challenger": "atlas", "atlas_independent": True, "kora_independent": not kora_in,
            "needs_separate_human_review": False, "evaluator": EVALUATOR,
            "why": "Kora's or your idea: Atlas challenges it."}
