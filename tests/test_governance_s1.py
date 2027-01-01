"""Brief Step 1: decision dimensions, review policy, authorship, snapshots, reconciliation, alert pause, previews."""
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.agents import ledger as AL
from src.agents import orchestrator as OR
from src.agents import review as RV
from src.agents.providers import FakeProvider, ProviderError
from src.analyst import notify
from src.governance import authorship as AU
from src.governance import decision as DC
from src.governance import gate as G
from src.governance import pause as PZ
from src.governance import policy as P
from src.governance.decision import decide
from src.ops import sandbox as SB
from src.store.db import get_connection, kv_set

NOW = SB.NOW
GOOD = {"direction": "bullish", "entry_readiness": "ready", "evidence": "limited", "execution": "feasible",
        "verdict": "support", "key_points": ["higher lows"], "objections": [], "missing_evidence": [], "summary": "ok",
        "changes": []}


def _inp(**over):
    cand = {"setup": "trend_pullback", "direction": "long", "entry_type": "market", "entry": 2650.0, "stop": 2640.0,
            "tp1": 2670.0, "confidence": 72, "sizing": {"tradable": True}}
    inp = {"now": NOW, "code": "XAUUSD", "kind": "Metals", "gov": {}, "source": "mt5", "service_age_s": 30, "interval_s": 900,
           "quote": {"bid": 2650.0, "ask": 2650.4, "price": 2650.2, "updated_at": (NOW - timedelta(seconds=20)).isoformat()},
           "bar_time": (NOW - timedelta(minutes=30)).isoformat(), "tf_minutes": 60, "market_open": True,
           "account": {"mode": "live", "age_s": 30, "reading_demo_only": False}, "positions": [],
           "calendar": {"age_h": 2, "next_high_min": None}, "cand": cand,
           "scope": {"scope": SB.SCOPE, "state": P.APPROVED, "problems": [], "exception": None, "playbook_off": False},
           "signal": {"signal_id": "s1", "valid_until": (NOW + timedelta(hours=1)).isoformat()},
           "calibrated_at": (NOW - timedelta(days=2)).isoformat(), "limits": {}, "review": {"required": False, "mode": "shadow"}}
    inp.update(over)
    return inp


# ------------------------------------------------------------------ S1.06 / S1.07 dimensions and no bypass
def test_every_reason_code_lands_in_one_dimension_and_derives_the_status():
    assert set(P.R) == set(P.DIMENSION_OF)
    for code in P.R:
        rs = [P.reason(code)]
        dims = DC.dimensions(rs)
        assert DC.derive(dims, True) == P.worst(rs, P.ELIGIBLE_FOR_REVIEW), code
        assert dims[P.DIMENSION_OF[code]]["codes"] == [code]


def test_random_combinations_never_bypass_a_blocker():
    rnd = random.Random(11)
    codes = list(P.R)
    for _ in range(500):
        rs = [P.reason(c) for c in rnd.sample(codes, rnd.randint(1, 5))]
        st = DC.derive(DC.dimensions(rs), True)
        assert st != P.ELIGIBLE_FOR_REVIEW
        assert P.SEVERITY[st] == min(P.SEVERITY[r["status"]] for r in rs)


def test_high_score_votes_and_returns_cannot_override_a_hard_failure():
    cand = {"setup": "trend_pullback", "direction": "long", "entry_type": "market", "entry": 2650.0, "stop": 2640.0,
            "tp1": 2750.0, "confidence": 99, "grade": "A", "rr1": 10, "sizing": {"tradable": True}}
    review = {"required": True, "mode": "veto", "present": True, "available": True, "independent": True,
              "would_veto": False, "conflict": "none"}          # both agents happy
    d = decide(_inp(cand=cand, review=review, quote={"bid": 2650, "ask": 2650.4, "price": 2650.2,
                                                       "updated_at": (NOW - timedelta(hours=2)).isoformat()}))
    assert d["status"] == P.DATA_UNAVAILABLE and not d["actionable"]
    assert d["dimensions"]["feed"]["state"] == P.DATA_UNAVAILABLE and d["dimensions"]["review"]["state"] == "OK"
    assert decide(_inp(cand=cand, review=review))["actionable"]       # same candidate, fresh quote: fine


def test_dimensions_are_persisted_and_old_rows_stay_readable(tmp_path):
    from src.governance import ledger as GL
    conn = get_connection(tmp_path / "d.db")
    GL.ensure(conn)
    d = GL.record_decision(conn, {**decide(_inp(source="sim")), "signal_id": None})
    row = GL.decisions(conn, limit=1)[0]
    assert row["dimensions"]["feed"]["state"] == P.DATA_UNAVAILABLE and "dimensions_derived" not in row
    conn.execute("INSERT INTO gov_decisions (decision_id, code, status, reasons_json, evaluated_at, policy_version, engine_version) "
                 "VALUES ('old', 'XAUUSD', 'WATCH', ?, ?, 'P0', 'legacy')", ('[{"code": "SCOPE_NOT_APPROVED", "status": "WATCH"}]',
                                                                          (NOW - timedelta(days=9)).isoformat()))
    old = [r for r in GL.decisions(conn, limit=5) if r["decision_id"] == "old"][0]
    assert old["dimensions_derived"] and old["dimensions"]["maturity"]["codes"] == ["SCOPE_NOT_APPROVED"]
    assert d["recorded"]


# ------------------------------------------------------------------ S1.05 review policy
@pytest.mark.parametrize("review,code", [
    ({"required": True, "mode": "shadow", "present": False}, "REVIEW_UNAVAILABLE"),
    ({"required": True, "mode": "shadow", "present": True, "available": False, "state": "unavailable:timeout"}, "REVIEW_UNAVAILABLE"),
    ({"required": True, "mode": "shadow", "present": True, "available": True, "expired": True}, "REVIEW_UNAVAILABLE"),
    ({"required": True, "mode": "shadow", "present": True, "available": True, "independent": False}, "REVIEW_NOT_INDEPENDENT"),
    ({"required": False, "mode": "veto", "present": True, "available": True, "conflict": "critical"}, "REVIEW_CONFLICT"),
    ({"required": False, "mode": "veto", "present": True, "available": True, "would_veto": True, "objection": "x"}, "AGENT_OBJECTION"),
])
def test_review_gates_downgrade_to_watch(review, code):
    d = decide(_inp(review=review))
    assert d["status"] == P.WATCH and code in d["blockers"] and d["dimensions"]["review"]["state"] == P.WATCH


def test_shadow_never_changes_a_decision_and_missing_review_is_not_agreement():
    for rv in ({"required": False, "mode": "shadow", "present": False},
               {"required": False, "mode": "shadow", "present": True, "available": True, "conflict": "critical", "would_veto": True}):
        assert decide(_inp(review=rv))["actionable"]
    ok = decide(_inp(review={"required": True, "mode": "shadow", "present": True, "available": True, "independent": True}))
    assert ok["actionable"] and ok["dimensions"]["review"]["state"] == "OK"


# ------------------------------------------------------------------ S1.02 authorship
def test_reviewer_routing_and_append_only_authorship(tmp_path):
    conn = get_connection(tmp_path / "a.db")
    assert AU.get(conn, "trend_pullback|XAUUSD")["author"] == "kora"
    assert AU.get(conn, "my:abc|XAUUSD")["author"] == "jowayne"
    assert AU.get(conn, "my:lab1|XAUUSD", {"lab1"})["author"] == "kora"
    AU.record(conn, "my:x|XAUUSD", "atlas", note="Atlas tuned the stop")
    plan = AU.reviewer_plan(AU.get(conn, "my:x|XAUUSD"))
    assert plan["atlas_independent"] is False and plan["challenger"] == "kora" and plan["evaluator"] == "evaluator"
    AU.record(conn, "my:x|XAUUSD", "kora", ["atlas"])
    both = AU.reviewer_plan(AU.get(conn, "my:x|XAUUSD"))
    assert both["needs_separate_human_review"] and not both["atlas_independent"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM gov_authorship")


# ------------------------------------------------------------------ S1.03 / S1.04 / S6.01 snapshots and reconciliation
def _review_env(tmp_path, approve=True):
    conn = SB.env_db(tmp_path / "r.db", NOW, approve=approve)
    env = G.Env.load(conn, source="mt5", now=NOW)
    rep, cand = SB.report(), None
    cand = rep["candidates"][0]
    G.evaluate_report(env, rep, SB.META, SB.last_bar(NOW))
    bars = {"H1": SB.trend_bars(60, 60, NOW), "H4": SB.trend_bars(40, 240, NOW)}
    return conn, env, rep, cand, bars


def test_both_agents_assess_the_same_immutable_snapshot_with_metadata(tmp_path):
    conn, env, rep, cand, bars = _review_env(tmp_path)
    st = {"atlas": {**OR.DEFAULTS}}
    rv = OR.review_candidate(conn, st, env, rep, SB.META, cand, bars, provider=FakeProvider(GOOD), now=NOW)
    rows = [dict(r) for r in conn.execute("SELECT * FROM agent_assessments WHERE signal_id = ? ORDER BY at, rowid",
                                          (cand["decision"]["signal_id"],))]
    assert {r["agent"] for r in rows} == {"kora", "atlas"} and len({r["snapshot_id"] for r in rows}) == 1
    snap = AL.snapshot(conn, rows[0]["snapshot_id"])
    assert snap and snap["redaction_version"] == "r1" and "MARKET XAUUSD" in snap["packet"]
    atlas_rows = [r for r in rows if r["agent"] == "atlas"]
    assert all(r["prompt_version"].startswith("p-") and r["latency_ms"] is not None and r["expires_at"] for r in atlas_rows)
    assert rows[0]["agent"] == "kora" and rows[0]["missing_json"]
    assert rv["kora_logged_at"] < rv["atlas_done_at"]                     # Kora's view logged before Atlas's critique
    assert rv["independent"] == 1 and rv["review_state"] == "available"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE agent_snapshots SET packet = 'x'")


def test_redaction_failure_means_nothing_is_sent(tmp_path, monkeypatch):
    conn, env, rep, cand, bars = _review_env(tmp_path)
    from src.agents import context as CX
    real = CX.market
    monkeypatch.setattr(CX, "market", lambda *a, **k: real(*a, **k) + "\nAccount balance: 1000")
    fp = FakeProvider(GOOD)
    rv = OR.review_candidate(conn, {"atlas": {**OR.DEFAULTS}}, env, rep, SB.META, cand, bars, provider=fp, now=NOW)
    assert fp.calls == [] and rv["review_state"] == "unavailable:redaction" and not rv["atlas_available"]


def test_timeout_is_an_unavailable_review_and_blocks_only_when_required(tmp_path):
    conn, env, rep, cand, bars = _review_env(tmp_path)
    st = {"atlas": {**OR.DEFAULTS, "required": True}}
    rv = OR.review_candidate(conn, st, env, rep, SB.META, cand, bars,
                             provider=FakeProvider(ProviderError("timeout", "no answer")), now=NOW)
    assert rv["review_state"] == "unavailable:timeout" and "agree" not in (rv["consolidated"].get("summary") or "").lower()
    env2 = G.Env.load(conn, settings={**env.settings, **st}, source="mt5", now=NOW + timedelta(minutes=1))
    rep2 = SB.report()
    G.evaluate_report(env2, rep2, SB.META, SB.last_bar(NOW))
    assert "REVIEW_UNAVAILABLE" in rep2["candidates"][0]["decision"]["blockers"]
    env3 = G.Env.load(conn, settings={**env.settings, "atlas": {**OR.DEFAULTS}}, source="mt5", now=NOW + timedelta(minutes=1))
    rep3 = SB.report()
    G.evaluate_report(env3, rep3, SB.META, SB.last_bar(NOW))
    assert rep3["candidates"][0]["decision"]["actionable"]                # not required: Kora's decision stands


def test_classification_routes_disagreements():
    d = {"status": P.ELIGIBLE_FOR_REVIEW, "reasons": [], "dimensions": DC.dimensions([])}
    kora = {"direction": "bullish", "entry_readiness": "ready", "evidence": "limited", "execution": "feasible", "verdict": "support"}
    atlas = {**kora, "execution": "infeasible", "evidence": "insufficient", "verdict": "oppose"}
    agree = RV.compare(kora, atlas, {"direction": "bearish"})
    c = RV.classify(d, kora, atlas, {"direction": "bearish"}, agree)
    kinds = {i["field"]: (i["kind"], i["route"], i["resolved"]) for i in c["items"]}
    assert kinds["direction"] == ("critical", "blocked_review", False) and c["critical"]
    assert kinds["execution"] == ("factual", "source_verification", True)          # the data settles it
    assert kinds["evidence"][1] == "research"
    w = RV.classify({**d, "status": P.WATCH}, kora, atlas, {"direction": "bearish"}, agree)
    assert not w["critical"]                                                         # not eligible: research, not a block


# ------------------------------------------------------------------ S1.09 - S1.11 pause
def test_pause_persists_across_restart_and_emergency_needs_the_hub(tmp_path):
    p = tmp_path / "p.db"
    conn = get_connection(p)
    PZ.pause(conn, PZ.GLOBAL, "NFP week", actor="user", kind="emergency", now=NOW)
    conn.close()
    conn = get_connection(p)                                               # restart
    assert PZ.blocking(conn, "trend_pullback|XAUUSD", "XAUUSD", NOW)
    with pytest.raises(PZ.PauseError):
        PZ.resume(conn, PZ.GLOBAL, "done now please", actor="telegram", now=NOW)
    with pytest.raises(PZ.PauseError):
        PZ.resume(conn, PZ.GLOBAL, "ok", actor="user", now=NOW)
    PZ.resume(conn, PZ.GLOBAL, "NFP is out, re-checked everything", actor="user", now=NOW + timedelta(hours=1))
    assert not PZ.blocking(conn, None, "XAUUSD", NOW + timedelta(hours=1))
    PZ.pause(conn, "code:XAUUSD", "gold only", actor="telegram", now=NOW)
    assert PZ.blocking(conn, None, "XAUUSD", NOW) and not PZ.blocking(conn, None, "XAGUSD", NOW)
    PZ.resume(conn, "code:XAUUSD", "fine", actor="telegram", now=NOW)
    with pytest.raises(PZ.PauseError):
        PZ.pause(conn, PZ.GLOBAL, "x", actor="telegram", kind="emergency")
    hist = PZ.history(conn)
    assert sorted(h["action"] for h in hist) == ["pause", "pause", "resume", "resume"] and all(h["cause"] for h in hist)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM gov_pause_events")


def _svc(tmp_path, monkeypatch, sent):
    from src.analyst import service as S
    svc = S.KoraService.__new__(S.KoraService)
    svc.conn = get_connection(tmp_path / "svc.db")
    monkeypatch.setattr(notify, "channels", lambda: ["telegram"])
    monkeypatch.setattr(notify, "in_quiet_hours", lambda n, now=None: False)
    monkeypatch.setattr(notify, "send", lambda text, title="", html=None, photo=None: sent.append(html or text) or True)
    return svc


def _eligible(code="XAUUSD", expires=None):
    r = {"code": code, "digits": 2, "bias": "Bullish", "regime": {"primary": "Trending"}, "alignment": "3/4", "atr": 5}
    c = {"setup": "pb", "setup_name": "Pullback", "direction": "long", "grade": "A", "confidence": 80, "rating": 8,
         "timeframe": "H1", "entry": 100.0, "entry_type": "limit", "stop": 99.0, "tp1": 102.0, "tp2": 103.0, "rr1": 2.0,
         "rr2": 3.0, "confluence": ["x"], "against": [], "invalidation": "y", "calibration": {"note": ""},
         "decision": {"status": "ELIGIBLE_FOR_REVIEW", "actionable": True, "scope": "pb|" + code, "expires_at": expires}}
    r["candidates"] = [c]
    return r, c


def test_paused_after_enqueue_holds_the_alert_and_logs_it(tmp_path, monkeypatch):
    from src.analyst.config import get_settings
    from src.store.db import kv_get
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    st = get_settings(svc.conn)
    st["notify"]["snapshots"] = False
    svc._pending_alerts = []
    r, c = _eligible()
    svc.maybe_alert(r, c, st)                    # queued (focused mode)
    PZ.pause(svc.conn, PZ.GLOBAL, "stepping away", actor="user")
    svc.flush_setup_alerts(st)
    assert sent == [] and "paused" in kv_get(svc.conn, "alerts_held")[-1]["why"]
    PZ.resume(svc.conn, PZ.GLOBAL, "back now", actor="user")
    svc._pending_alerts = []
    r, c = _eligible()
    svc.maybe_alert(r, c, st)
    svc.flush_setup_alerts(st)
    assert len(sent) == 1


def test_expired_queued_alert_stays_expired_after_a_resume(tmp_path, monkeypatch):
    from src.analyst.config import get_settings
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    st = get_settings(svc.conn)
    st["notify"]["snapshots"] = False
    PZ.pause(svc.conn, PZ.GLOBAL, "break", actor="user")
    svc._pending_alerts = []
    r, c = _eligible(expires=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    svc.maybe_alert(r, c, st)
    PZ.resume(svc.conn, PZ.GLOBAL, "resume", actor="user")
    svc.flush_setup_alerts(st)
    assert sent == []


def test_position_warnings_keep_coming_during_a_pause(tmp_path, monkeypatch):
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    PZ.pause(svc.conn, PZ.GLOBAL, "everything quiet please", actor="user", kind="emergency")
    pos = {"id": "p1", "code": "XAUUSD", "symbol": "XAUUSD", "direction": "long", "volume": 0.01, "open_price": 2650.0,
           "current_price": 2661.0, "stop_loss": 2640.0, "take_profit": 2680.0, "pnl": 11.0, "open_time": "2026-12-16T10:00:00+00:00"}
    kv_set(svc.conn, "positions", [pos])
    svc.watch_positions()
    assert sent, "position warnings must not be paused"


def test_recheck_at_send_time_blocks_when_a_gate_now_fails(tmp_path, monkeypatch):
    """A queued alert whose market went stale before sending is held (blockers re-run at the moment of delivery);
    the same alert with nothing changed goes out (the re-check isn't simply blocking everything)."""
    from src.analyst import service as S
    from src.analyst.config import get_settings
    monkeypatch.setattr(S, "now", lambda: NOW + timedelta(minutes=1))

    def run(stale: bool, sub: str):
        sent = []
        (tmp_path / sub).mkdir()
        svc = _svc(tmp_path / sub, monkeypatch, sent)
        svc.conn = SB.env_db(tmp_path / sub / "e.db", NOW)
        svc.gov_env = G.Env.load(svc.conn, source="mt5", now=NOW)
        st = get_settings(svc.conn)
        st["notify"]["snapshots"] = False
        rep = SB.report()
        G.evaluate_report(svc.gov_env, rep, SB.META, SB.last_bar(NOW))
        cand = rep["candidates"][0]
        rep.update({"bias": "Bullish", "regime": {"primary": "Trending"}, "alignment": "3/4"})
        cand.update({"rating": 8, "rr2": 3.0, "confluence": ["x"], "against": [], "invalidation": "y", "calibration": {"note": ""}})
        assert cand["decision"]["actionable"], cand["decision"]["reasons"]
        svc._pending_alerts = []
        svc.maybe_alert(rep, cand, st)
        if stale:
            svc.conn.execute("UPDATE quotes SET updated_at = ?", ((NOW - timedelta(hours=3)).isoformat(),))
            svc.conn.commit()
        svc.flush_setup_alerts(st)
        return sent

    assert len(run(False, "fresh")) == 1
    assert run(True, "stale") == []


# ------------------------------------------------------------------ S1.08 previews and chat
def test_unapproved_levels_never_in_a_preview():
    rep = {"code": "XAUUSD", "digits": 2}
    c = {"direction": "long", "setup_name": "Pullback", "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0}
    d = {"expires_at": "2026-12-16T15:00:00+00:00"}
    msg = notify.exception_watch_message(rep, c, d, {"notify": {}})
    assert "2650" not in msg and "2640" not in msg and "Hypothetical" in msg
    opt = notify.exception_watch_message(rep, c, d, {"notify": {"unapproved_levels": True}})
    head = "\n".join(opt.split("\n")[:2])
    assert "2650" not in head and "Hypothetical, not approved: entry 2650.00" in opt


def test_chat_and_tutor_label_unapproved_levels():
    from src.governance import presentation as PR
    blocked = {"levels_text": "Buy limit 2650 · SL 2640 · TP1 2670", "decision": {"actionable": False, "label": "Watch only",
                                                                                  "reasons": [{"message": "Not approved"}]}}
    assert PR.levels_for_chat(blocked).startswith("HYPOTHETICAL, not approved")
    assert PR.hypothetical_prefix(blocked["decision"]).startswith("Hypothetical study only")
    assert PR.hypothetical_prefix({"actionable": True}) == ""
    from src.dashboard.app import _decision_packet
    assert _decision_packet({"status": "WATCH", "actionable": False})["levels_policy"]
    assert _decision_packet({"status": "ELIGIBLE_FOR_REVIEW", "actionable": True})["levels_policy"] is None


# ------------------------------------------------------------------ S1.12 surfaces agree
def test_hub_telegram_and_brief_read_the_same_attached_decision(tmp_path, monkeypatch):
    from src.analyst import briefing as BR
    from src.dashboard import today as TD
    conn = SB.env_db(tmp_path / "s.db", NOW, approve=False)
    env = G.Env.load(conn, source="mt5", now=NOW)
    rep = SB.report()
    G.evaluate_report(env, rep, SB.META, SB.last_bar(NOW))
    cand = rep["candidates"][0]
    d = cand["decision"]
    assert d["status"] == P.WATCH
    card = TD.card(conn, {**rep, "name": "Gold"}, cand, {}, {}, None, NOW)
    assert card["decision"]["status"] == d["status"]
    assert G.decision_for_candidate(conn, rep, cand)["status"] == d["status"]          # what briefs and Telegram call
    from src.analyst import telegram_bot as TB
    assert P.LABEL[d["status"]] in TB._decision_line(cand)


def test_pause_api_and_approvals_page(tmp_path, monkeypatch):
    import src.dashboard.app as A
    db = tmp_path / "ui.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    c = A.app.test_client()
    assert c.post("/api/pause", data="x").status_code == 415                       # JSON only
    r = c.post("/api/pause", json={"action": "pause", "kind": "emergency", "reason": "CPI day, stepping away"})
    assert r.get_json()["ok"]
    page = c.get("/governance").get_data(as_text=True)
    assert "Emergency pause" in page and "Pause history" in page
    bad = c.post("/api/pause", json={"action": "resume", "reason": "ok"})
    assert bad.status_code == 409                                                    # emergency needs a real reason
    assert c.post("/api/pause", json={"action": "resume", "reason": "CPI out, checked the board"}).get_json()["ok"]
    from src.analyst import telegram_bot as TB
    monkeypatch.setattr(TB, "_conn", lambda: get_connection(db))
    assert "paused" in TB.cmd_pause("lunch").lower() and "resumed" in TB.cmd_resume("back").lower()


def test_require_review_switch_is_audited(tmp_path, monkeypatch):
    import src.dashboard.app as A
    db = tmp_path / "rq.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    c = A.app.test_client()
    assert c.post("/api/atlas/required", json={"required": True, "reason": "short"}).status_code == 400
    assert c.post("/api/atlas/required", json={"required": True, "reason": "want a second pair of eyes"}).get_json()["required"]
    from src.store.db import kv_get
    conn = get_connection(db)
    assert kv_get(conn, "settings")["atlas"]["required"] is True
    assert AL.notes(conn, "required")[0]["payload"]["to"] is True
    assert "Require an independent review" in c.get("/agents").get_data(as_text=True)
