"""Step 6: Atlas evaluation, feedback links, cause classification, retraining gate."""
from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.agents import evaluation as EV
from src.agents import orchestrator as OR
from src.feedback import inbound as IN
from src.feedback import outbox as OB
from src.feedback import store as FS
from src.governance import policy as P
from src.store.db import kv_set
from tests.test_agents import Env, NOW, SETTINGS, _bars, _db, _fake, _rep


def _review(conn, sid, status=P.WATCH, provider=None, now=NOW, settings=SETTINGS, selection=None, p=None):
    rep, cand = _rep(status, sid=sid, reasons=[] if status == P.ELIGIBLE_FOR_REVIEW else None)
    if selection:
        cand["_selection"], cand["_selection_p"] = selection, p
    return OR.review_candidate(conn, settings, Env(), rep, {}, cand, {"H1": _bars()}, provider=provider or _fake(), now=now)


# ---------------------------------------------------------------- S6.01
def test_kora_baseline_is_logged_before_atlas_is_asked(tmp_path):
    conn = _db(tmp_path)
    seen = []

    def reply(instr, user):
        # at the moment Atlas is called, Kora's assessment is already on disk
        seen.append(conn.execute("SELECT COUNT(*) FROM agent_assessments WHERE agent = 'kora'").fetchone()[0])
        return {"direction": "bullish", "entry_readiness": "incomplete", "evidence": "limited", "execution": "feasible",
                "verdict": "caution", "key_points": [], "objections": [], "missing_evidence": [], "summary": "x", "changes": []}
    from src.agents.providers import FakeProvider
    _review(conn, "sig-ord", provider=FakeProvider(reply))
    assert seen and all(n == 1 for n in seen)
    r = dict(conn.execute("SELECT * FROM agent_reviews WHERE signal_id = 'sig-ord'").fetchone())
    assert r["kora_logged_at"] <= r["atlas_done_at"]
    order = [a for (a,) in conn.execute("SELECT agent FROM agent_assessments WHERE signal_id = 'sig-ord' ORDER BY rowid")]
    assert order[0] == "kora" and set(order[1:]) == {"atlas"}


# ---------------------------------------------------------------- S6.02
def _dec(sid, status=P.WATCH, reasons=None):
    return {"signal_id": sid, "status": status, "reasons": reasons or [P.reason("SCOPE_NOT_APPROVED")]}


def test_reject_sample_is_deterministic_preselected_and_fixed(tmp_path):
    conn = _db(tmp_path)
    kv_set(conn, "atlas_sample_salt", "fixed-salt")
    picks = [EV.preselect(conn, "XAUUSD", _dec(f"s{i}"), 0.2, NOW)["selected"] for i in range(1500)]
    share = sum(picks) / len(picks)
    assert 0.17 < share < 0.23
    # the same salt and ids give the same sample in a fresh database
    conn2 = _db(tmp_path / "b")
    kv_set(conn2, "atlas_sample_salt", "fixed-salt")
    assert [EV.preselect(conn2, "XAUUSD", _dec(f"s{i}"), 0.2, NOW)["selected"] for i in range(200)] == picks[:200]
    # decided once: a later rate change does not re-roll it, and the row can't be edited or deleted
    first = EV.preselect(conn, "XAUUSD", _dec("s0"), 0.2, NOW)
    assert EV.preselect(conn, "XAUUSD", _dec("s0"), 1.0, NOW)["selected"] == first["selected"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE agent_selection SET selected = 1 - selected WHERE signal_id = 's0'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM agent_selection")
    assert EV.preselect(conn, "XAUUSD", _dec("e1", P.ELIGIBLE_FOR_REVIEW, []), 0.0, NOW)["p"] == 1.0
    assert EV.preselect(conn, "XAUUSD", _dec("c1", P.NOT_ELIGIBLE, [P.reason("MARKET_CLOSED")]), 0.5, NOW) is None


def test_pick_reviews_sampled_rejects_with_their_probability_and_cap(tmp_path):
    conn = _db(tmp_path)
    kv_set(conn, "atlas_sample_salt", "fixed-salt")
    s = {"atlas": {**OR.DEFAULTS, "sample_per_day": 0, "reject_sample_rate": 1.0, "reject_max_day": 1}}
    rep, cand = _rep(P.WATCH, sid="r1")
    got = OR.pick(conn, s, rep, [], NOW)                     # off the watchlist: only the random sample can pick it
    assert got and got[0]["_selection"] == "random_reject" and got[0]["_selection_p"] == 1.0
    OR.review_candidate(conn, s, Env(), rep, {}, got[0], {"H1": _bars()}, provider=_fake(), now=NOW)
    row = dict(conn.execute("SELECT * FROM agent_reviews WHERE signal_id = 'r1'").fetchone())
    assert row["selection"] == "random_reject" and row["selection_p"] == 1.0
    assert OR.pick(conn, s, _rep(P.WATCH, sid="r2")[0], [], NOW) == []         # daily cap reached: kept as skipped
    sk = dict(conn.execute("SELECT * FROM agent_selection WHERE signal_id = 'r2'").fetchone())
    assert sk["selected"] == 1 and sk["reviewed"] == 0 and "cap" in sk["note"]
    cov = EV.sample_coverage(conn)["reject"]
    assert cov["selected"] == 2 and cov["reviewed"] == 1 and cov["coverage"] == 0.5


# ---------------------------------------------------------------- S6.03
def test_adjudication_is_blind_and_mapped_back_afterwards(tmp_path):
    conn = _db(tmp_path)
    orders = set()
    for i in range(12):
        rv = _review(conn, f"b{i}")
        case = EV.blind_case(conn, rv["review_id"], "jo")
        text = json.dumps(case["reviewers"]).lower() + case["snapshot"].lower()
        for leak in ("kora", "atlas", "openai", "gpt", "engine", "prompt_version", "\"model\"", "watch only",
                     "not approved for this market"):
            assert leak not in text
        for k in ("net_r", "outcome_r", "result", "resolved", "pnl"):        # the realised result is never shown
            assert f'"{k}"' not in json.dumps(case)
        orders.add(case["reviewers"]["A"].get("summary"))
    assert len(orders) == 2                                   # sides are shuffled across cases
    rv = _review(conn, "b-map")
    out = EV.adjudicate(conn, rv["review_id"], "jo", [{"reviewer": "A", "class": "timing", "caught_by_other": True},
                                                      {"reviewer": "B", "class": "unsupported_objection"}])
    authors = {f["reviewer"]: f["author"] for f in out["findings"]}
    assert set(authors.values()) == {"kora", "atlas"}
    with pytest.raises(EV.EvaluationError):
        EV.adjudicate(conn, rv["review_id"], "Atlas", [])            # never an agent
    with pytest.raises(EV.EvaluationError):
        EV.adjudicate(conn, rv["review_id"], "jo", [{"reviewer": "A", "class": "was_right_because_it_won"}])
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE agent_adjudications SET unresolved = 1")


def test_case_values_count_catches_false_objections_and_missed_critical():
    f = [{"author": "kora", "class": "factual_error", "caught_by_other": True, "critical": False},
         {"author": "kora", "class": "timing", "caught_by_other": False, "critical": True},
         {"author": "kora", "class": "valid_disagreement", "caught_by_other": True, "critical": False},
         {"author": "atlas", "class": "unsupported_objection", "caught_by_other": False, "critical": False}]
    v = EV.case_values(f, unresolved=False)
    assert v == {"caught": 1, "kora_material": 2, "false_objections": 1, "missed_critical": 1, "atlas_material": 0,
                 "net": 0, "unresolved": 0}


# ---------------------------------------------------------------- S6.04
def _adj(conn, rv, caught=0, false_obj=0, crit=False):
    order = EV._order(EV._salt(conn), rv["review_id"], "jo")
    k, a = ("A", "B") if order[0] == "kora" else ("B", "A")
    f = [{"reviewer": k, "class": "factual_error", "caught_by_other": True} for _ in range(caught)]
    f += [{"reviewer": a, "class": "unsupported_objection"} for _ in range(false_obj)]
    if crit:
        f.append({"reviewer": k, "class": "missing_evidence", "critical": True, "caught_by_other": False})
    return EV.adjudicate(conn, rv["review_id"], "jo", f)


def test_metrics_weight_random_rejects_by_inverse_probability(tmp_path):
    conn = _db(tmp_path)
    kv_set(conn, "atlas_sample_salt", "fixed-salt")
    for sid in ("e1", "e2"):
        _adj(conn, _review(conn, sid, P.ELIGIBLE_FOR_REVIEW), caught=1)
    # a rejected setup sampled at p = 0.5 stands for two rejects
    sid = next(f"r{i}" for i in range(200) if EV._u("fixed-salt", f"r{i}") < 0.5)
    EV.preselect(conn, "XAUUSD", _dec(sid), 0.5, NOW)
    _adj(conn, _review(conn, sid, selection="random_reject", p=0.5), caught=0, false_obj=1)
    _adj(conn, _review(conn, "conv"), caught=3)               # convenience sample: shown apart, never weighted
    m = EV.metrics(conn)
    w = m["weighted"]
    assert w["n"] == 3 and w["caught_per_case"] == pytest.approx(0.5) and w["false_objections_per_case"] == pytest.approx(0.5)
    assert m["convenience_unweighted"]["n"] == 1 and m["convenience_unweighted"]["caught_per_case"] == 3
    assert m["verdict"].startswith("not enough data") and m["coverage"] == 1.0
    assert "agreement" in m["note"].lower()


def test_metrics_give_a_paired_day_clustered_range_with_enough_cases(tmp_path):
    conn = _db(tmp_path)
    for i in range(24):
        rv = _review(conn, f"d{i}", P.ELIGIBLE_FOR_REVIEW, now=NOW + timedelta(days=i % 6))
        _adj(conn, rv, caught=1 if i % 3 else 0, false_obj=1 if i % 6 == 0 else 0)
    m = EV.metrics(conn)
    lo, hi = m["weighted"]["net_ci95"]
    assert m["weighted"]["n"] == 24 and m["weighted"]["days"] == 6 and lo is not None and lo <= m["weighted"]["net_per_case"] <= hi
    assert not m["verdict"].startswith("not enough data")
    assert m["latency_ms"]["median"] is not None and m["cost_usd"]["total"] >= 0
    assert m == EV.metrics(conn)                                   # deterministic


# ---------------------------------------------------------------- S6.05
def test_routing_proposals_narrow_where_atlas_adds_nothing_and_a_person_decides(tmp_path):
    conn = _db(tmp_path)
    for i in range(12):
        _adj(conn, _review(conn, f"n{i}", P.ELIGIBLE_FOR_REVIEW, now=NOW + timedelta(days=i % 4)), caught=0)
    props = EV.routing_proposals(conn, "setup", now=NOW)
    assert len(props) == 1 and props[0]["action"] == "narrow" and props[0]["status"] == "proposed"
    with pytest.raises(EV.EvaluationError):
        EV.decide_proposal(conn, props[0]["prop_id"], "accepted", "kora", "looks fine to me")
    with pytest.raises(EV.EvaluationError):
        EV.decide_proposal(conn, props[0]["prop_id"], "accepted", "jo", "ok")
    d = EV.decide_proposal(conn, props[0]["prop_id"], "accepted", "jo", "Atlas never caught anything on pullbacks")
    assert d["supersedes"] == props[0]["prop_id"]
    assert OR.cfg(SETTINGS)["review_setups"] is True                  # nothing about routing changed by itself


def test_agreement_never_boosts_a_decision_score_or_confidence(tmp_path):
    conn = _db(tmp_path)
    for status in (P.WATCH, P.ELIGIBLE_FOR_REVIEW):
        rep, cand = _rep(status, sid=f"agree-{status}", reasons=[] if status == P.ELIGIBLE_FOR_REVIEW else None)
        before = copy.deepcopy(cand)
        rv = OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake("support"), now=NOW)
        assert rv["agreement"]["blind_agrees"] is True
        for k in ("score", "confidence", "grade"):
            assert cand[k] == before[k]
        assert cand["decision"]["status"] == before["decision"]["status"]
        assert rv["consolidated"]["status"] == status


# ---------------------------------------------------------------- S6.06
def test_feedback_links_are_optional_versioned_and_the_raw_note_never_changes(tmp_path):
    conn = _db(tmp_path)
    a = FS.capture(conn, "incorrect", "stop looked too tight on gold", now=NOW)     # captured unlinked (downtime)
    assert a["decision_id"] is None and a["note_version"] == 0
    a = FS.link(conn, a["capture_id"], {"decision_id": "dec-9", "candidate_id": "cand-3", "rule_version": "rv-2",
                                        "incident_id": "12", "reviewer": "jo", "hypothesis": "stop under 0.5 ATR fails"},
                why="linked after the feed came back")
    assert a["decision_id"] == "dec-9" and a["rule_version"] == "rv-2"
    revs = {r["field"]: r for r in FS.revisions(conn, a["capture_id"])}
    assert revs["decision_id"]["old"] is None and revs["decision_id"]["new"] == "dec-9"
    b = FS.correct(conn, a["capture_id"], "stop looked too tight on gold H1", "typo: forgot the timeframe")
    b = FS.correct(conn, a["capture_id"], "stop looked too tight on gold H1 (London)", "added the session")
    assert b["note"] == "stop looked too tight on gold" and b["note_version"] == 2
    assert FS.current_note(conn, b) == "stop looked too tight on gold H1 (London)"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE fb_items SET note = 'rewritten' WHERE capture_id = ?", (a["capture_id"],))
    with pytest.raises(FS.FeedbackError):
        FS.correct(conn, a["capture_id"], "x", "")
    with pytest.raises(FS.FeedbackError):
        FS.link(conn, a["capture_id"], {"resolution": "magic"})
    with pytest.raises(FS.FeedbackError):
        FS.link(conn, a["capture_id"], {"balance": "100"})
    c = FS.link(conn, a["capture_id"], {"resolution": "experiment", "experiment_id": "EXP-1"}, why="opened a test")
    assert c["resolution"] == "experiment" and c["experiment_id"] == "EXP-1"


# ---------------------------------------------------------------- S6.07
class _Mirror:
    """A fake Notion/Sheets: rows keyed by capture ID (as both real adapters upsert)."""

    def __init__(self, fail=0):
        self.rows, self.fail, self.calls = {}, fail, 0

    def upsert(self, row, ver):
        self.calls += 1
        if self.fail:
            self.fail -= 1
            raise OB.RetryLater("connection reset", after=5)
        self.rows[row["capture_id"]] = {**row, "_ver": ver}
        return row["capture_id"]


def _sync(conn):
    kv_set(conn, "settings", {"feedback_sync": {"enabled": True, "destinations": ["notion"]}})


def test_mirror_rows_carry_links_and_never_secrets_broker_ids_or_held_out_results(tmp_path):
    conn = _db(tmp_path)
    it = FS.capture(conn, "idea", "key sk-abcdefghijklmnop1234 account 12345678 ticket #99887766; holdout came out +0.84R",
                    links={"decision_id": "dec-1", "candidate_id": "win-abc123", "hypothesis": "deal 5551234 was slippage"},
                    now=NOW)
    row = FS.export_row({**it, "_current_note": FS.current_note(conn, it)})
    for k in ("decision_id", "rule_version", "incident_id", "reviewer", "hypothesis", "resolution", "note_version"):
        assert k in row
    blob = json.dumps(row)
    for leak in ("sk-abcdefghijklmnop1234", "12345678", "99887766", "0.84R", "5551234", "win-abc123"):
        assert leak not in blob
    assert row["decision_id"] == "dec-1"
    from src.feedback.adapters import COLUMNS, NotionAdapter
    assert {"decision_id", "hypothesis", "resolution"} <= set(COLUMNS)
    props = NotionAdapter.properties(row, "v1")
    assert props["Decision"]["rich_text"][0]["text"]["content"] == "dec-1"


def test_mirror_reconnect_idempotency_conflict_and_restore(tmp_path):
    conn = _db(tmp_path)
    _sync(conn)
    a = FS.capture(conn, "bug", "chart froze", now=NOW, links={"incident_id": "7"})
    m = _Mirror(fail=2)                                              # the connection drops twice, then comes back
    assert OB.run_once(conn, {"notion": m}, NOW)["retry"] == 1
    assert OB.run_once(conn, {"notion": m}, NOW + timedelta(seconds=6))["retry"] == 1
    assert OB.run_once(conn, {"notion": m}, NOW + timedelta(minutes=10))["sent"] == 1
    assert list(m.rows) == [a["capture_id"]] and m.rows[a["capture_id"]]["incident_id"] == "7"
    # idempotent: queuing the same state again adds nothing; re-sending updates the same row
    assert OB.enqueue_item(conn, FS.get(conn, a["capture_id"]), "created", now=NOW) == 0
    FS.link(conn, a["capture_id"], {"resolution": "fixed"}, why="fixed in the chart code", now=NOW + timedelta(minutes=11))
    OB.run_once(conn, {"notion": m}, NOW + timedelta(minutes=12))
    assert len(m.rows) == 1 and m.rows[a["capture_id"]]["resolution"] == "fixed"
    # conflict: an edit made in the mirror against an old version is queued for you, not applied
    acks = IN.apply(conn, "notion", [{"remote_key": "n-1", "capture_id": a["capture_id"], "status": "Done",
                                      "sync_version": "stale-version"}])
    assert acks[0]["result"] == "conflict" and FS.get(conn, a["capture_id"])["status"] == "new"
    # restore: the mirror is wiped; the local ledger rebuilds it, and a second restore makes no duplicates
    b = FS.capture(conn, "idea", "second note", now=NOW)
    OB.run_once(conn, {"notion": m}, NOW + timedelta(minutes=13))
    m.rows.clear()
    t = NOW + timedelta(hours=1)
    assert OB.restore(conn, "notion", now=t) == 2
    assert OB.restore(conn, "notion", now=t) == 0
    OB.run_once(conn, {"notion": m}, t)
    assert set(m.rows) == {a["capture_id"], b["capture_id"]} and m.rows[a["capture_id"]]["resolution"] == "fixed"


def test_mirror_edits_only_touch_triage_fields_never_decisions(tmp_path):
    conn = _db(tmp_path)
    a = FS.capture(conn, "disagree", "should have been a buy", now=NOW, links={"decision_id": "dec-5"})
    acks = IN.apply(conn, "sheets", [{"remote_key": "s-1", "capture_id": a["capture_id"], "decision_id": "dec-HACK",
                                      "status": "Accepted"}])
    assert acks[0]["result"] == "applied"
    got = FS.get(conn, a["capture_id"])
    assert got["status"] == "accepted" and got["decision_id"] == "dec-5"


# ---------------------------------------------------------------- S6.09
@pytest.mark.parametrize("ctx,cause", [
    ({"outcome_r": -1, "data_incidents": 2}, "data_problem"),
    ({"outcome_r": -1, "fallback_source": True}, "data_problem"),
    ({"outcome_r": -1, "cost_actual_r": 0.35, "cost_assumed_r": 0.05}, "cost_mismatch"),
    ({"outcome_r": -1, "stop_moved_frac": 0.4}, "user_deviation"),
    ({"outcome_r": -1, "entry_diff_r": 0.6}, "user_deviation"),
    ({"outcome_r": -1, "regime_at_decision": "trend", "regime_at_outcome": "range"}, "changed_conditions"),
    ({"outcome_r": -1, "setup_n": 60, "setup_win_rate": 0.45, "loss_streak": 2}, "ordinary_variability"),
    ({"outcome_r": -1, "setup_n": 60, "setup_win_rate": 0.6, "loss_streak": 6}, "unresolved"),
    ({"outcome_r": -1, "setup_n": 5, "setup_win_rate": 0.5}, "unresolved"),
    ({}, "unresolved"),
])
def test_cause_classification(ctx, cause):
    c = EV.classify_cause(ctx)
    assert c["cause"] == cause and c["evidence"]


def test_cause_is_recorded_for_a_review_and_kept(tmp_path):
    conn = _db(tmp_path)
    c = EV.record_cause(conn, "sig-x", {"outcome_r": -1, "data_incidents": 1, "stop_moved_frac": 0.3}, now=NOW)
    assert c["cause"] == "data_problem" and c["supporting"] == ["data_problem", "user_deviation"]
    assert EV.record_cause(conn, "sig-unknown", now=NOW)["cause"] == "unresolved"      # gathers what exists; guesses nothing
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM agent_causes")


# ---------------------------------------------------------------- S6.10
def _valid_request(conn):
    from src.governance import protect as PR
    from tests.test_research_protect import FIELDS, SPEC
    pid = PR.register(conn, SPEC, FIELDS, "user")["prereg_id"]
    sids = []
    for i in range(6):
        sid = f"fail-{i}"
        conn.execute("INSERT INTO agent_causes (cause_id, at, signal_id, cause, supporting_json, evidence_json, classifier) "
                     "VALUES (?, ?, ?, 'cost_mismatch', '[]', '{}', 'test')",
                     (f"c{i}", (NOW + timedelta(days=i)).isoformat(), sid))
        sids.append(sid)
    conn.commit()
    return {"model": "context_model", "trigger": "recurring_failure", "failure_cases": sids,
            "baseline": {"name": "no filter", "metric": 0.01}, "candidate": {"metric": 0.08}, "prereg_id": pid,
            "benefit_after_costs": {"mean": 0.07, "lo": 0.02},
            "rollback": "revert if forward net R over the next 40 trades is below 0.00R"}


def test_retraining_gate_needs_all_five_and_never_a_loss_alone(tmp_path):
    conn = _db(tmp_path)
    EV.ensure(conn)
    req = _valid_request(conn)
    ok = EV.retrain_gate(conn, req, now=NOW)
    assert ok["allowed"] and ok["shared_cause"] == "cost_mismatch"
    loss = EV.retrain_gate(conn, {**req, "trigger": "loss"}, now=NOW)
    assert not loss["allowed"] and "never a reason to retrain" in loss["message"]
    single = EV.retrain_gate(conn, {**req, "failure_cases": req["failure_cases"][:1]}, now=NOW)
    assert not single["allowed"] and not single["checks"]["recurring_failure"]
    for k, bad in (("baseline", {}), ("prereg_id", "nope"), ("benefit_after_costs", {"mean": 0.05, "lo": -0.01}),
                   ("rollback", "revert if bad")):
        r = EV.retrain_gate(conn, {**req, k: bad}, now=NOW)
        assert not r["allowed"], k
    n = conn.execute("SELECT COUNT(*) FROM retrain_requests").fetchone()[0]
    assert n == 7
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE retrain_requests SET allowed = 1")


# ---------------------------------------------------------------- UI
def test_agents_page_shows_blind_checks_and_the_judge_page_saves_one(tmp_path, monkeypatch):
    import src.dashboard.app as APP
    from src.store.db import get_connection
    conn = _db(tmp_path)
    rv = _review(conn, "ui-1")
    monkeypatch.setattr(APP, "_conn", lambda: get_connection(tmp_path / "t.db"))
    monkeypatch.setattr(APP, "DASHBOARD_PASSWORD", None)
    c = APP.app.test_client()
    html = c.get("/agents").get_data(as_text=True)
    assert "Blind checks" in html and f"/agents/judge/{rv['review_id']}" in html and "Not enough data" in html
    page = c.get(f"/agents/judge/{rv['review_id']}").get_data(as_text=True)
    assert "Reviewer A" in page and "Reviewer B" in page
    low = page.lower()
    assert "atlas" not in low.split("<div class=\"screen\">", 1)[1].split("<script", 1)[0].replace("/agents", "")
    r = c.post("/api/atlas/adjudicate", json={"review_id": rv["review_id"], "findings": [
        {"reviewer": "A", "class": "timing", "caught_by_other": True}]}).get_json()
    assert r["ok"] and r["n"] == 1
    assert c.post("/api/atlas/adjudicate", json={"review_id": rv["review_id"], "findings": [
        {"reviewer": "C", "class": "timing"}]}).status_code == 400
    assert f"/agents/judge/{rv['review_id']}" not in c.get("/agents").get_data(as_text=True)
    c.post("/api/settings", json={"atlas": {"reject_sample_rate": 0.9, "reject_max_day": 3}})
    from src.analyst.config import get_settings
    at = get_settings(get_connection(tmp_path / "t.db"))["atlas"]
    assert at["reject_sample_rate"] == 0.5 and at["reject_max_day"] == 3
    ev = c.get("/api/atlas/evaluation?by=setup").get_json()
    assert ev["weighted"]["n"] == 0 and ev["convenience_unweighted"]["n"] == 1    # hand-picked case: shown apart


def test_every_resolved_review_gets_a_cause_once_without_atlas(tmp_path):
    conn = _db(tmp_path)
    _review(conn, "res-1")
    for i, (sid, r) in enumerate([(None, 1.0), (None, -1.0)] * 12 + [("res-1", -1.0)]):
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, created_at, status, resolved_at, net_r, signal_id) "
                     "VALUES (?, 'XAUUSD', 'trend_pullback', 'long', ?, 'resolved', ?, ?, ?)",
                     (f"k{i}", NOW.isoformat(), (NOW + timedelta(hours=i)).isoformat(), r, sid))
    conn.commit()
    ran = OR.run_scheduled(conn, {"atlas": {**OR.DEFAULTS, "enabled": False}}, now=NOW)
    assert ran == ["causes"]
    c = EV.causes(conn)
    assert len(c) == 1 and c[0]["signal_id"] == "res-1" and c[0]["cause"] == "ordinary_variability"
    ctx = json.loads(c[0]["evidence_json"])["context"]
    assert ctx["setup_n"] == 24 and ctx["setup_win_rate"] == 0.5 and ctx["outcome_r"] == -1.0
    assert OR.run_scheduled(conn, {"atlas": {**OR.DEFAULTS, "enabled": False}}, now=NOW) == []
