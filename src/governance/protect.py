"""S4: research protection. A test is only a test if it was declared before it ran, and the data it used was unseen.

Two identifiers:
* FINGERPRINT (`fp-…`) covers what the strategy IS: canonical rules, parameters, feature definitions, timing,
  horizon, instrument scope, risk and execution assumptions, and relevant code versions. Names, notes, colours and
  ids are left out, so renaming a strategy never resets its trial count. Editing a rule gives a new fingerprint linked
  to its parent (`exp_strategies.parent_fp`), with separate evidence.
* RUN ID (`run-…`) = fingerprint + dataset manifest + evaluation window + environment + seed. New observations add
  runs to a frozen strategy.

Before a formal test (a reserved-window evaluation, or a forward record put forward for qualification) the hypothesis
must be preregistered (`register`). The record covers:
* the hypothesis, baseline and economic rationale;
* the family and parent;
* the test budget, primary metric and minimum meaningful effect;
* eligible regimes and risk constraints;
* the sample design and stopping rule;
* review dates and failure criteria.

A failed hypothesis, or a near copy of one, can be reopened only with documented new evidence or a named change.
Every trial is kept, including failed, abandoned and interrupted ones.

Reserved final windows are declared before discovery, and only the evaluator identity can open them:
* Each access is reserved and logged atomically. An interrupted attempt stays in the log.
* The same job can be recovered, with an audit row, and recovery does not reveal results.
* Once a window has been inspected by anyone, it is development history for every later strategy. A new hash can't
  make it fresh.
* `exclude_reserved` removes reserved windows from research, agents, dashboards and exports. Its isolation limits are
  stated in `isolation_limits()`.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS exp_strategies (
    fp TEXT PRIMARY KEY, parent_fp TEXT, spec_json TEXT NOT NULL, frozen_at TEXT NOT NULL, created_by TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS exp_strat_ro BEFORE UPDATE ON exp_strategies BEGIN SELECT RAISE(ABORT, 'a frozen strategy never changes: edit = new version'); END;
CREATE TRIGGER IF NOT EXISTS exp_strat_nd BEFORE DELETE ON exp_strategies BEGIN SELECT RAISE(ABORT, 'exp_strategies is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_names (fp TEXT NOT NULL, name TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (fp, name));
CREATE TABLE IF NOT EXISTS exp_prereg (
    prereg_id TEXT PRIMARY KEY, fp TEXT NOT NULL, fields_json TEXT NOT NULL, reopen_json TEXT, author TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS exp_prereg_ro BEFORE UPDATE ON exp_prereg BEGIN SELECT RAISE(ABORT, 'a preregistration is frozen'); END;
CREATE TRIGGER IF NOT EXISTS exp_prereg_nd BEFORE DELETE ON exp_prereg BEGIN SELECT RAISE(ABORT, 'exp_prereg is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_trials (
    trial_id TEXT PRIMARY KEY, fp TEXT NOT NULL, prereg_id TEXT, run_id TEXT, status TEXT NOT NULL, note TEXT,
    features_json TEXT, variant_of TEXT, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_trials_fp ON exp_trials(fp);
CREATE TRIGGER IF NOT EXISTS exp_trials_ro BEFORE UPDATE ON exp_trials BEGIN SELECT RAISE(ABORT, 'exp_trials is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exp_trials_nd BEFORE DELETE ON exp_trials BEGIN SELECT RAISE(ABORT, 'exp_trials is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_reserved (
    window_id TEXT PRIMARY KEY, code TEXT NOT NULL, tf TEXT, start TEXT NOT NULL, end TEXT NOT NULL, cohort_hash TEXT,
    purpose TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL, prospective INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS exp_res_ro BEFORE UPDATE ON exp_reserved BEGIN SELECT RAISE(ABORT, 'exp_reserved is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exp_res_nd BEFORE DELETE ON exp_reserved BEGIN SELECT RAISE(ABORT, 'exp_reserved is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_reserved_access (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL, window_id TEXT NOT NULL, evaluator TEXT NOT NULL,
    fp TEXT NOT NULL, run_id TEXT, prereg_id TEXT, attempt INTEGER NOT NULL, state TEXT NOT NULL, fresh INTEGER NOT NULL,
    note TEXT, result_hash TEXT, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_ra ON exp_reserved_access(window_id, fp);
CREATE TRIGGER IF NOT EXISTS exp_ra_ro BEFORE UPDATE ON exp_reserved_access BEGIN SELECT RAISE(ABORT, 'exp_reserved_access is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exp_ra_nd BEFORE DELETE ON exp_reserved_access BEGIN SELECT RAISE(ABORT, 'exp_reserved_access is append-only'); END;
"""

COSMETIC = {"name", "title", "label", "notes", "note", "description", "id", "color", "colour", "created_at",
            "updated_at", "author", "emoji", "icon", "tags"}
UNORDERED = {"conditions", "filters", "all", "any", "entry", "exit_rules", "features", "instruments", "regimes", "sessions"}
FINGERPRINT_PARTS = ("rules", "params", "features", "timing", "horizon", "scope", "risk", "execution", "code_versions")
PREREG_FIELDS = ("hypothesis", "baseline", "rationale", "family", "budget", "metric", "min_effect", "regimes", "risk",
                 "design", "stopping", "review_date", "failure_criteria")
TRIAL_STATES = ("started", "completed", "failed", "abandoned", "interrupted")
REOPEN_KINDS = ("new_evidence", "named_change")
NEAR_DUP = 0.85
EVALUATORS = ("evaluator",)                 # the only identity that may open a reserved window
NOT_EVALUATORS = ("kora", "atlas", "lab", "research", "dashboard", "export", "chat", "telegram", "sheets", "notion")


class ProtectionError(Exception):
    """A research-protection rule refused the action. The message says which rule and what would satisfy it."""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _now(now=None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


# ------------------------------------------------------------------ fingerprints and runs
def canonical(obj, key: str | None = None):
    """Cosmetic keys dropped, dict keys sorted, unordered lists sorted, floats rounded to 10 significant digits."""
    if isinstance(obj, dict):
        return {k: canonical(v, k) for k, v in sorted(obj.items()) if k not in COSMETIC}
    if isinstance(obj, (list, tuple)):
        items = [canonical(v) for v in obj]
        if key in UNORDERED:
            items = sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
        return items
    if isinstance(obj, float):
        return float(f"{obj:.10g}")
    if isinstance(obj, str):
        return obj.strip()
    return obj


def fingerprint(spec: dict) -> str:
    body = {k: canonical(spec.get(k), k) for k in FINGERPRINT_PARTS if spec.get(k) is not None}
    if not body:
        raise ProtectionError("a fingerprint needs at least the rules or parameters")
    return "fp-" + hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def run_id(fp: str, manifest: dict | str, window: tuple | list | str, env: str, seed) -> str:
    """The run = the frozen strategy + exactly what it was run on."""
    m = manifest if isinstance(manifest, str) else json.dumps(manifest, sort_keys=True, default=str)
    return "run-" + hashlib.sha256(f"{fp}|{m}|{json.dumps(window, default=str)}|{env}|{seed}".encode()).hexdigest()[:16]


def freeze(conn, spec: dict, name: str | None = None, parent_fp: str | None = None, by: str = "kora", now=None) -> str:
    """Freeze a strategy definition. The same definition (whatever its name) always gives the same fingerprint; a
    different definition is a new linked version and never inherits evidence."""
    ensure(conn)
    fp = fingerprint(spec)
    conn.execute("INSERT OR IGNORE INTO exp_strategies (fp, parent_fp, spec_json, frozen_at, created_by) VALUES (?,?,?,?,?)",
                 (fp, parent_fp if parent_fp != fp else None,
                  json.dumps({k: canonical(spec.get(k), k) for k in FINGERPRINT_PARTS if spec.get(k) is not None},
                             sort_keys=True, default=str), _now(now), by))
    if name:
        conn.execute("INSERT OR IGNORE INTO exp_names (fp, name, at) VALUES (?,?,?)", (fp, name.strip(), _now(now)))
    conn.commit()
    return fp


def strategy(conn, fp: str) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM exp_strategies WHERE fp = ?", (fp,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["spec"] = json.loads(d.pop("spec_json"))
    d["names"] = [x[0] for x in conn.execute("SELECT name FROM exp_names WHERE fp = ? ORDER BY at", (fp,))]
    return d


def lineage(conn, fp: str) -> set:
    """Every version linked to this one (parents and children, transitively)."""
    ensure(conn)
    edges = [(r[0], r[1]) for r in conn.execute("SELECT fp, parent_fp FROM exp_strategies WHERE parent_fp IS NOT NULL")]
    seen, todo = {fp}, [fp]
    while todo:
        x = todo.pop()
        for a, b in edges:
            for y in ((b,) if a == x else (a,) if b == x else ()):
                if y not in seen:
                    seen.add(y)
                    todo.append(y)
    return seen


# ------------------------------------------------------------------ trials
def record_trial(conn, fp: str, status: str, run: str | None = None, note: str = "", features=None,
                 variant_of: str | None = None, prereg_id: str | None = None, now=None) -> str:
    ensure(conn)
    if status not in TRIAL_STATES:
        raise ValueError(status)
    tid = "trial-" + uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO exp_trials (trial_id, fp, prereg_id, run_id, status, note, features_json, variant_of, at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (tid, fp, prereg_id, run, status, (note or "")[:1000],
                                                json.dumps(features, default=str) if features is not None else None,
                                                variant_of, _now(now)))
    conn.commit()
    return tid


def trials(conn, fp: str | None = None, lineage_wide: bool = True) -> list[dict]:
    ensure(conn)
    if fp is None:
        return [dict(r) for r in conn.execute("SELECT * FROM exp_trials ORDER BY at, rowid")]
    fps = sorted(lineage(conn, fp)) if lineage_wide else [fp]
    return [dict(r) for r in conn.execute(f"SELECT * FROM exp_trials WHERE fp IN ({','.join('?' * len(fps))}) ORDER BY at, rowid", fps)]


def trial_count(conn, fp: str) -> int:
    """Trials across the whole lineage: renaming or re-saving can't reset it."""
    return len([t for t in trials(conn, fp) if t["status"] != "started"])


def failed(conn, fp: str) -> bool:
    return any(t["status"] in ("failed", "abandoned") for t in trials(conn, fp, lineage_wide=False))


# ------------------------------------------------------------------ duplicates
def _flat(obj, path="") -> dict:
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flat(v, f"{path}.{k}" if path else k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(_flat(v, f"{path}[{i}]"))
    else:
        out[path] = obj
    return out


def similarity(a: dict, b: dict) -> float:
    """Share of canonical fields that match; numbers count as matching within 10%."""
    fa = _flat({k: canonical(a.get(k), k) for k in FINGERPRINT_PARTS if a.get(k) is not None})
    fb = _flat({k: canonical(b.get(k), k) for k in FINGERPRINT_PARTS if b.get(k) is not None})
    keys = set(fa) | set(fb)
    if not keys:
        return 0.0
    hit = 0
    for k in keys:
        x, y = fa.get(k), fb.get(k)
        if x == y:
            hit += 1
        elif isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
            if abs(x - y) <= 0.10 * max(abs(x), abs(y), 1e-12):
                hit += 1
    return hit / len(keys)


def find_duplicates(conn, spec: dict) -> dict:
    ensure(conn)
    fp = fingerprint(spec)
    identical = [fp] if strategy(conn, fp) else []
    near = []
    for r in conn.execute("SELECT fp, spec_json FROM exp_strategies WHERE fp != ?", (fp,)):
        s = similarity(spec, json.loads(r["spec_json"]))
        if s >= NEAR_DUP:
            near.append({"fp": r["fp"], "similarity": round(s, 3), "failed": failed(conn, r["fp"])})
    return {"fp": fp, "identical": identical, "near": sorted(near, key=lambda x: -x["similarity"])}


# ------------------------------------------------------------------ preregistration
def register(conn, spec: dict, fields: dict, author: str, name: str | None = None, parent_fp: str | None = None,
             reopen: dict | None = None, now=None) -> dict:
    """Freeze the strategy and preregister its test. Refuses missing fields, and refuses to reopen a failed
    hypothesis (or a near copy of one) without {"kind": "new_evidence" | "named_change", "detail": "..."}."""
    ensure(conn)
    missing = [f for f in PREREG_FIELDS if fields.get(f) in (None, "", [], {})]
    if missing:
        raise ProtectionError("preregistration is missing: " + ", ".join(missing))
    dup = find_duplicates(conn, spec)
    blockers = []
    if dup["identical"] and failed(conn, dup["fp"]):
        blockers.append(f"identical to {dup['fp']}, which failed")
    blockers += [f"{n['similarity']:.0%} similar to {n['fp']}, which failed" for n in dup["near"] if n["failed"]]
    if blockers:
        ok = reopen and reopen.get("kind") in REOPEN_KINDS and len(str(reopen.get("detail") or "").strip()) >= 15
        if not ok:
            raise ProtectionError("reopening needs documented new evidence or a named change: " + "; ".join(blockers))
    fp = freeze(conn, spec, name, parent_fp, author, now)
    pid = "prereg-" + uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO exp_prereg (prereg_id, fp, fields_json, reopen_json, author, created_at) VALUES (?,?,?,?,?,?)",
                 (pid, fp, json.dumps(fields, sort_keys=True, default=str), json.dumps(reopen) if reopen else None, author,
                  _now(now)))
    conn.commit()
    return {"prereg_id": pid, "fp": fp, "near_duplicates": dup["near"], "reopened": bool(blockers)}


def prereg(conn, fp: str) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM exp_prereg WHERE fp = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (fp,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["fields"] = json.loads(d.pop("fields_json"))
    return d


def require_prereg(conn, fp: str) -> dict:
    p = prereg(conn, fp)
    if p is None:
        raise ProtectionError(f"{fp} has no preregistration: declare the hypothesis, metric, budget and stopping rule first")
    return p


def abandoned(conn, now=None) -> list[dict]:
    """Preregistered tests past their review date with no completed or failed trial: they count as abandoned trials
    until someone records the outcome."""
    ensure(conn)
    t = now or datetime.now(timezone.utc)
    out = []
    for r in conn.execute("SELECT * FROM exp_prereg"):
        f = json.loads(r["fields_json"])
        try:
            due = datetime.fromisoformat(str(f.get("review_date")))
            due = due if due.tzinfo else due.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        done = conn.execute("SELECT 1 FROM exp_trials WHERE prereg_id = ? AND status IN ('completed','failed','abandoned')",
                            (r["prereg_id"],)).fetchone()
        if due < t and not done:
            out.append({"prereg_id": r["prereg_id"], "fp": r["fp"], "review_date": f.get("review_date")})
    return out


# ------------------------------------------------------------------ reserved windows
def reserve(conn, code: str, tf: str | None, start: str, end: str, purpose: str, cohort: dict | list | None = None,
            by: str = "user", prospective: bool = False, now=None) -> str:
    """Reserve a final window (before discovery). The release cohort (what will be evaluated) can be committed here."""
    ensure(conn)
    if by not in ("user", "evaluator"):
        raise ProtectionError("only you (or the evaluator) can reserve a final window")
    wid = "win-" + uuid.uuid4().hex[:10]
    conn.execute("INSERT INTO exp_reserved (window_id, code, tf, start, end, cohort_hash, purpose, created_by, created_at, "
                 "prospective) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (wid, code, tf, start, end, hashlib.sha256(json.dumps(cohort, sort_keys=True, default=str).encode()).hexdigest()[:16]
                  if cohort is not None else None, purpose, by, _now(now), int(prospective)))
    conn.commit()
    return wid


def prospective_window(conn, code: str, tf: str | None, days: int = 90, purpose: str = "prior access unknown", now=None) -> str:
    """When prior access to history is unknown, the only clean data is data that doesn't exist yet."""
    t = now or datetime.now(timezone.utc)
    return reserve(conn, code, tf, t.isoformat(), (t + timedelta(days=days)).isoformat(), purpose, by="user",
                   prospective=True, now=now)


def windows(conn, code: str | None = None) -> list[dict]:
    ensure(conn)
    q, p = "SELECT * FROM exp_reserved", []
    if code:
        q, p = q + " WHERE code = ?", [code]
    return [dict(r) for r in conn.execute(q + " ORDER BY start", p)]


def overlaps(conn, window_id: str) -> list[dict]:
    """Other reserved windows that share actual observations with this one (same market, any timeframe or source)."""
    w = next((x for x in windows(conn) if x["window_id"] == window_id), None)
    if w is None:
        return []
    return [x for x in windows(conn, w["code"]) if x["window_id"] != window_id and x["start"] < w["end"] and x["end"] > w["start"]]


def inspected(conn, window_id: str, ids: list | None = None) -> bool:
    """True once ANY access was started (completed or not): from then on the window, and every window sharing its
    observations, is development history. Pass `ids` to run inside an open transaction (no schema calls)."""
    if ids is None:
        ensure(conn)
        ids = [window_id] + [x["window_id"] for x in overlaps(conn, window_id)]
    return conn.execute(f"SELECT 1 FROM exp_reserved_access WHERE window_id IN ({','.join('?' * len(ids))}) "
                        "LIMIT 1", ids).fetchone() is not None


def access(conn, window_id: str, evaluator: str, fp: str, run: str | None = None, now=None) -> dict:
    """Atomically reserve and log one access. Returns {token, attempt, fresh, reason}. fresh is False when anyone
    already inspected the window (or an overlapping one), when the window was reserved after this strategy was
    frozen, or when this strategy looked before."""
    ensure(conn)
    if evaluator in NOT_EVALUATORS or evaluator not in EVALUATORS:
        raise ProtectionError(f"'{evaluator}' can't open a reserved window: only the separate evaluator identity can")
    pre = require_prereg(conn, fp)
    st = strategy(conn, fp)
    w = next((x for x in windows(conn) if x["window_id"] == window_id), None)
    if w is None:
        raise ProtectionError(f"no reserved window {window_id}")
    token = "acc-" + uuid.uuid4().hex[:12]
    ids = [window_id] + [x["window_id"] for x in overlaps(conn, window_id)]   # windows are append-only: safe to read first
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")       # nothing below may call executescript (it would commit and end the lock)
    try:
        prior = inspected(conn, window_id, ids)
        attempt = 1 + conn.execute("SELECT COUNT(*) FROM exp_reserved_access WHERE window_id = ? AND fp = ? AND state = 'started'",
                                   (window_id, fp)).fetchone()[0]
        reasons = []
        if prior:
            reasons.append("already inspected: development history now")
        if st and w["created_at"] > st["frozen_at"] and not w["prospective"]:
            reasons.append("reserved after this strategy was frozen")
        fresh = not reasons
        conn.execute("INSERT INTO exp_reserved_access (token, window_id, evaluator, fp, run_id, prereg_id, attempt, state, fresh, "
                     "note, at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (token, window_id, evaluator, fp, run, pre["prereg_id"], attempt, "started", int(fresh), "; ".join(reasons),
                      _now(now)))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"token": token, "attempt": attempt, "fresh": fresh, "reason": "; ".join(reasons) or "unseen"}


def _rows(conn, token: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM exp_reserved_access WHERE token = ? ORDER BY id", (token,))]


def complete(conn, token: str, result: dict, now=None) -> str:
    """Close an access with a hash of its result (the result itself lives with the evaluator, not here)."""
    rows = _rows(conn, token)
    if not rows:
        raise ProtectionError(f"unknown access {token}")
    if any(r["state"] == "completed" for r in rows):
        raise ProtectionError("this access already completed: a second look is a new, logged access")
    first = rows[0]
    h = hashlib.sha256(json.dumps(result, sort_keys=True, default=str).encode()).hexdigest()[:16]
    conn.execute("INSERT INTO exp_reserved_access (token, window_id, evaluator, fp, run_id, prereg_id, attempt, state, fresh, "
                 "note, result_hash, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (token, first["window_id"], first["evaluator"], first["fp"], first["run_id"], first["prereg_id"],
                  first["attempt"], "completed", first["fresh"], first["note"], h, _now(now)))
    conn.commit()
    return h


def recover(conn, token: str, actor: str, reason: str, now=None) -> dict:
    """Audited recovery of an interrupted job: the same job may finish once. Nothing about results is returned."""
    if actor != "user" or len((reason or "").strip()) < 10:
        raise ProtectionError("recovery needs you, with a reason of at least 10 characters")
    rows = _rows(conn, token)
    if not rows:
        raise ProtectionError(f"unknown access {token}")
    if any(r["state"] in ("completed", "recovered") for r in rows):
        raise ProtectionError("this access already completed or was already recovered")
    first = rows[0]
    conn.execute("INSERT INTO exp_reserved_access (token, window_id, evaluator, fp, run_id, prereg_id, attempt, state, fresh, "
                 "note, at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (token, first["window_id"], first["evaluator"], first["fp"], first["run_id"], first["prereg_id"],
                  first["attempt"], "recovered", first["fresh"], f"recovered by you: {reason.strip()}", _now(now)))
    conn.commit()
    return {"token": token, "may_complete": True}


def access_log(conn, window_id: str | None = None) -> list[dict]:
    ensure(conn)
    q, p = "SELECT * FROM exp_reserved_access", []
    if window_id:
        q, p = q + " WHERE window_id = ?", [window_id]
    rows = [dict(r) for r in conn.execute(q + " ORDER BY id", p)]
    closed = {r["token"] for r in rows if r["state"] in ("completed",)}
    for r in rows:
        r["interrupted"] = r["state"] == "started" and r["token"] not in closed
    return rows


def exclude_reserved(conn, code: str, candles: list[dict], tf: str | None = None) -> list[dict]:
    """Ordinary research, agents, dashboards and exports never see reserved observations (any timeframe of that market)."""
    try:
        ws = windows(conn, code)
    except sqlite3.Error:
        return candles
    if not ws:
        return candles
    return [c for c in candles if not any(w["start"] <= c["time"] < w["end"] for w in ws)]


def guarded(conn, history_fn):
    """Wrap a history_fn(meta, tf, bars) so ordinary research jobs never receive reserved observations."""
    def fn(meta, tf, bars):
        return exclude_reserved(conn, meta["code"], history_fn(meta, tf, bars) or [], tf)
    return fn


def isolation_limits() -> list[str]:
    return [
        "Reserved windows live in the same SQLite file as everything else: the protection is enforced in code, not by a "
        "separate data store, so anyone with the database file and a SQL tool can read the candles.",
        "Candles fetched straight from MT5 or Deriv by a script that bypasses exclude_reserved() are not filtered.",
        "Results computed before a window was reserved can't be un-seen: that history stays development data.",
    ]


# ------------------------------------------------------------------ S7.03: what the Research page shows
def candidates_view(conn, now=None, limit: int = 30) -> list[dict]:
    """Every frozen, preregistered candidate: its test plan, evidence history (trials), failed checks, next review and
    prior similar failures. Sample and uncertainty come from the trial's own figures when it recorded them; there is
    no single confidence percentage here."""
    ensure(conn)
    t = (now or datetime.now(timezone.utc)).isoformat()
    latest = {}
    for r in conn.execute("SELECT * FROM exp_prereg ORDER BY created_at, rowid"):
        latest[r["fp"]] = dict(r)
    out = []
    for fp, pre in sorted(latest.items(), key=lambda kv: kv[1]["created_at"], reverse=True)[:limit]:
        st = strategy(conn, fp) or {}
        fields = json.loads(pre.get("fields_json") or "{}")
        names = [r[0] for r in conn.execute("SELECT name FROM exp_names WHERE fp = ? ORDER BY at", (fp,))]
        hist = []
        for tr in trials(conn, fp, lineage_wide=False):
            feat = json.loads(tr.get("features_json") or "null") or {}
            hist.append({"at": tr["at"], "status": tr["status"], "note": tr.get("note") or "",
                         "n": feat.get("n"), "mean": feat.get("mean"), "lo": feat.get("lo"), "hi": feat.get("hi")})
        failed_checks = [h for h in hist if h["status"] in ("failed", "abandoned")]
        spec = st.get("spec") or {}
        prior = [d for d in (find_duplicates(conn, spec).get("near") if spec else []) if d["failed"]][:3]
        review = fields.get("review_date")
        out.append({"fp": fp, "name": names[-1] if names else fp[:10], "frozen_at": st.get("frozen_at"),
                    "author": pre.get("author"), "hypothesis": fields.get("hypothesis"), "metric": fields.get("metric"),
                    "min_effect": fields.get("min_effect"), "failure_criteria": fields.get("failure_criteria"),
                    "stopping": fields.get("stopping"), "review_date": review,
                    "review_due": bool(review and str(review) <= t), "history": hist[-8:], "trials": len(hist),
                    "failed_checks": failed_checks[-3:], "prior_failures": prior,
                    "state": "failed" if failed_checks else ("tested" if hist else "waiting for its first test")})
    return out
