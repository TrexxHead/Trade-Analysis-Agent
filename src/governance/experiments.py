"""Experiment registry and holdout access log (K07-a, K07-b).

Every candidate the lab or research looks at is recorded - rejects included - with its family, a parameter hash, the
windows it was judged on, how many ideas were tried alongside it, the costs charged, how far it got and why it
stopped. That is what lets anyone later ask "how many things did Kora try before this one worked?".

The holdout log remembers every time a holdout window was looked at. A window that a family has already seen is no
longer "unseen": the next look is counted as another trial in the multiple-testing haircut and labelled as reused.

Rejected candidates are pruned after REJECT_KEEP_DAYS to keep the file small; anything that passed discovery is kept.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

REJECT_KEEP_DAYS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS exp_runs (
    run_id TEXT PRIMARY KEY, kind TEXT NOT NULL, code TEXT, tf TEXT, started_at TEXT NOT NULL, seed INTEGER,
    bars INTEGER, dataset TEXT, engine_version TEXT, costs_json TEXT, windows_json TEXT, trials INTEGER, summary_json TEXT
);
CREATE TABLE IF NOT EXISTS exp_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, at TEXT NOT NULL, family TEXT, param_hash TEXT NOT NULL,
    origin TEXT, stage TEXT NOT NULL, status TEXT NOT NULL, reasons_json TEXT, results_json TEXT, params_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_exp_c_run ON exp_candidates(run_id);
CREATE INDEX IF NOT EXISTS idx_exp_c_fam ON exp_candidates(family, at);
CREATE TRIGGER IF NOT EXISTS exp_c_immutable BEFORE UPDATE ON exp_candidates
BEGIN SELECT RAISE(ABORT, 'exp_candidates is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_holdout_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, run_id TEXT, code TEXT NOT NULL, tf TEXT NOT NULL,
    family TEXT NOT NULL, param_hash TEXT, window_from TEXT NOT NULL, window_to TEXT NOT NULL, prior_looks INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_h ON exp_holdout_log(code, tf, family);
CREATE TRIGGER IF NOT EXISTS exp_h_immutable BEFORE UPDATE ON exp_holdout_log
BEGIN SELECT RAISE(ABORT, 'exp_holdout_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exp_h_no_delete BEFORE DELETE ON exp_holdout_log
BEGIN SELECT RAISE(ABORT, 'exp_holdout_log is append-only'); END;
CREATE TABLE IF NOT EXISTS exp_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT, added_at TEXT NOT NULL, url TEXT NOT NULL, author TEXT, published TEXT,
    title TEXT, market TEXT, hypothesis TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', experiment_id TEXT,
    status_note TEXT, updated_at TEXT
);
CREATE TRIGGER IF NOT EXISTS exp_src_claim_fixed BEFORE UPDATE OF url, author, published, title, market, hypothesis, added_at
ON exp_sources BEGIN SELECT RAISE(ABORT, 'a source''s original claim is never edited'); END;
CREATE TRIGGER IF NOT EXISTS exp_src_no_delete BEFORE DELETE ON exp_sources
BEGIN SELECT RAISE(ABORT, 'exp_sources keeps every source'); END;
"""
SOURCE_STATUSES = {"new": "Not tested", "testing": "Being tested", "supported": "Held up in our tests",
                   "not_supported": "Didn't hold up", "rejected": "Not testable / not worth testing"}

STAGES = ("discovery", "robustness", "validation", "holdout", "born")
_READY: set = set()


def ensure(conn) -> None:
    try:
        k = conn.execute("PRAGMA database_list").fetchone()[2] or f"mem:{id(conn)}"
    except Exception:
        k = f"mem:{id(conn)}"
    if k in _READY and not k.startswith("mem:"):
        return
    conn.executescript(SCHEMA)
    conn.commit()
    _READY.add(k)


def param_hash(params: dict) -> str:
    clean = {k: v for k, v in (params or {}).items() if not str(k).startswith("_")}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _now(now=None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def start_run(conn, kind: str, code: str | None, tf: str | None, *, seed=None, bars=None, dataset=None, costs=None,
              windows=None, now=None) -> str:
    ensure(conn)
    from src.sim.engine import ENGINE_VERSION
    rid = f"{kind}-{code}-{tf}-" + hashlib.sha1(f"{_now(now)}|{seed}|{dataset}".encode()).hexdigest()[:8]
    conn.execute("INSERT OR IGNORE INTO exp_runs (run_id, kind, code, tf, started_at, seed, bars, dataset, engine_version, costs_json, "
                 "windows_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (rid, kind, code, tf, _now(now), seed, bars, dataset, ENGINE_VERSION, json.dumps(costs, default=str),
                  json.dumps(windows, default=str)))
    conn.commit()   # never leave a write open: a lab run lasts minutes and SQLite allows one writer at a time
    return rid


def finish_run(conn, run_id: str, trials: int, summary: dict) -> None:
    ensure(conn)
    conn.execute("UPDATE exp_runs SET trials = ?, summary_json = ? WHERE run_id = ?", (trials, json.dumps(summary, default=str), run_id))
    conn.commit()


def _brief(st: dict | None) -> dict | None:
    if not st:
        return None
    return {k: st.get(k) for k in ("n", "expectancy", "pf", "win_rate", "total_r") if k in st}


def record(conn, run_id: str, *, family, params: dict, origin: str | None, stage: str, status: str, reasons=None,
           results: dict | None = None, keep_params: bool | None = None, now=None) -> None:
    """One candidate. `stage` is the last stage it was judged at; `status` is passed / rejected / born."""
    ensure(conn)
    keep = keep_params if keep_params is not None else stage != "discovery"
    conn.execute("INSERT INTO exp_candidates (run_id, at, family, param_hash, origin, stage, status, reasons_json, results_json, "
                 "params_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (run_id, _now(now), " · ".join(str(x) for x in family) if isinstance(family, (list, tuple)) else family,
                  param_hash(params), origin, stage, status, json.dumps(reasons or []),
                  json.dumps({k: _brief(v) for k, v in (results or {}).items()}, default=str),
                  json.dumps({k: v for k, v in params.items() if not str(k).startswith("_")}, default=str) if keep else None))
    conn.commit()


def holdout_look(conn, run_id: str | None, code: str, tf: str, family, params: dict, window_from: str, window_to: str,
                 now=None) -> int:
    """Log a look at a holdout window. Returns how many times this family had ALREADY looked at an overlapping window."""
    ensure(conn)
    fam = " · ".join(str(x) for x in family) if isinstance(family, (list, tuple)) else str(family)
    prior = conn.execute("SELECT COUNT(*) FROM exp_holdout_log WHERE code = ? AND tf = ? AND family = ? "
                         "AND window_from <= ? AND window_to >= ?", (code, tf, fam, window_to, window_from)).fetchone()[0]
    conn.execute("INSERT INTO exp_holdout_log (at, run_id, code, tf, family, param_hash, window_from, window_to, prior_looks) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (_now(now), run_id, code, tf, fam, param_hash(params), window_from, window_to, prior))
    conn.commit()
    return prior


def prune(conn, now=None) -> int:
    ensure(conn)
    cut = ((now or datetime.now(timezone.utc)) - timedelta(days=REJECT_KEEP_DAYS)).isoformat()
    n = conn.execute("DELETE FROM exp_candidates WHERE stage = 'discovery' AND status = 'rejected' AND at < ?", (cut,)).rowcount
    conn.commit()
    return n


def runs(conn, limit: int = 30) -> list[dict]:
    ensure(conn)
    out = []
    for r in conn.execute("SELECT * FROM exp_runs ORDER BY started_at DESC LIMIT ?", (limit,)):
        d = dict(r)
        d["summary"] = json.loads(d.pop("summary_json") or "null") or {}
        d["windows"] = json.loads(d.pop("windows_json") or "null")
        d["costs"] = json.loads(d.pop("costs_json") or "null")
        d["funnel"] = {s: n for s, n in conn.execute(
            "SELECT stage, COUNT(*) FROM exp_candidates WHERE run_id = ? GROUP BY stage", (d["run_id"],))}
        out.append(d)
    return out


def totals(conn) -> dict:
    ensure(conn)
    r = conn.execute("SELECT COUNT(*), SUM(status = 'born'), COUNT(DISTINCT family) FROM exp_candidates").fetchone()
    h = conn.execute("SELECT COUNT(*), SUM(prior_looks > 0) FROM exp_holdout_log").fetchone()
    return {"candidates": r[0] or 0, "born": r[1] or 0, "families": r[2] or 0, "holdout_looks": h[0] or 0,
            "reused_holdout_looks": h[1] or 0}


def record_research(conn, store: dict, now=None) -> int:
    """Write a research run (kora's library + your strategies, per market) into the registry, and log each tested
    preset's out-of-sample window. A window the same preset family has already looked at is marked as reused on the row
    (row['oos_prior_looks']) - research keeps its own per-run haircut, so this is a label, not a second penalty."""
    ensure(conn)
    n = 0
    for code, d in ((store or {}).get("instruments") or {}).items():
        rows = d.get("rows") or []
        rid = start_run(conn, "research", code, None, bars=sum((d.get("bars") or {}).values()), costs={"spread": d.get("cost")},
                        windows=d.get("span"), now=now)
        for r in rows:
            st = r.get("status")
            stage = "discovery" if st in ("no_data", "rejected_is") else "holdout"
            status = "born" if r.get("promoted") else ("rejected" if st != "tested" or not r.get("promoted") else "passed")
            fam = (code, r.get("tf"), r.get("family"))
            if st == "tested" and r.get("oos_from"):
                r["oos_prior_looks"] = holdout_look(conn, rid, code, r.get("tf") or "", fam, r.get("params") or {"preset": r["preset"]},
                                                    r["oos_from"], r["oos_to"], now)
            record(conn, rid, family=fam, params=r.get("params") or {"preset": r.get("preset")}, origin="research",
                   stage=stage, status=status, reasons=[r.get("note")] if r.get("note") else [],
                   results={"in_sample": r.get("is_stats"), "out_of_sample": r.get("oos_stats")}, keep_params=True, now=now)
            n += 1
        finish_run(conn, rid, len(rows), {"tested": sum(1 for r in rows if r.get("status") == "tested"),
                                          "promoted": sum(1 for r in rows if r.get("promoted"))})
    return n


# ---- manual experiments (K11-c, K12-a): a feedback item or an outside source opens one; closing it is logged
def open_manual(conn, kind: str, ref: str, hypothesis: str, code: str | None = None, now=None) -> str:
    """Open (or return the already-open) experiment for one feedback item / source. Never changes a strategy."""
    ensure(conn)
    for r in conn.execute("SELECT run_id, windows_json, summary_json FROM exp_runs WHERE kind = ?", (kind,)):
        w = json.loads(r[1] or "null") or {}
        if w.get("ref") == ref and not (json.loads(r[2] or "null") or {}).get("closed"):
            return r[0]
    rid = "EXP-" + kind.upper()[:4] + "-" + hashlib.sha1(f"{ref}|{_now(now)}".encode()).hexdigest()[:8]
    conn.execute("INSERT INTO exp_runs (run_id, kind, code, started_at, windows_json, summary_json) VALUES (?, ?, ?, ?, ?, ?)",
                 (rid, kind, code, _now(now), json.dumps({"ref": ref, "hypothesis": hypothesis[:600]}),
                  json.dumps({"status": "open"})))
    conn.commit()
    return rid


def close_manual(conn, run_id: str, outcome: str, note: str = "", now=None) -> bool:
    """Log the closure (outcome: done / rejected / ...). Returns False if it was already closed or doesn't exist."""
    ensure(conn)
    r = conn.execute("SELECT summary_json FROM exp_runs WHERE run_id = ?", (run_id,)).fetchone()
    if not r or (json.loads(r[0] or "null") or {}).get("closed"):
        return False
    finish_run(conn, run_id, 0, {"status": "closed", "closed": _now(now), "outcome": outcome, "note": note[:400]})
    return True


def manual(conn, kind: str | None = None, limit: int = 50) -> list[dict]:
    ensure(conn)
    q = "SELECT * FROM exp_runs WHERE kind IN ('feedback', 'source')" + (" AND kind = ?" if kind else "") + " ORDER BY started_at DESC LIMIT ?"
    out = []
    for r in conn.execute(q, ((kind, limit) if kind else (limit,))):
        d = dict(r)
        d["windows"] = json.loads(d.pop("windows_json") or "null") or {}
        d["summary"] = json.loads(d.pop("summary_json") or "null") or {}
        out.append(d)
    return out


# ---- source registry (K12-a): outside trading ideas are untrusted claims until tested. Nothing here can promote,
# approve or alert; a source only ever becomes an experiment that goes through research / the lab like any idea.
def add_source(conn, url: str, hypothesis: str, author: str | None = None, published: str | None = None,
               title: str | None = None, market: str | None = None, now=None) -> int:
    ensure(conn)
    url, hypothesis = (url or "").strip(), (hypothesis or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("the source needs a web address (http or https)")
    if len(hypothesis) < 15:
        raise ValueError("write the claim as something testable, e.g. 'XAGUSD H1: RSI(2) < 10 then a close above the 5 EMA "
                         "averages > 0.2R after costs'")
    cur = conn.execute("INSERT INTO exp_sources (added_at, url, author, published, title, market, hypothesis) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (_now(now), url[:500], (author or "")[:120] or None, (published or "")[:20] or None, (title or "")[:200] or None,
                        (market or "").upper()[:20] or None, hypothesis[:1000]))
    conn.commit()
    return cur.lastrowid


def set_source_status(conn, sid: int, status: str, note: str = "", now=None) -> None:
    ensure(conn)
    if status not in SOURCE_STATUSES:
        raise ValueError(f"unknown status {status}")
    row = conn.execute("SELECT experiment_id FROM exp_sources WHERE id = ?", (sid,)).fetchone()
    if not row:
        raise ValueError("no such source")
    conn.execute("UPDATE exp_sources SET status = ?, status_note = ?, updated_at = ? WHERE id = ?", (status, note[:400], _now(now), sid))
    conn.commit()
    if row[0] and status in ("supported", "not_supported", "rejected"):
        close_manual(conn, row[0], status, note, now)


def source_experiment(conn, sid: int, now=None) -> str:
    ensure(conn)
    r = conn.execute("SELECT hypothesis, market, experiment_id FROM exp_sources WHERE id = ?", (sid,)).fetchone()
    if not r:
        raise ValueError("no such source")
    if r[2]:
        return r[2]
    rid = open_manual(conn, "source", f"src-{sid}", r[0], r[1], now)
    conn.execute("UPDATE exp_sources SET experiment_id = ?, status = 'testing', updated_at = ? WHERE id = ?", (rid, _now(now), sid))
    conn.commit()
    return rid


def sources(conn, limit: int = 100) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM exp_sources ORDER BY id DESC LIMIT ?", (limit,))]
