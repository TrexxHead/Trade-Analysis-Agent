"""Atlas, the independent reviewer: blind first read, plan review, ledger, budget, shadow vs veto, scorecard.

Every model call uses FakeProvider or a patched urlopen: nothing reaches OpenAI (tests/conftest.py enforces it).
"""
import io
import json
import sqlite3
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from src.agents import atlas as A
from src.agents import budget as B
from src.agents import ledger as AL
from src.agents import orchestrator as OR
from src.agents import schema as S
from src.agents import scorecard as SC
from src.agents.providers import FakeProvider, OpenAIProvider, ProviderError
from src.governance import policy as P
from src.store.db import get_connection, kv_set

NOW = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
SETTINGS = {"atlas": {**OR.DEFAULTS}}
GOOD = {"direction": "bullish", "entry_readiness": "incomplete", "evidence": "limited", "execution": "feasible",
        "verdict": "caution", "key_points": ["higher lows on H1"], "objections": ["retest not complete"],
        "missing_evidence": ["forward record"], "summary": "Bullish but early.", "changes": []}


def _bars(n=60, step_h=1, start=2600.0):
    t0 = NOW - timedelta(hours=n * step_h)
    return [{"time": (t0 + timedelta(hours=i * step_h)).isoformat(), "open": start + i, "high": start + i + 2,
             "low": start + i - 2, "close": start + i + 1} for i in range(n)]


def _rep(status=P.WATCH, sid="sig-1", reasons=None):
    d = {"status": status, "label": P.LABEL[status], "tone": P.TONE[status], "signal_id": sid, "decision_id": "dec-1",
         "code": "XAUUSD", "reasons": reasons if reasons is not None else [P.reason("SCOPE_NOT_APPROVED")],
         "actionable": status == P.ELIGIBLE_FOR_REVIEW, "summary": P.LABEL[status]}
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "entry_type": "limit",
            "entry": 2650.0, "stop": 2611.37, "tp1": 2670.0, "tp2": 2680.0, "rr1": 2.0, "score": 72, "confidence": 72,
            "grade": "A", "confluence": ["EMA stack up"], "against": ["RSI stretched"], "trigger": "retest of 2650",
            "invalidation": "H1 close below 2640", "decision": d, "timeframe": "H1"}
    rep = {"code": "XAUUSD", "kind": "Metals", "digits": 2, "price": 2655.0, "atr": 8.0, "exec_tf": "H1", "bias": "Bullish",
           "reads": {"H1": {"close": 2655.0, "ema20": 2648.0, "rsi": 61.0, "adx": 24.0, "direction": "up"}},
           "candidates": [cand], "decision": d}
    return rep, cand


class Env:
    quotes = {"XAUUSD": {"bid": 2654.8, "ask": 2655.2}}
    calendar = []


def _db(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    from src.governance import ledger as GL
    GL.ensure(conn)
    return conn


# ---------------------------------------------------------------- budget
def test_budget_refuses_before_the_cap_and_logs_real_cost(tmp_path):
    conn = _db(tmp_path)
    assert B.cost("gpt-6-luna", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert B.price("made-up-model") == B.UNKNOWN_PRICE
    s = {"atlas": {"monthly_usd": 0.01, "daily_usd": 0.01}}
    B.check(conn, s, 0.005, NOW)
    B.log(conn, 0.009, 1000, 200, NOW)
    with pytest.raises(B.OverBudget):
        B.check(conn, s, 0.005, NOW)
    u = B.usage(conn, NOW)
    assert u["today_calls"] == 1 and u["refused_today"] == 1 and u["month_usd"] == pytest.approx(0.009)
    with pytest.raises(B.OverBudget):
        B.check(conn, {"atlas": {"monthly_usd": 0}}, 0.0001, NOW)


# ---------------------------------------------------------------- provider (urlopen patched, no network)
class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_openai_provider_parses_responses_api(monkeypatch):
    sent = {}

    def fake(req, timeout=None):
        sent["body"] = json.loads(req.data)
        sent["auth"] = req.headers.get("Authorization")
        return _Resp(json.dumps({"model": "gpt-6-luna", "status": "completed",
                                 "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(GOOD)}]}],
                                 "usage": {"input_tokens": 900, "output_tokens": 120,
                                           "input_tokens_details": {"cached_tokens": 600}}}).encode())
    monkeypatch.setattr("urllib.request.urlopen", fake)
    out = OpenAIProvider("gpt-6-luna", key="test-key").complete("sys", "user", schema=S.ASSESSMENT)
    assert out["json"]["direction"] == "bullish" and out["usage"] == {"input": 900, "output": 120, "cached": 600}
    assert sent["body"]["text"]["format"]["type"] == "json_schema" and sent["body"]["text"]["format"]["strict"] is True
    assert sent["body"]["store"] is False and sent["auth"] == "Bearer test-key"


@pytest.mark.parametrize("code,body,kind", [
    (401, {"error": {"type": "invalid_request_error"}}, "auth"),
    (429, {"error": {"type": "insufficient_quota", "code": "credit_balance_exhausted"}}, "quota"),
    (429, {"error": {"type": "rate_limit_error", "code": "rate_limit_exceeded"}}, "rate"),
    (404, {"error": {"code": "model_not_found", "message": "nope"}}, "model"),
])
def test_openai_errors_are_classified(monkeypatch, code, body, kind):
    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(json.dumps(body).encode()))
    monkeypatch.setattr("urllib.request.urlopen", fake)
    with pytest.raises(ProviderError) as e:
        OpenAIProvider("gpt-6-luna", key="k").complete("s", "u")
    assert e.value.kind == kind


def test_no_key_means_no_call(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    conn = _db(tmp_path)
    js, rid, err = A.call(conn, SETTINGS, "test", "hi", S.NOTE)
    assert js is None and "OPENAI_API_KEY" in err
    assert AL.runs(conn)[0]["status"] == "skipped" and not OR.ready(SETTINGS)


# ---------------------------------------------------------------- schema
def test_clean_coerces_labels_and_strips_invented_probabilities():
    c = S.clean({**GOOD, "direction": "moon", "verdict": "yolo",
                 "key_points": ["There is a 73% chance this works", "spread is 12% of the stop"]})
    assert c["direction"] == "unclear" and c["verdict"] == "caution"
    assert S.REDACTED in c["key_points"][0] and c["key_points"][1] == "spread is 12% of the stop"
    assert S.clean("not a dict") is None


# ---------------------------------------------------------------- the review pipeline
def _fake(verdict="caution", direction="bullish"):
    def reply(instr, user):
        return {**GOOD, "verdict": verdict, "direction": direction}
    return FakeProvider(reply)


def test_blind_read_never_sees_koras_plan_and_review_does(tmp_path):
    conn = _db(tmp_path)
    rep, cand = _rep()
    fp = _fake()
    rv = OR.review_candidate(conn, SETTINGS, Env(), rep, {"currencies": ["USD"]}, cand, {"H1": _bars(), "H4": _bars(30, 4)},
                             provider=fp, now=NOW)
    blind, second = fp.calls[0]["user"], fp.calls[1]["user"]
    for leak in ("KORA'S PLAN", "Trend pullback", "EMA stack up", "2611.37", "Bullish", "direction up"):
        assert leak not in blind
    assert "KORA'S PLAN" in second and "YOUR FIRST READ" in second and "Not approved" in second
    assert rv["atlas_available"] == 1 and rv["kora"]["source"] == "engine" and rv["atlas"]["verdict"] == "caution"
    assert rv["agreement"]["blind_agrees"] is True and rv["consolidated"]["label"] == P.LABEL[P.WATCH]
    assert any("Both agents" in x for x in rv["consolidated"]["reasons"])


def test_one_review_per_signal_and_the_ledger_is_append_only(tmp_path):
    conn = _db(tmp_path)
    rep, cand = _rep()
    fp = _fake()
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=fp, now=NOW)
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=fp, now=NOW)
    assert len(fp.calls) == 2                         # blind + review once; the second pass reused the record
    for t in ("agent_reviews", "agent_assessments", "agent_runs"):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(f"DELETE FROM {t}")


def test_shadow_mode_never_changes_a_decision(tmp_path):
    conn = _db(tmp_path)
    rep, cand = _rep(P.ELIGIBLE_FOR_REVIEW, reasons=[])
    rv = OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake("oppose"), now=NOW)
    assert rv["would_veto"] == 1 and cand["decision"]["status"] == P.ELIGIBLE_FOR_REVIEW and cand["decision"]["actionable"]


def test_veto_mode_only_downgrades_eligible_to_watch(tmp_path):
    conn = _db(tmp_path)
    veto = {"atlas": {**OR.DEFAULTS, "mode": "veto"}}
    rep, cand = _rep(P.ELIGIBLE_FOR_REVIEW, reasons=[])
    OR.review_candidate(conn, veto, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake("oppose"), now=NOW)
    d = cand["decision"]
    assert d["status"] == P.WATCH and not d["actionable"] and "AGENT_OBJECTION" in [r["code"] for r in d["reasons"]]
    assert conn.execute("SELECT COUNT(*) FROM gov_decisions WHERE status = ?", (P.WATCH,)).fetchone()[0] == 1
    # support never upgrades a non-eligible setup
    rep2, cand2 = _rep(P.WATCH, sid="sig-2")
    OR.review_candidate(conn, veto, Env(), rep2, {}, cand2, {"H1": _bars()}, provider=_fake("support"), now=NOW)
    assert cand2["decision"]["status"] == P.WATCH


def test_budget_or_outage_leaves_kora_alone(tmp_path):
    conn = _db(tmp_path)
    rep, cand = _rep(P.ELIGIBLE_FOR_REVIEW, reasons=[])
    broke = {"atlas": {**OR.DEFAULTS, "mode": "veto", "monthly_usd": 0.0}}
    rv = OR.review_candidate(conn, broke, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake("oppose"), now=NOW)
    assert rv["atlas_available"] == 0 and cand["decision"]["status"] == P.ELIGIBLE_FOR_REVIEW
    assert "didn't review" in rv["consolidated"]["reasons"][0]
    rep2, cand2 = _rep(P.ELIGIBLE_FOR_REVIEW, sid="sig-9", reasons=[])
    down = FakeProvider(ProviderError("quota", "credit used up"))
    OR.review_candidate(conn, SETTINGS, Env(), rep2, {}, cand2, {"H1": _bars()}, provider=down, now=NOW)
    assert A.paused(conn, NOW + timedelta(minutes=5)) and not A.paused(conn, NOW + timedelta(hours=7))


def test_pick_samples_watchlist_plans_and_skips_closed_markets(tmp_path):
    conn = _db(tmp_path)
    # the random reject sample uses a random salt per database; it is tested on its own in test_atlas_eval, and left
    # on here it would pick a reject about 1 time in 10, making this watchlist test flaky
    s = {"atlas": {**OR.DEFAULTS, "sample_per_day": 1, "reject_sample_rate": 0.0}}
    rep, _ = _rep(P.WATCH, sid="a")
    assert len(OR.pick(conn, s, rep, ["XAUUSD"], NOW)) == 1
    assert OR.pick(conn, s, rep, ["V75"], NOW) == []                       # not on your watchlist: not sampled
    closed, _ = _rep(P.NOT_ELIGIBLE, sid="b", reasons=[P.reason("MARKET_CLOSED")])
    assert OR.pick(conn, s, closed, ["XAUUSD"], NOW) == []
    OR.review_candidate(conn, s, Env(), *(_rep(P.WATCH, sid="c")[i] for i in (0,)), {}, _rep(P.WATCH, sid="c")[1],
                        {"H1": _bars()}, provider=_fake(), now=NOW)
    assert OR.pick(conn, s, _rep(P.WATCH, sid="d")[0], ["XAUUSD"], NOW) == []           # daily sample used up
    assert len(OR.pick(conn, s, _rep(P.ELIGIBLE_FOR_REVIEW, sid="e", reasons=[])[0], ["XAUUSD"], NOW)) == 1   # eligible: always


def test_packets_carry_no_account_details(tmp_path):
    conn = _db(tmp_path)
    kv_set(conn, "account", {"login": 987654321, "balance": 1.51, "equity": 1.51, "server": "DerivSVG-Server"})
    rep, cand = _rep()
    fp = _fake()
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=fp, now=NOW)
    text = " ".join(c["user"] + c["instructions"] for c in fp.calls)
    assert "987654321" not in text and "DerivSVG" not in text and "1.51" not in text


# ---------------------------------------------------------------- scheduled jobs
def test_daily_review_runs_once_in_its_window(tmp_path, monkeypatch):
    conn = _db(tmp_path)
    monkeypatch.setattr(OR, "_local", lambda now: now)         # treat UTC as local for the test
    s = {"atlas": {**OR.DEFAULTS, "daily_time": "21:30", "weekly_council": False}}
    note = {"headline": "Quiet day", "findings": ["nothing resolved"], "concerns": [], "experiments": [
        {"hypothesis": "Gold pullbacks fail in Asia", "test": "split by session", "market": "XAUUSD"}], "questions_for_jowayne": []}
    fp = FakeProvider(note)
    at = NOW.replace(hour=21, minute=40)
    assert OR.run_scheduled(conn, s, at.replace(hour=20), provider=fp) == []
    assert OR.run_scheduled(conn, s, at, provider=fp) == ["daily"]
    assert OR.run_scheduled(conn, s, at + timedelta(minutes=20), provider=fp) == []
    n = AL.notes(conn, "daily")[0]
    assert n["payload"]["headline"] == "Quiet day" and n["payload"]["experiments"][0]["market"] == "XAUUSD"
    assert "DAILY FACTS" in fp.calls[0]["user"]


def test_research_critique_of_a_lab_birth(tmp_path):
    conn = _db(tmp_path)
    s = {"id": "lab1", "code": "CRASH1000", "tf": "M5", "label": "10-bar breakout", "params": {"x": 1}, "born": "2026-12-01",
         "engine_version": "sim-1.0", "evidence": {"holdout": {"n": 108, "expectancy": 0.63}, "holdout_n_eff": 60,
                                                   "holdout_tests": 74, "confidence": 91.0},
         "forward": {"n": 3, "won": 1, "avg_r": -0.2, "loss_streak": 2}}
    fp = FakeProvider({"headline": "Unproven", "findings": [], "concerns": ["74 holdout tests"], "experiments": [],
                       "questions_for_jowayne": []})
    out = OR.critique(conn, SETTINGS, "lab:lab1", OR.lab_facts(s), provider=fp, now=NOW)
    assert out["ok"] and "74 holdout tests" in fp.calls[0]["user"] and "computed by the lab" in fp.calls[0]["user"]


# ---------------------------------------------------------------- scorecard
def test_scorecard_says_not_enough_then_scores_the_veto(tmp_path):
    conn = _db(tmp_path)
    assert "Not enough data yet" in SC.scorecard(conn)["verdict"]
    from src.store.db import _plans_schema
    _plans_schema(conn)
    for i in range(24):
        sid = f"s{i}"
        rep, cand = _rep(P.WATCH, sid=sid)
        verdict = "oppose" if i < 10 else "support"
        OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake(verdict), now=NOW)
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, grade, confidence, entry_type, entry, stop, tp1, "
                     "created_at, status, signal_id, net_r) VALUES (?, 'XAUUSD', 'trend_pullback', 'long', 'A', 70, 'limit', 1, 0, 2, ?, ?, ?, ?)",
                     (sid, NOW.isoformat(), "lost" if i < 10 else "won", sid, -1.0 if i < 10 else 1.5))
    sc = SC.scorecard(conn)
    assert sc["enough"] and sc["veto"]["n"] == 10 and sc["veto"]["sum_r"] == pytest.approx(-10.0)
    assert "avoided 10.0R" in sc["verdict"] and "not proof" in sc["verdict"]


def test_weekly_recap_carries_atlas_council_only_when_it_ran(tmp_path):
    from src.analyst.briefing import _atlas_weekly
    conn = _db(tmp_path)
    start = (NOW - timedelta(days=7)).isoformat()
    assert _atlas_weekly(conn, start) == []
    AL.record_note(conn, "weekly", {"headline": "Gold pullbacks keep failing in Asia", "findings": ["a", "b", "c", "d"],
                                    "concerns": ["stacking"], "experiments": [], "questions_for_jowayne": ["Skip Asia?"]},
                   period="2026-W51", now=NOW)
    out = _atlas_weekly(conn, start)
    assert out[1].startswith("🧠 ATLAS") and len([x for x in out if x.startswith("• ")]) == 4 and "❓ Skip Asia?" in out


def test_today_card_shows_second_opinion_only_in_veto_mode(tmp_path):
    from src.dashboard.today import _second_opinion
    conn = _db(tmp_path)
    rep, cand = _rep(P.ELIGIBLE_FOR_REVIEW, reasons=[])
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake("oppose"), now=NOW)
    assert _second_opinion(conn, SETTINGS, cand) is None
    so = _second_opinion(conn, {"atlas": {**OR.DEFAULTS, "mode": "veto"}}, cand)
    assert so["available"] and so["verdict"] == "oppose" and so["vetoed"] and so["rows"]


def test_agents_page_and_mode_switch_need_a_reason(tmp_path, monkeypatch):
    import src.dashboard.app as APP
    conn = _db(tmp_path)
    rep, cand = _rep()
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": _bars()}, provider=_fake(), now=NOW)
    monkeypatch.setattr(APP, "_conn", lambda: get_connection(tmp_path / "t.db"))
    monkeypatch.setattr(APP, "DASHBOARD_PASSWORD", None)
    c = APP.app.test_client()
    html = c.get("/agents").get_data(as_text=True)
    assert "Side by side" in html and "Not enough data yet" in html and "Trend pullback" in html
    assert c.post("/api/atlas/mode", json={"mode": "veto", "reason": "x"}).status_code == 400
    r = c.post("/api/atlas/mode", json={"mode": "veto", "reason": "testing the veto on gold"}).get_json()
    assert r["ok"] and r["enough_evidence"] is False
    from src.analyst.config import get_settings
    assert get_settings(get_connection(tmp_path / "t.db"))["atlas"]["mode"] == "veto"
    assert AL.notes(get_connection(tmp_path / "t.db"), "mode")[0]["payload"]["reason"] == "testing the veto on gold"
    # settings API never sets the mode, and clamps the caps
    c.post("/api/settings", json={"atlas": {"mode": "shadow", "monthly_usd": 999, "daily_usd": 5}})
    at = get_settings(get_connection(tmp_path / "t.db"))["atlas"]
    assert at["mode"] == "veto" and at["monthly_usd"] == 50.0 and at["daily_usd"] == 5.0


def test_an_earlier_objection_applies_when_the_setup_turns_eligible_in_veto_mode(tmp_path):
    conn = _db(tmp_path)
    veto = {"atlas": {**OR.DEFAULTS, "mode": "veto"}}
    rep, cand = _rep(P.WATCH, sid="later")
    fp = _fake("oppose")
    OR.review_candidate(conn, veto, Env(), rep, {}, cand, {"H1": _bars()}, provider=fp, now=NOW)
    rep2, cand2 = _rep(P.ELIGIBLE_FOR_REVIEW, sid="later", reasons=[])          # same signal, now eligible
    picked = OR.pick(conn, veto, rep2, ["XAUUSD"], NOW)
    assert picked == [cand2]
    OR.review_candidate(conn, veto, Env(), rep2, {}, cand2, {"H1": _bars()}, provider=fp, now=NOW)
    assert cand2["decision"]["status"] == P.WATCH and len(fp.calls) == 2         # no new model calls
    assert OR.pick(conn, SETTINGS, rep2, ["XAUUSD"], NOW) == []                  # shadow: nothing to do
