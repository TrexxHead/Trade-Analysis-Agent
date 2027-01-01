"""Is Atlas worth it? (Step 6) - measured on cases a person adjudicated blind, not on agreement or on P/L.

* S6.01  Kora's view is logged before Atlas is asked anything (orchestrator; `kora_logged_at` < `atlas_done_at`).
* S6.02  A preselected random sample of REJECTED setups is reviewed too, so Atlas is measured on what Kora turned
         down and not only on what reached you. Selection is a keyed hash of the signal id: decided once, before any
         review, reproducible, and the inclusion probability is stored for weighting.
* S6.03  Blinded adjudication: the adjudicator sees "Reviewer A / Reviewer B" in a per-case shuffled order, with names,
         models and wording that gives the author away removed, and never the outcome. Each finding gets one error
         class. Knowing the outcome is recorded; outcomes are never used as proof that a review was right.
* S6.04  Metrics: material errors caught per case, false objections, missed critical issues, unresolved share,
         eligibility changes, coverage, latency and cost - with paired, selection-weighted uncertainty.
* S6.05  Routing-narrowing proposals (a person decides). Agreement between the agents is never a quality signal and
         never raises a decision, a score or a confidence.
* S6.09  Cause classification for every reviewed outcome.
* S6.10  Retraining gate: recurring failure, simpler baseline, independent evaluation plan, benefit after costs,
         rollback criteria. A loss on its own is never a reason to retrain.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import re
import secrets
import statistics
import uuid
from datetime import datetime, timezone

from src.governance import policy as P

ERROR_CLASSES = {
    "factual_error": "Factual error (a number, level or fact that the data contradicts)",
    "missing_evidence": "Missing evidence (a claim with nothing behind it, or a needed check not done)",
    "timing": "Timing (late, early, expired or not-yet-confirmed entry)",
    "valid_disagreement": "Valid disagreement (both readings are defensible)",
    "unsupported_objection": "Unsupported objection (an objection the data does not support)",
}
MATERIAL_CLASSES = ("factual_error", "missing_evidence", "timing")
CAUSES = {
    "data_problem": "Data problem (feed gap, fallback source, bad candles)",
    "ordinary_variability": "Ordinary variability (a normal loss for this setup)",
    "changed_conditions": "Changed market conditions (regime moved after the decision)",
    "cost_mismatch": "Cost mismatch (real costs differed from what was assumed)",
    "user_deviation": "You deviated from the plan (entry, stop or size)",
    "unresolved": "Unresolved (nothing in the evidence explains it)",
}
DEFAULT_REJECT_RATE = 0.10
MIN_ADJUDICATED = 20          # below this the metrics say "not enough data"
MIN_SEGMENT = 10              # a routing proposal needs at least this many adjudicated cases in the segment
BOOT = 2000

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_selection (
    signal_id TEXT PRIMARY KEY, at TEXT NOT NULL, code TEXT, decision_status TEXT, stratum TEXT NOT NULL,
    p REAL NOT NULL, u REAL NOT NULL, selected INTEGER NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0, note TEXT
);
CREATE TRIGGER IF NOT EXISTS agent_sel_nd BEFORE DELETE ON agent_selection BEGIN SELECT RAISE(ABORT, 'agent_selection is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_sel_ro BEFORE UPDATE ON agent_selection
WHEN NEW.p IS NOT OLD.p OR NEW.u IS NOT OLD.u OR NEW.selected IS NOT OLD.selected OR NEW.stratum IS NOT OLD.stratum
  OR NEW.at IS NOT OLD.at OR NEW.signal_id IS NOT OLD.signal_id
BEGIN SELECT RAISE(ABORT, 'agent_selection: the preselection is fixed once made'); END;
CREATE TABLE IF NOT EXISTS agent_adjudications (
    adj_id TEXT PRIMARY KEY, at TEXT NOT NULL, review_id TEXT NOT NULL, adjudicator TEXT NOT NULL, order_key TEXT NOT NULL,
    saw_outcome INTEGER NOT NULL, unresolved INTEGER NOT NULL, findings_json TEXT NOT NULL, note TEXT
);
CREATE INDEX IF NOT EXISTS agent_adj_review ON agent_adjudications (review_id, at);
CREATE TRIGGER IF NOT EXISTS agent_adj_ro BEFORE UPDATE ON agent_adjudications BEGIN SELECT RAISE(ABORT, 'agent_adjudications is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_adj_nd BEFORE DELETE ON agent_adjudications BEGIN SELECT RAISE(ABORT, 'agent_adjudications is append-only'); END;
CREATE TABLE IF NOT EXISTS agent_causes (
    cause_id TEXT PRIMARY KEY, at TEXT NOT NULL, signal_id TEXT NOT NULL, review_id TEXT, cause TEXT NOT NULL,
    supporting_json TEXT NOT NULL, evidence_json TEXT NOT NULL, classifier TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_causes_sig ON agent_causes (signal_id);
CREATE TRIGGER IF NOT EXISTS agent_causes_ro BEFORE UPDATE ON agent_causes BEGIN SELECT RAISE(ABORT, 'agent_causes is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_causes_nd BEFORE DELETE ON agent_causes BEGIN SELECT RAISE(ABORT, 'agent_causes is append-only'); END;
CREATE TABLE IF NOT EXISTS agent_routing_proposals (
    prop_id TEXT PRIMARY KEY, at TEXT NOT NULL, segment_by TEXT NOT NULL, segment TEXT NOT NULL, action TEXT NOT NULL,
    stats_json TEXT NOT NULL, status TEXT NOT NULL, decided_by TEXT, reason TEXT, supersedes TEXT
);
CREATE TRIGGER IF NOT EXISTS agent_rp_ro BEFORE UPDATE ON agent_routing_proposals BEGIN SELECT RAISE(ABORT, 'agent_routing_proposals is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_rp_nd BEFORE DELETE ON agent_routing_proposals BEGIN SELECT RAISE(ABORT, 'agent_routing_proposals is append-only'); END;
CREATE TABLE IF NOT EXISTS retrain_requests (
    req_id TEXT PRIMARY KEY, at TEXT NOT NULL, model TEXT NOT NULL, trigger TEXT NOT NULL, allowed INTEGER NOT NULL,
    checks_json TEXT NOT NULL, request_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS retrain_req_ro BEFORE UPDATE ON retrain_requests BEGIN SELECT RAISE(ABORT, 'retrain_requests is append-only'); END;
CREATE TRIGGER IF NOT EXISTS retrain_req_nd BEFORE DELETE ON retrain_requests BEGIN SELECT RAISE(ABORT, 'retrain_requests is append-only'); END;
"""
_READY: set = set()


class EvaluationError(ValueError):
    pass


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


def _now(now=None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def _salt(conn) -> str:
    from src.store.db import kv_get, kv_set
    s = kv_get(conn, "atlas_sample_salt")
    if not s:
        s = secrets.token_hex(16)
        kv_set(conn, "atlas_sample_salt", s)
    return s


def _u(salt: str, key: str) -> float:
    h = hmac.new(salt.encode(), key.encode(), hashlib.sha256).hexdigest()
    return int(h[:13], 16) / float(16 ** 13)


# ---------------------------------------------------------------- S6.02 preselected random sample of rejects
def preselect(conn, rep_code: str, decision: dict, rate: float = DEFAULT_REJECT_RATE, now=None) -> dict | None:
    """Decide ONCE, before any review, whether this signal is in the random sample. Eligible setups are always
    reviewed (p = 1). Everything Kora turned down (watch, blocked, not eligible) is a reject; a reject is in the sample
    when a keyed hash of its signal id falls under `rate`. Markets that are closed, expired or have no data are not in
    the population. Returns the stored row (the first decision wins; a later rate change doesn't re-roll it)."""
    ensure(conn)
    sid = decision.get("signal_id")
    if not sid:
        return None
    have = conn.execute("SELECT * FROM agent_selection WHERE signal_id = ?", (sid,)).fetchone()
    if have:
        return dict(have)
    status = decision.get("status")
    if status in (P.DATA_UNAVAILABLE, P.EXPIRED, P.INVALIDATED):
        return None
    if {r.get("code") for r in decision.get("reasons") or []} & {"MARKET_CLOSED", "KILL_SWITCH", "DATA_SIMULATED"}:
        return None
    if status == P.ELIGIBLE_FOR_REVIEW:
        stratum, p, u = "eligible", 1.0, 0.0
    else:
        stratum, p = "reject", max(0.0, min(1.0, float(rate)))
        u = _u(_salt(conn), sid)
    sel = 1 if (stratum == "eligible" or u < p) else 0
    conn.execute("INSERT OR IGNORE INTO agent_selection (signal_id, at, code, decision_status, stratum, p, u, selected) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (sid, _now(now), rep_code, status, stratum, p, u, sel))
    conn.commit()
    return dict(conn.execute("SELECT * FROM agent_selection WHERE signal_id = ?", (sid,)).fetchone())


def mark_reviewed(conn, signal_id: str, note: str | None = None) -> None:
    ensure(conn)
    conn.execute("UPDATE agent_selection SET reviewed = 1, note = COALESCE(?, note) WHERE signal_id = ?", (note, signal_id))
    conn.commit()


def mark_skipped(conn, signal_id: str, why: str) -> None:
    """A selected case that wasn't reviewed (daily cap, Atlas down). Kept, so coverage of the sample is honest."""
    ensure(conn)
    conn.execute("UPDATE agent_selection SET note = ? WHERE signal_id = ? AND reviewed = 0", (why[:200], signal_id))
    conn.commit()


def sample_coverage(conn) -> dict:
    ensure(conn)
    out = {}
    for stratum, n, sel, rev in conn.execute("SELECT stratum, COUNT(*), SUM(selected), SUM(CASE WHEN selected = 1 AND reviewed = 1 "
                                             "THEN 1 ELSE 0 END) FROM agent_selection GROUP BY stratum"):
        out[stratum] = {"population": n, "selected": sel or 0, "reviewed": rev or 0,
                        "coverage": round((rev or 0) / sel, 3) if sel else None}
    return out


# ---------------------------------------------------------------- S6.03 blinded adjudication
_IDENTITY_KEYS = {"agent", "source", "provider", "model", "prompt_version", "phase", "run_id", "assessment_id", "role",
                  "changes", "independent", "reviewer"}
_IDENTITY_WORDS = re.compile(r"(?i)\b(kora'?s?|atlas'?s?|openai|gpt[-\w.]*|claude|anthropic|engine|deterministic|"
                             r"the policy|my first read|your first read|first read)\b")


_POLICY_TEXT = None


def _policy_rx():
    """The policy's own labels and reason messages appear only in Kora's write-up, so they would give her away."""
    global _POLICY_TEXT
    if _POLICY_TEXT is None:
        texts = set(P.LABEL.values()) | {msg.rstrip(" .") for _st, msg in P.R.values()}
        texts = sorted((t for t in texts if t and len(t) > 3), key=len, reverse=True)
        _POLICY_TEXT = re.compile("|".join(re.escape(t) for t in texts), re.I) if texts else None
    return _POLICY_TEXT


def _scrub_text(v: str) -> str:
    rx = _policy_rx()
    out = rx.sub("[decision]", v) if rx else v
    out = re.sub(r"(\[decision\][\s:\-–]*)+", "[decision] ", out)
    return _IDENTITY_WORDS.sub("[reviewer]", out).strip()


def _strip(v):
    if isinstance(v, dict):
        return {k: _strip(x) for k, x in v.items() if k not in _IDENTITY_KEYS}
    if isinstance(v, list):
        return [_strip(x) for x in v]
    if isinstance(v, str):
        return _scrub_text(v)
    return v


def _order(salt: str, review_id: str, adjudicator: str) -> list[str]:
    """Which side is shown as A: per case and per adjudicator, so a habit ("A is always the critic") can't form."""
    return ["kora", "atlas"] if _u(salt, f"order|{review_id}|{adjudicator}") < 0.5 else ["atlas", "kora"]


def _assessment(conn, aid: str | None) -> dict | None:
    if not aid:
        return None
    r = conn.execute("SELECT payload_json FROM agent_assessments WHERE assessment_id = ?", (aid,)).fetchone()
    return json.loads(r[0]) if r and r[0] else None


def blind_case(conn, review_id: str, adjudicator: str) -> dict:
    """What the adjudicator sees: the market snapshot both agents saw, and two anonymous reviews. No names, no models,
    no decision label, no outcome."""
    from src.agents import ledger as AL
    AL.ensure(conn)
    ensure(conn)
    r = conn.execute("SELECT * FROM agent_reviews WHERE review_id = ?", (review_id,)).fetchone()
    if not r:
        raise EvaluationError("no such review")
    r = dict(r)
    if not r.get("atlas_review_id"):
        raise EvaluationError("Atlas didn't review this case; there's nothing to compare")
    sides = {"kora": _assessment(conn, r["kora_id"]), "atlas": _assessment(conn, r["atlas_review_id"])}
    snap = None
    if r.get("snapshot_id"):
        s = conn.execute("SELECT packet FROM agent_snapshots WHERE snapshot_id = ?", (r["snapshot_id"],)).fetchone()
        snap = s[0] if s else None
    order = _order(_salt(conn), review_id, adjudicator)
    return {"case_id": review_id, "market": r["code"], "setup": r.get("setup"), "direction": r.get("direction"),
            "snapshot": _IDENTITY_WORDS.sub("[reviewer]", snap or ""),
            "reviewers": {"A": _strip(sides[order[0]]), "B": _strip(sides[order[1]])},
            "order_key": hashlib.sha256(f"{review_id}|{adjudicator}|{''.join(o[0] for o in order)}".encode()).hexdigest()[:12],
            "error_classes": ERROR_CLASSES,
            "instructions": "Judge each review against the snapshot only. Don't look up what happened next; if you "
                            "already know, tick 'I knew the outcome'. One error class per finding."}


def adjudicate(conn, review_id: str, adjudicator: str, findings: list[dict], *, saw_outcome: bool = False,
               unresolved: bool = False, note: str = "", now=None) -> dict:
    """Record a blind verdict. Each finding: {"reviewer": "A"|"B", "class": <ERROR_CLASSES>, "critical": bool,
    "caught_by_other": bool, "text": str}. 'caught_by_other' means the other review raised this same problem.
    Mapped back to Kora/Atlas here, after the verdict is written - the adjudicator never sees the mapping."""
    ensure(conn)
    if not adjudicator or adjudicator.lower() in ("kora", "atlas"):
        raise EvaluationError("adjudication is done by a person, not by either agent")
    case = blind_case(conn, review_id, adjudicator)
    order = _order(_salt(conn), review_id, adjudicator)
    side = {"A": order[0], "B": order[1]}
    clean = []
    for f in findings or []:
        if f.get("reviewer") not in side:
            raise EvaluationError("each finding names reviewer A or B")
        if f.get("class") not in ERROR_CLASSES:
            raise EvaluationError(f"unknown error class {f.get('class')!r}")
        clean.append({"reviewer": f["reviewer"], "author": side[f["reviewer"]], "class": f["class"],
                      "critical": bool(f.get("critical")), "caught_by_other": bool(f.get("caught_by_other")),
                      "text": str(f.get("text") or "")[:500]})
    aid = "adj-" + uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO agent_adjudications (adj_id, at, review_id, adjudicator, order_key, saw_outcome, unresolved, "
                 "findings_json, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (aid, _now(now), review_id, adjudicator, case["order_key"], int(bool(saw_outcome)), int(bool(unresolved)),
                  json.dumps(clean), (note or "")[:1000]))
    conn.commit()
    return {"adj_id": aid, "findings": clean}


def case_values(findings: list[dict], unresolved: bool) -> dict:
    """Per-case counts. Material = factual error, missing evidence or timing. 'Caught' = a material error in Kora's
    review that Atlas raised. A false objection = an Atlas objection the adjudicator found unsupported."""
    kora = [f for f in findings if f["author"] == "kora"]
    atlas = [f for f in findings if f["author"] == "atlas"]
    caught = sum(1 for f in kora if f["class"] in MATERIAL_CLASSES and f["caught_by_other"])
    material = sum(1 for f in kora if f["class"] in MATERIAL_CLASSES)
    false_obj = sum(1 for f in atlas if f["class"] == "unsupported_objection")
    missed_crit = sum(1 for f in kora if f["class"] in MATERIAL_CLASSES and f["critical"] and not f["caught_by_other"])
    atlas_errors = sum(1 for f in atlas if f["class"] in MATERIAL_CLASSES)
    return {"caught": caught, "kora_material": material, "false_objections": false_obj, "missed_critical": missed_crit,
            "atlas_material": atlas_errors, "net": caught - false_obj, "unresolved": int(bool(unresolved))}


# ---------------------------------------------------------------- S6.04 metrics
def _weighted_mean(vals: list[float], w: list[float]) -> float | None:
    sw = sum(w)
    return sum(v * x for v, x in zip(vals, w)) / sw if sw else None


def _boot_ci(rows: list[tuple[float, float, str]], seed: int = 7, n: int = BOOT) -> tuple[float | None, float | None]:
    """Selection-weighted mean with a day-clustered bootstrap (cases on the same day move together)."""
    if len(rows) < 2:
        return None, None
    days: dict[str, list] = {}
    for v, w, d in rows:
        days.setdefault(d, []).append((v, w))
    keys = sorted(days)
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        vs, ws = [], []
        for _k in keys:
            for v, w in days[keys[rng.randrange(len(keys))]]:
                vs.append(v)
                ws.append(w)
        m = _weighted_mean(vs, ws)
        if m is not None:
            means.append(m)
    means.sort()
    return round(means[int(0.025 * len(means))], 4), round(means[min(len(means) - 1, int(0.975 * len(means)))], 4)


def _latest_adjudications(conn) -> dict[str, dict]:
    out = {}
    for r in conn.execute("SELECT * FROM agent_adjudications ORDER BY at, adj_id"):
        out[r["review_id"]] = dict(r)          # the latest verdict on a case counts (all are kept)
    return out


def _cost(conn, review: dict) -> float:
    tot = 0.0
    for aid in (review.get("atlas_blind_id"), review.get("atlas_review_id")):
        if not aid:
            continue
        r = conn.execute("SELECT r.cost_usd FROM agent_assessments a JOIN agent_runs r ON r.run_id = a.run_id "
                         "WHERE a.assessment_id = ?", (aid,)).fetchone()
        tot += float(r[0] or 0) if r else 0.0
    return tot


def metrics(conn, segment_by: str | None = None) -> dict:
    """Atlas's value on blind-adjudicated cases. Weights are 1/p: an eligible case counts once, a randomly sampled
    reject counts 1/rate (it stands for the rejects that weren't sampled). Hand-picked 'convenience' samples (the old
    best-of-watchlist sample) are shown unweighted and left out of the weighted estimate."""
    from src.agents import ledger as AL
    AL.ensure(conn)
    ensure(conn)
    reviews = [dict(r) for r in conn.execute("SELECT * FROM agent_reviews ORDER BY at")]
    adj = _latest_adjudications(conn)
    sel = {r["signal_id"]: dict(r) for r in conn.execute("SELECT * FROM agent_selection")}
    total = len(reviews)
    avail = [r for r in reviews if r.get("atlas_available")]
    lat = sorted(int(r["latency_ms"]) for r in avail if r.get("latency_ms") is not None)
    costs = [_cost(conn, r) for r in avail]
    veto_changes = sum(1 for r in reviews if r.get("mode") == "veto" and r.get("would_veto")
                       and r.get("decision_status") == P.ELIGIBLE_FOR_REVIEW)
    cases, conv = [], []
    for r in avail:
        a = adj.get(r["review_id"])
        if not a:
            continue
        v = case_values(json.loads(a["findings_json"]), bool(a["unresolved"]))
        s = sel.get(r["signal_id"])
        p = (s or {}).get("p") if s and s.get("selected") else (1.0 if r.get("decision_status") == P.ELIGIBLE_FOR_REVIEW else None)
        row = {**v, "review_id": r["review_id"], "day": (r["at"] or "")[:10], "p": p, "saw_outcome": a["saw_outcome"],
               "segment": str(r.get(segment_by) or "?") if segment_by else None,
               "stratum": (s or {}).get("stratum") or ("eligible" if p == 1.0 else "convenience")}
        (cases if p else conv).append(row)

    def summarise(rows):
        if not rows:
            return {"n": 0}
        w = [1.0 / c["p"] for c in rows]
        out = {"n": len(rows), "days": len({c["day"] for c in rows})}
        for k in ("caught", "false_objections", "missed_critical", "unresolved", "net", "kora_material", "atlas_material"):
            out[k + "_per_case"] = round(_weighted_mean([c[k] for c in rows], w), 4)
        lo, hi = _boot_ci([(c["net"], wi, c["day"]) for c, wi in zip(rows, w)])
        out["net_ci95"] = [lo, hi]
        clo, chi = _boot_ci([(c["caught"], wi, c["day"]) for c, wi in zip(rows, w)], seed=11)
        out["caught_ci95"] = [clo, chi]
        out["saw_outcome_share"] = round(sum(c["saw_outcome"] for c in rows) / len(rows), 3)
        return out

    res = {"reviews": total, "atlas_available": len(avail), "coverage": round(len(avail) / total, 3) if total else None,
           "adjudicated": len(cases) + len(conv), "eligibility_changes": veto_changes,
           "latency_ms": {"median": int(statistics.median(lat)) if lat else None,
                          "p90": lat[int(0.9 * (len(lat) - 1))] if len(lat) >= 10 else None},
           "cost_usd": {"total": round(sum(costs), 4), "per_review": round(sum(costs) / len(costs), 5) if costs else None},
           "weighted": summarise(cases), "convenience_unweighted": summarise([{**c, "p": 1.0} for c in conv]),
           "sample": sample_coverage(conn)}
    w = res["weighted"]
    caught_total = sum(c["caught"] for c in cases)
    res["cost_usd"]["per_material_catch"] = round(res["cost_usd"]["total"] / caught_total, 4) if caught_total else None
    if w["n"] < MIN_ADJUDICATED:
        res["verdict"] = f"not enough data: {w['n']} of {MIN_ADJUDICATED} blind-adjudicated, selection-weighted cases"
    elif w["net_ci95"][0] is not None and w["net_ci95"][0] > 0:
        res["verdict"] = "Atlas catches more real problems than it raises false ones (95% range above zero)"
    elif w["net_ci95"][1] is not None and w["net_ci95"][1] < 0:
        res["verdict"] = "Atlas raises more unsupported objections than it catches real problems"
    else:
        res["verdict"] = "no clear net value either way yet"
    if segment_by:
        segs: dict[str, list] = {}
        for c in cases:
            segs.setdefault(c["segment"], []).append(c)
        res["segments"] = {k: summarise(v) for k, v in sorted(segs.items())}
    res["note"] = ("Agreement between Kora and Atlas is not a measure of quality and is not used here. Outcomes (win or "
                   "loss) are not used to decide who was right.")
    return res


# ---------------------------------------------------------------- S6.05 routing-narrowing proposals
def routing_proposals(conn, segment_by: str = "setup", now=None, record: bool = True) -> list[dict]:
    """Where Atlas adds nothing, propose to stop routing that segment to it (cheaper, less noise). Proposals only:
    a person accepts or rejects them, and nothing here changes routing. Never proposes widening because the agents
    agreed - agreement is not evidence."""
    m = metrics(conn, segment_by=segment_by)
    out = []
    for seg, s in (m.get("segments") or {}).items():
        if s.get("n", 0) < MIN_SEGMENT:
            continue
        lo, hi = s.get("net_ci95") or (None, None)
        if s["caught_per_case"] == 0 or (hi is not None and hi <= 0):
            action, why = "narrow", "no material catches, or net value at or below zero, over enough cases"
        elif s["missed_critical_per_case"] > 0 and s["caught_per_case"] < s["missed_critical_per_case"]:
            action, why = "investigate", "critical issues missed more often than caught"
        else:
            continue
        prop = {"segment_by": segment_by, "segment": seg, "action": action, "why": why, "stats": s, "status": "proposed"}
        if record:
            ensure(conn)
            pid = "rp-" + uuid.uuid4().hex[:10]
            conn.execute("INSERT INTO agent_routing_proposals (prop_id, at, segment_by, segment, action, stats_json, status) "
                         "VALUES (?, ?, ?, ?, ?, ?, 'proposed')", (pid, _now(now), segment_by, seg, action, json.dumps(s)))
            conn.commit()
            prop["prop_id"] = pid
        out.append(prop)
    return out


def decide_proposal(conn, prop_id: str, decision: str, by: str, reason: str, now=None) -> dict:
    """A person accepts or rejects a proposal (a new row; the proposal itself is never edited). Accepting records the
    decision - changing Atlas's routing settings stays a separate, explicit step on the Agents page."""
    ensure(conn)
    if decision not in ("accepted", "rejected"):
        raise EvaluationError("decision is accepted or rejected")
    if not by or by.lower() in ("kora", "atlas") or len((reason or "").strip()) < 10:
        raise EvaluationError("a person decides, with a reason of at least 10 characters")
    p = conn.execute("SELECT * FROM agent_routing_proposals WHERE prop_id = ?", (prop_id,)).fetchone()
    if not p:
        raise EvaluationError("no such proposal")
    nid = "rp-" + uuid.uuid4().hex[:10]
    conn.execute("INSERT INTO agent_routing_proposals (prop_id, at, segment_by, segment, action, stats_json, status, decided_by, "
                 "reason, supersedes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (nid, _now(now), p["segment_by"], p["segment"], p["action"], p["stats_json"], decision, by, reason.strip(), prop_id))
    conn.commit()
    return {"prop_id": nid, "status": decision, "supersedes": prop_id}


# ---------------------------------------------------------------- S6.09 cause classification
COST_TOL_R = 0.10           # real costs more than 0.10R away from what was assumed = cost mismatch
STOP_MOVE_TOL = 0.05        # stop moved by more than 5% of the planned risk
ENTRY_TOL_R = 0.25          # entered more than 0.25R away from the planned entry


def classify_cause(ctx: dict) -> dict:
    """Why did this reviewed setup turn out as it did? Evidence first, in this order: data, costs, your execution,
    conditions, variability. Anything else is 'unresolved' - never a guess.

    ctx keys (all optional): outcome_r, data_incidents, fallback_source, quality_ok, cost_actual_r, cost_assumed_r,
    entry_diff_r, stop_moved_frac, size_ratio, regime_at_decision, regime_at_outcome, setup_n, setup_win_rate,
    loss_streak."""
    sup, ev = [], []
    if (ctx.get("data_incidents") or 0) > 0 or ctx.get("fallback_source") or ctx.get("quality_ok") is False:
        sup.append("data_problem")
        ev.append(f"data incidents {ctx.get('data_incidents') or 0}, fallback {bool(ctx.get('fallback_source'))}, "
                  f"quality ok {ctx.get('quality_ok')}")
    ca, cs = ctx.get("cost_actual_r"), ctx.get("cost_assumed_r")
    if ca is not None and cs is not None and abs(float(ca) - float(cs)) > COST_TOL_R:
        sup.append("cost_mismatch")
        ev.append(f"costs {float(ca):.2f}R actual vs {float(cs):.2f}R assumed")
    dev = []
    if ctx.get("entry_diff_r") is not None and abs(float(ctx["entry_diff_r"])) > ENTRY_TOL_R:
        dev.append(f"entry {float(ctx['entry_diff_r']):+.2f}R from plan")
    if ctx.get("stop_moved_frac") is not None and abs(float(ctx["stop_moved_frac"])) > STOP_MOVE_TOL:
        dev.append(f"stop moved {float(ctx['stop_moved_frac']):+.0%} of planned risk")
    if ctx.get("size_ratio") is not None and float(ctx["size_ratio"]) > 1.2:
        dev.append(f"size {float(ctx['size_ratio']):.1f}x the plan")
    if dev:
        sup.append("user_deviation")
        ev.append("; ".join(dev))
    ra, rb = ctx.get("regime_at_decision"), ctx.get("regime_at_outcome")
    if ra and rb and ra != rb:
        sup.append("changed_conditions")
        ev.append(f"regime {ra} at the decision, {rb} at the outcome")
    out_r = ctx.get("outcome_r")
    n, wr = ctx.get("setup_n") or 0, ctx.get("setup_win_rate")
    if not sup and out_r is not None and n >= 20 and wr is not None:
        streak = int(ctx.get("loss_streak") or (1 if out_r < 0 else 0))
        p_streak = (1 - float(wr)) ** streak if streak else 1.0
        if out_r >= 0 or p_streak >= 0.05:
            sup.append("ordinary_variability")
            ev.append(f"a {'win' if out_r >= 0 else 'loss'}; with a {float(wr):.0%} win rate over {n} trades, "
                      f"{streak} loss(es) in a row has a {p_streak:.0%} chance")
    cause = sup[0] if sup else "unresolved"
    if not sup:
        ev.append("no data, cost, execution or regime evidence; the setup's record is too short to call it normal")
    return {"cause": cause, "label": CAUSES[cause], "supporting": sup, "evidence": ev}


def gather(conn, signal_id: str) -> dict:
    """Build the classifier's context from what Kora already stores (best effort; missing pieces stay missing)."""
    ctx: dict = {}
    try:
        sig = conn.execute("SELECT * FROM gov_signals WHERE signal_id = ?", (signal_id,)).fetchone()
    except Exception:
        sig = None
    if sig:
        sig = dict(sig)
        try:
            regime = (json.loads(sig.get("context_json") or "{}") or {}).get("regime")
            if regime:
                ctx["regime_at_decision"] = regime
        except Exception:
            pass
    plan = None
    try:
        plan = conn.execute("SELECT * FROM kora_plans WHERE signal_id = ? AND net_r IS NOT NULL ORDER BY id DESC LIMIT 1",
                            (signal_id,)).fetchone()
        if plan:
            plan = dict(plan)
            ctx["outcome_r"] = float(plan["net_r"])
            prior = [r[0] for r in conn.execute(
                "SELECT net_r FROM kora_plans WHERE code = ? AND setup = ? AND direction = ? AND net_r IS NOT NULL "
                "AND resolved_at < ? ORDER BY resolved_at", (plan["code"], plan["setup"], plan["direction"],
                                                           plan.get("resolved_at") or ""))]
            if prior:
                ctx["setup_n"] = len(prior)
                ctx["setup_win_rate"] = round(sum(1 for r in prior if r > 0) / len(prior), 4)
            streak = 0
            for r in reversed(prior + [ctx["outcome_r"]]):
                if r < 0:
                    streak += 1
                else:
                    break
            ctx["loss_streak"] = streak
    except Exception:
        pass
    if sig:                               # feed/data incidents on this market between the signal and its resolution
        try:
            t1 = (plan or {}).get("resolved_at") or "9999"
            ctx["data_incidents"] = conn.execute(
                "SELECT COUNT(*) FROM gov_incidents WHERE (key = ? OR key LIKE ?) AND started_at <= ? "
                "AND COALESCE(resolved_at, '9999') >= ?", (sig["code"], f"%{sig['code']}%", t1, sig.get("first_seen_at") or "")
            ).fetchone()[0]
        except Exception:
            pass
    try:
        legs = [dict(l) for l in conn.execute("SELECT * FROM exec_legs WHERE intent_id = ? OR parent_id = ?",
                                              (signal_id, signal_id))]
        if legs:
            from src.governance import execution as EX
            act, ass = [], []
            for l in legs:
                risk = l.get("planned_risk_price")
                a = EX.adverse(l["side"], l.get("actual_price"), l.get("expected_price"))
                if a is None or not risk or l.get("assumed_adverse") is None:
                    continue
                act.append(a / float(risk))
                ass.append(float(l["assumed_adverse"]) / float(risk))
            if act:
                ctx["cost_actual_r"], ctx["cost_assumed_r"] = round(sum(act), 4), round(sum(ass), 4)
    except Exception:
        pass
    return ctx


def record_cause(conn, signal_id: str, ctx: dict | None = None, review_id: str | None = None, now=None) -> dict:
    ensure(conn)
    ctx = gather(conn, signal_id) if ctx is None else ctx
    c = classify_cause(ctx)
    cid = "cause-" + uuid.uuid4().hex[:10]
    conn.execute("INSERT INTO agent_causes (cause_id, at, signal_id, review_id, cause, supporting_json, evidence_json, classifier) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, 'rules-v1')",
                 (cid, _now(now), signal_id, review_id, c["cause"], json.dumps(c["supporting"]),
                  json.dumps({"evidence": c["evidence"], "context": ctx}, default=str)))
    conn.commit()
    return {**c, "cause_id": cid}


def classify_resolved(conn, now=None, limit: int = 50) -> int:
    """S6.09 for every review: once a reviewed setup's forward plan resolves, record why it turned out as it did.
    Free (no model call); each signal is classified once."""
    from src.agents import ledger as AL
    AL.ensure(conn)
    ensure(conn)
    try:
        rows = conn.execute(
            "SELECT r.signal_id, r.review_id FROM agent_reviews r JOIN kora_plans p ON p.signal_id = r.signal_id "
            "WHERE p.net_r IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agent_causes c WHERE c.signal_id = r.signal_id) "
            "GROUP BY r.signal_id LIMIT ?", (limit,)).fetchall()
    except Exception:
        return 0
    for sid, rid in rows:
        record_cause(conn, sid, review_id=rid, now=now)
    return len(rows)


def causes(conn, limit: int = 200) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM agent_causes ORDER BY at DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------- S6.10 retraining gate
RECUR_MIN_CASES = 5
RECUR_MIN_DAYS = 3


def retrain_gate(conn, req: dict, now=None, record: bool = True) -> dict:
    """Decide whether a proposed retrain may go ahead. All five must hold:

    1. recurring failure - at least 5 cases on 3+ days sharing one non-random cause (not 'ordinary variability');
    2. a simpler baseline - the candidate is compared against a simpler model and beats it;
    3. an independent evaluation plan - a preregistered plan (Step 4) the change will be judged on;
    4. incremental benefit after costs - the 95% lower bound of the improvement, net of costs, is above zero;
    5. rollback criteria - a measurable condition that reverts the change.

    A trigger of 'loss' (or a single case) is refused outright: a loss is not a reason to retrain."""
    checks = {}
    trigger = str(req.get("trigger") or "").lower()
    cases = list(req.get("failure_cases") or [])
    checks["not_a_single_loss"] = trigger not in ("loss", "losing_trade", "drawdown") and len(cases) > 1
    days, shared = set(), None
    if cases:
        ensure(conn)
        q = ",".join("?" * len(cases))
        rows = conn.execute(f"SELECT signal_id, at, cause FROM agent_causes WHERE signal_id IN ({q})", cases).fetchall()
        by_cause: dict[str, set] = {}
        for sid, at, cause in rows:
            by_cause.setdefault(cause, set()).add(sid)
            days.add((at or "")[:10])
        for cause, sids in by_cause.items():
            if cause not in ("ordinary_variability", "unresolved") and len(sids) >= RECUR_MIN_CASES:
                shared = cause
    checks["recurring_failure"] = bool(shared) and len(days) >= RECUR_MIN_DAYS
    b, c = req.get("baseline") or {}, req.get("candidate") or {}
    checks["simpler_baseline"] = (b.get("name") is not None and b.get("metric") is not None and c.get("metric") is not None
                                  and float(c["metric"]) > float(b["metric"]))
    plan_ok = False
    if req.get("prereg_id"):
        try:
            from src.governance import protect as PR
            PR.ensure(conn)
            plan_ok = conn.execute("SELECT 1 FROM exp_prereg WHERE prereg_id = ? OR fp = ?",
                                   (req["prereg_id"], req["prereg_id"])).fetchone() is not None
        except Exception:
            plan_ok = False
    checks["independent_evaluation_plan"] = plan_ok
    ben = req.get("benefit_after_costs") or {}
    checks["incremental_benefit_after_costs"] = ben.get("lo") is not None and float(ben["lo"]) > 0
    rb = str(req.get("rollback") or "")
    checks["rollback_criteria"] = len(rb) >= 20 and bool(re.search(r"\d", rb))
    allowed = all(checks.values())
    missing = [k for k, v in checks.items() if not v]
    out = {"allowed": allowed, "checks": checks, "shared_cause": shared, "missing": missing,
           "message": "Retrain may go ahead (it still runs through the normal evaluation)." if allowed else
                      "Retrain refused: " + ", ".join(k.replace("_", " ") for k in missing) +
                      (". A loss on its own is never a reason to retrain." if not checks["not_a_single_loss"] else ".")}
    if record:
        ensure(conn)
        conn.execute("INSERT INTO retrain_requests (req_id, at, model, trigger, allowed, checks_json, request_json) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", ("rt-" + uuid.uuid4().hex[:10], _now(now), str(req.get("model") or "?"),
                                                      trigger or "?", int(allowed), json.dumps(checks),
                                                      json.dumps(req, default=str)[:8000]))
        conn.commit()
    return out
