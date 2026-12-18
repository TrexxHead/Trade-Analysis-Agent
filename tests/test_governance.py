"""Policy P1: lifecycle + human approval, fail-closed decisions, the append-only ledger."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.governance import evidence as EV
from src.governance import gate as G
from src.governance import ledger as L
from src.governance import lifecycle as LC
from src.governance import policy as P
from src.governance.decision import decide
from src.sim.engine import ENGINE_VERSION
from src.store.db import get_connection, kv_set, upsert_quotes

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)      # a Wednesday, markets open
SCOPE = "trend_pullback|XAUUSD"


def _conn(tmp_path):
    c = get_connection(tmp_path / "g.db")
    L.ensure(c)
    return c


def _seed_outcomes(conn, setup="trend_pullback", code="XAUUSD", rs=None, engine=ENGINE_VERSION, start=None, tag="k"):
    # NB +0.375R over 40 trades ([1.8, -1.05] * 20) does NOT qualify: its 95% lower bound is below zero.
    rs = rs if rs is not None else [1.8, 1.8, -1.05] * 14   # 42 outcomes, +0.85R net mean
    for i, r in enumerate(rs):
        t = ((start or NOW - timedelta(days=60)) + timedelta(hours=i)).isoformat()
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, entry_type, entry, stop, tp1, created_at, status, "
                     "result_r, engine_version, net_r, net_r_severe, cost_known, exit_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"{tag}{setup}{i}{engine}", code, setup, "long", "market", 100, 99, 102, t, "won" if r > 0 else "lost", r,
                      engine, r, r - 0.1, 1, t))
    conn.commit()


def _approve(conn, scope=SCOPE):
    rep = LC.qualify(conn, scope, NOW)
    assert rep["qualifies"], rep["failed"]
    LC.approve(conn, scope, "reviewed the forward record", now=NOW)


def _good_input(**over):
    cand = {"setup": "trend_pullback", "direction": "long", "entry_type": "market", "entry": 2650.0, "stop": 2640.0,
            "tp1": 2670.0, "confidence": 72, "sizing": {"tradable": True}}
    inp = {"now": NOW, "code": "XAUUSD", "kind": "Metals", "gov": {}, "source": "mt5", "service_age_s": 30, "interval_s": 900,
           "quote": {"bid": 2650.0, "ask": 2650.4, "price": 2650.2, "updated_at": (NOW - timedelta(seconds=20)).isoformat()},
           "bar_time": (NOW - timedelta(minutes=30)).isoformat(), "tf_minutes": 60, "market_open": True,
           "account": {"mode": "live", "age_s": 30, "reading_demo_only": False}, "positions": [],
           "calendar": {"age_h": 2, "next_high_min": None}, "cand": cand,
           "scope": {"scope": SCOPE, "state": P.APPROVED, "problems": [], "exception": None, "playbook_off": False},
           "signal": {"signal_id": "s1", "valid_until": (NOW + timedelta(hours=1)).isoformat()},
           "calibrated_at": (NOW - timedelta(days=2)).isoformat(), "limits": {}}
    for k, v in over.items():
        if k in cand and k not in inp:
            cand[k] = v
        else:
            inp[k] = v
    return inp


# ------------------------------------------------------------------ pure decision gates
def test_fully_passing_candidate_is_eligible_for_review():
    d = decide(_good_input())
    assert d["status"] == P.ELIGIBLE_FOR_REVIEW and d["actionable"] and d["blockers"] == []
    assert d["policy_version"] == P.POLICY_VERSION and d["engine_version"] == ENGINE_VERSION


@pytest.mark.parametrize("over,code,status", [
    ({"source": "sim"}, "DATA_SIMULATED", P.DATA_UNAVAILABLE),
    ({"quote": None}, "DATA_NO_QUOTE", P.DATA_UNAVAILABLE),
    ({"quote": {"bid": 2650, "ask": 2650.4, "price": 2650.2, "updated_at": (NOW - timedelta(hours=1)).isoformat()}}, "DATA_STALE_QUOTE", P.DATA_UNAVAILABLE),
    ({"bar_time": (NOW - timedelta(hours=10)).isoformat()}, "DATA_STALE_BARS", P.DATA_UNAVAILABLE),
    ({"service_age_s": 7200}, "DATA_SERVICE_STALE", P.DATA_UNAVAILABLE),
    ({"market_open": False}, "MARKET_CLOSED", P.NOT_ELIGIBLE),
    ({"gov": {"kill_switch": True}}, "KILL_SWITCH", P.NOT_ELIGIBLE),
    ({"signal": {"signal_id": "s1", "valid_until": (NOW - timedelta(minutes=1)).isoformat()}}, "SIGNAL_EXPIRED", P.EXPIRED),
    ({"quote": {"bid": 2639.0, "ask": 2639.4, "price": 2639.2, "updated_at": NOW.isoformat()}}, "PRICE_THROUGH_STOP", P.INVALIDATED),
    ({"quote": {"bid": 2655.0, "ask": 2655.4, "price": 2655.2, "updated_at": NOW.isoformat()}}, "LATE_ENTRY", P.NOT_ELIGIBLE),
    ({"stop": 2660.0}, "GEOMETRY_INVALID", P.INVALIDATED),
    ({"scope": {"scope": SCOPE, "state": P.SHADOW, "problems": [], "exception": None}}, "SCOPE_NOT_APPROVED", P.WATCH),
    ({"scope": {"scope": SCOPE, "state": P.QUARANTINED, "problems": []}}, "SCOPE_QUARANTINED", P.NOT_ELIGIBLE),
    ({"scope": {"scope": SCOPE, "state": P.APPROVED, "problems": ["APPROVAL_EXPIRED"]}}, "APPROVAL_EXPIRED", P.WATCH),
    ({"scope": {"scope": SCOPE, "state": P.APPROVED, "problems": [], "playbook_off": True}}, "SCOPE_OFF", P.NOT_ELIGIBLE),
    ({"confidence": 40}, "CONFIRMATION_INCOMPLETE", P.WAIT_FOR_CONFIRMATION),
    ({"quote": {"price": 2650.2, "updated_at": NOW.isoformat()}}, "COST_UNKNOWN", P.NOT_ELIGIBLE),
    ({"quote": {"bid": 2650.0, "ask": 2653.0, "price": 2651.5, "updated_at": NOW.isoformat()}}, "COST_SPREAD_HIGH", P.NOT_ELIGIBLE),
    ({"tp1": 2659.0}, "COST_RR_TOO_LOW", P.NOT_ELIGIBLE),
    ({"sizing": {"tradable": None}}, "SIZE_UNKNOWN", P.NOT_ELIGIBLE),
    ({"sizing": {"tradable": False, "reason": "Min lot risks $4 - above your 3% ceiling"}}, "SIZE_MIN_LOT_EXCEEDS_CAP", P.NOT_ELIGIBLE),
    ({"sizing": {"tradable": False, "reason": "Needs $40 margin but only $2 is free"}}, "MARGIN_INSUFFICIENT", P.NOT_ELIGIBLE),
    ({"account": {"mode": None}}, "ACCOUNT_UNKNOWN", P.NOT_ELIGIBLE),
    ({"account": {"mode": "live", "age_s": 30, "reading_demo_only": True}}, "ACCOUNT_DEMO_ONLY", P.NOT_ELIGIBLE),
    ({"account": {"mode": "live", "age_s": 5000}}, "ACCOUNT_STALE", P.NOT_ELIGIBLE),
    ({"positions": [{"code": "XAUUSD", "direction": "sell", "acct_kind": "live"}]}, "RISK_EXISTING_POSITION", P.NOT_ELIGIBLE),
    ({"positions": [{"code": "XAGUSD", "direction": "buy", "acct_kind": "live"}]}, "RISK_CORRELATED", P.NOT_ELIGIBLE),
    ({"calendar": {"age_h": 80}}, "CALENDAR_STALE", P.NOT_ELIGIBLE),
    ({"calendar": {"age_h": 1, "next_high_min": 20, "next_high_title": "USD CPI"}}, "NEWS_IMMINENT", P.NOT_ELIGIBLE),
    ({"cand_variant": True}, "VARIANT_UNVALIDATED", P.WATCH),
])
def test_each_hard_gate_blocks(over, code, status):
    if over.pop("cand_variant", None):
        inp = _good_input()
        inp["cand"]["variant"] = "precision"
    else:
        inp = _good_input(**over)
    d = decide(inp)
    assert code in [r["code"] for r in d["reasons"]], d["reasons"]
    assert d["status"] == status and not d["actionable"]


def test_unapproved_exception_is_watch_only():
    d = decide(_good_input(scope={"scope": SCOPE, "state": P.SHADOW, "problems": [], "exception": "2026-12-30T00:00:00+00:00"}))
    assert d["status"] == P.WATCH and "EXCEPTION_WATCH_ONLY" in [r["code"] for r in d["reasons"]]


def test_synthetics_skip_the_news_calendar_but_nothing_else():
    d = decide(_good_input(code="CRASH1000", kind="Synthetics", calendar={"age_h": None}))
    assert "CALENDAR_STALE" not in [r["code"] for r in d["reasons"]]


def test_every_blocker_is_listed_not_just_the_worst():
    d = decide(_good_input(source="sim", sizing={"tradable": None}, account={"mode": None}))
    codes = {r["code"] for r in d["reasons"]}
    assert {"DATA_SIMULATED", "SIZE_UNKNOWN", "ACCOUNT_UNKNOWN"} <= codes and d["status"] == P.DATA_UNAVAILABLE


def test_settings_cannot_loosen_past_hard_floors():
    assert P.setting({"max_quote_age_s": 99999}, "max_quote_age_s") == 900
    assert P.setting({"max_spread_frac": 5}, "max_spread_frac") == 0.35
    assert P.setting({"min_net_rr": 0}, "min_net_rr") == 0.8


def test_no_setup_is_its_own_status():
    inp = _good_input()
    inp.pop("cand")
    assert decide(inp)["status"] == P.NO_SETUP


def test_decide_is_deterministic():
    assert decide(_good_input()) == decide(_good_input())


# ------------------------------------------------------------------ lifecycle + approval
def test_nothing_without_evidence_can_be_approved(tmp_path):
    conn = _conn(tmp_path)
    assert LC.state(conn, SCOPE)["state"] == P.SHADOW
    rep = LC.qualify(conn, SCOPE, NOW)
    assert not rep["qualifies"] and "0/30" in rep["failed"][0]
    with pytest.raises(ValueError, match="QUALIFIED"):
        LC.approve(conn, SCOPE, "please", now=NOW)


def test_legacy_outcomes_never_count(tmp_path):
    conn = _conn(tmp_path)
    _seed_outcomes(conn, engine=None)                     # 42 great-looking legacy rows
    rep = EV.report(conn, SCOPE)
    assert rep["n"] == 0 and rep["legacy_incompatible"] == 42 and not rep["qualifies"]


def test_qualify_then_human_approval(tmp_path):
    conn = _conn(tmp_path)
    _seed_outcomes(conn)
    rep = LC.qualify(conn, SCOPE, NOW)
    assert rep["qualifies"] and LC.state(conn, SCOPE, NOW)["state"] == P.QUALIFIED
    with pytest.raises(PermissionError):
        LC.approve(conn, SCOPE, "auto", actor="kora", now=NOW)
    LC.approve(conn, SCOPE, "reviewed", now=NOW)
    st = LC.state(conn, SCOPE, NOW)
    assert st["state"] == P.APPROVED and st["approval"]["actor"] == "user" and st["approval"]["expires_at"]
    assert LC.approval_problems(conn, SCOPE, now=NOW) == []
    assert "APPROVAL_EXPIRED" in LC.approval_problems(conn, SCOPE, now=NOW + timedelta(days=P.APPROVAL_MAX_DAYS + 1))


def test_weak_or_unstable_records_do_not_qualify(tmp_path):
    conn = _conn(tmp_path)
    _seed_outcomes(conn, rs=[1.0, -1.0] * 20)                       # zero mean
    assert not LC.qualify(conn, SCOPE, NOW)["qualifies"]
    conn2 = _conn(tmp_path / "b")
    _seed_outcomes(conn2, rs=[-1.0] * 15 + [2.5] * 25)               # one bad half
    assert "both halves" in " ".join(EV.report(conn2, SCOPE)["failed"])


def test_rule_change_voids_the_approval(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _seed_outcomes(conn)
    _approve(conn)
    monkeypatch.setattr(LC, "version_of", lambda c, s, settings=None: "trend_pullback@changed")
    assert "APPROVAL_VERSION_CHANGED" in LC.approval_problems(conn, SCOPE, now=NOW)


def test_quarantine_is_automatic_and_suppresses(tmp_path):
    conn = _conn(tmp_path)
    _seed_outcomes(conn)
    _approve(conn)
    _seed_outcomes(conn, rs=[-1.0] * 8, start=NOW - timedelta(days=1), tag="late")   # a fresh losing streak
    why = LC.watch_quarantine(conn, SCOPE, NOW)
    assert why and LC.state(conn, SCOPE, NOW)["state"] == P.QUARANTINED
    with pytest.raises(ValueError):
        LC.grant_exception(conn, SCOPE, "let me see it", now=NOW)


def test_exceptions_expire_and_need_a_person(tmp_path):
    conn = _conn(tmp_path)
    with pytest.raises(PermissionError):
        LC.grant_exception(conn, SCOPE, "x", actor="kora", now=NOW)
    LC.grant_exception(conn, SCOPE, "want to watch it on demo", days=3, now=NOW)
    assert LC.state(conn, SCOPE, NOW)["exception"]
    assert LC.state(conn, SCOPE, NOW + timedelta(days=4))["exception"] is None
    LC.grant_exception(conn, SCOPE, "again", days=999, now=NOW)
    exp = datetime.fromisoformat(LC.state(conn, SCOPE, NOW)["exception"]["expires_at"])
    assert exp <= NOW + timedelta(days=P.EXCEPTION_MAX_DAYS)


def test_events_are_append_only(tmp_path):
    conn = _conn(tmp_path)
    LC.grant_exception(conn, SCOPE, "x", now=NOW)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE gov_lifecycle_events SET actor = 'user'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM gov_lifecycle_events")


def test_legacy_playbook_migration_is_recorded_once_and_not_an_approval(tmp_path):
    conn = _conn(tmp_path)
    kv_set(conn, "playbook", {"entries": {SCOPE: {"status": "live", "by": "you", "since": "2026-11-01"},
                                          "range_reversion|XAUUSD": {"status": "off", "by": "you"}}})
    assert LC.migrate_legacy_playbook(conn) == 2
    assert LC.migrate_legacy_playbook(conn) == 0
    assert LC.state(conn, SCOPE)["state"] == P.SHADOW
    assert "not an approval" in L.events(conn, SCOPE)[0]["reason"]


# ------------------------------------------------------------------ ledger
def test_signal_rows_are_immutable_and_reused_while_alive(tmp_path):
    conn = _conn(tmp_path)
    row = {"scope": SCOPE, "code": "XAUUSD", "direction": "long", "entry": 1.0, "stop": 0.9, "tp1": 1.2}
    a = L.upsert_signal(conn, "k", row, 3600, NOW)
    b = L.upsert_signal(conn, "k", row, 3600, NOW + timedelta(minutes=15))
    assert a["signal_id"] == b["signal_id"] and b["first_seen_at"] == NOW.isoformat()
    c = L.upsert_signal(conn, "k", row, 3600, NOW + timedelta(days=2))     # came back much later: a new signal
    assert c["signal_id"] != a["signal_id"]
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("UPDATE gov_signals SET entry = 2.0")


def test_decisions_dedupe_and_supersede(tmp_path):
    conn = _conn(tmp_path)
    d1 = L.record_decision(conn, {**decide(_good_input()), "signal_id": None})
    d2 = L.record_decision(conn, {**decide(_good_input()), "signal_id": None})
    assert d1["decision_id"] == d2["decision_id"] and d2["recorded"] is False
    d3 = L.record_decision(conn, {**decide(_good_input(source="sim")), "signal_id": None})
    assert d3["supersedes_id"] == d1["decision_id"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE gov_decisions SET status = 'ELIGIBLE_FOR_REVIEW'")
    L.mark_alerted(conn, d3["decision_id"])                                 # the only allowed update


# ------------------------------------------------------------------ end to end through the database
def _env_db(tmp_path, t=NOW):
    conn = _conn(tmp_path)
    _seed_outcomes(conn)
    _approve(conn)
    upsert_quotes(conn, {"XAUUSD": {"bid": 2650.0, "ask": 2650.4, "price": 2650.2}})
    conn.execute("UPDATE quotes SET updated_at = ?", ((t - timedelta(seconds=20)).isoformat(),))
    kv_set(conn, "account", {"login": 1, "type": "REAL", "equity": 1000})
    kv_set(conn, "account_seen", {"at": (t - timedelta(seconds=30)).isoformat()})
    kv_set(conn, "trained_at", (t - timedelta(days=2)).isoformat())
    kv_set(conn, "calendar", [])
    conn.execute("UPDATE kv SET updated_at = ? WHERE key = 'calendar'", ((t - timedelta(hours=1)).isoformat(),))
    conn.commit()
    return conn


def _rep():
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "entry_type": "market",
            "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0, "tp2": 2680.0, "rr1": 2.0, "confidence": 72,
            "sizing": {"tradable": True}}
    return {"code": "XAUUSD", "kind": "Metals", "exec_tf": "H1", "atr": 8.0, "candidates": [cand]}, cand


def _bars(t=NOW):
    t = t.replace(minute=0, second=0, microsecond=0)
    return {"H1": [{"time": t.isoformat(), "open": 2650, "high": 2651, "low": 2649, "close": 2650.2}]}


def test_release_gate_only_the_clean_case_is_eligible(tmp_path):
    conn = _env_db(tmp_path)
    meta = {"code": "XAUUSD", "kind": "Metals", "currencies": ["USD"]}
    t = now_open = NOW
    env = G.Env.load(conn, source="mt5", now=now_open)
    rep, cand = _rep()
    d = G.evaluate_report(env, rep, meta, _bars())
    assert d["status"] == P.ELIGIBLE_FOR_REVIEW, d["reasons"]
    assert G.eligible(cand) and cand["decision"]["signal_id"]

    def blocked(mutate):
        conn2 = _env_db(tmp_path / f"x{mutate.__name__}")
        mutate(conn2)
        env2 = G.Env.load(conn2, source="mt5", now=now_open)
        rep2, cand2 = _rep()
        G.evaluate_report(env2, rep2, meta, _bars())
        return cand2["decision"]

    def stale(c):
        c.execute("UPDATE quotes SET updated_at = ?", ((t - timedelta(hours=2)).isoformat(),))
        c.commit()

    def unapproved(c):
        LC.revoke(c, SCOPE, "changed my mind")

    def demo_vs_live(c):
        kv_set(c, "account", {"login": 2, "type": "DEMO"})
        kv_set(c, "terminal_account", {"type": "DEMO", "at": t.isoformat()})
        kv_set(c, "accounts", {"1": {"type": "REAL"}, "2": {"type": "DEMO"}})
        kv_set(c, "account_seen", {"at": (t - timedelta(hours=3)).isoformat()})

    def infeasible(c):
        pass

    for fn, code in ((stale, "DATA_STALE_QUOTE"), (unapproved, "SCOPE_NOT_APPROVED"), (demo_vs_live, "ACCOUNT_STALE")):
        d2 = blocked(fn)
        assert not d2["actionable"] and code in [r["code"] for r in d2["reasons"]], (fn.__name__, d2["reasons"])
    rep3, cand3 = _rep()
    cand3["sizing"] = {"tradable": False, "reason": "min lot above cap"}
    G.evaluate_report(G.Env.load(conn, source="mt5", now=now_open), rep3, meta, _bars())
    assert not G.eligible(cand3) and "SIZE_MIN_LOT_EXCEEDS_CAP" in cand3["decision"]["blockers"]


def test_restart_does_not_revive_an_expired_signal(tmp_path):
    conn = _env_db(tmp_path)
    meta = {"code": "XAUUSD", "kind": "Synthetics"}
    t0 = NOW
    rep, cand = _rep()
    G.evaluate_report(G.Env.load(conn, source="mt5", now=t0), rep, meta, _bars())
    first = cand["decision"]["signal_id"]
    conn.close()
    conn = get_connection(tmp_path / "g.db")                 # "restart"
    rep, cand = _rep()
    G.evaluate_report(G.Env.load(conn, source="mt5", now=t0 + timedelta(hours=2)), rep, meta, _bars())
    assert cand["decision"]["signal_id"] == first and cand["decision"]["status"] in (P.EXPIRED, P.DATA_UNAVAILABLE)
    assert "SIGNAL_EXPIRED" in [r["code"] for r in cand["decision"]["reasons"]]


def test_missing_decision_is_never_eligible():
    assert G.eligible({"setup": "x"}) is False



# ------------------------------------------------------------------ your limits, contract and model staleness (K01 a-c)
@pytest.mark.parametrize("over,code", [
    ({"limits": {"reviews_today": 4}}, "RISK_DAILY_LIMIT"),
    ({"limits": {"last_review_same_dir_at": (NOW - timedelta(hours=2)).isoformat()}}, "RISK_COOLDOWN"),
    ({"limits": {"last_live_loss_at": (NOW - timedelta(hours=1)).isoformat()}, "gov": {"loss_cooldown_h": 4}}, "RISK_LOSS_COOLDOWN"),
    ({"sizing": {"tradable": None, "missing": "contract"}}, "CONTRACT_UNKNOWN"),
    ({"calibrated_at": (NOW - timedelta(days=20)).isoformat()}, "MODEL_STALE"),
    ({"calibrated_at": None}, "MODEL_STALE"),
])
def test_your_limits_contract_and_model_age_block(over, code):
    d = decide(_good_input(**over))
    assert not d["actionable"] and code in d["blockers"]


def test_limits_that_are_off_or_expired_dont_block():
    ok = decide(_good_input(limits={"reviews_today": 3, "last_review_same_dir_at": (NOW - timedelta(hours=7)).isoformat(),
                                    "last_live_loss_at": (NOW - timedelta(hours=1)).isoformat()}))
    assert ok["actionable"]                      # loss cooldown is opt-in (0 by default); 3 < 4; 7h > 6h
    # settings can only tighten: a cap of 100 is clamped to 12, a 0h cooldown to 1h
    d = decide(_good_input(gov={"max_reviews_day": 100, "cooldown_h": 0},
                           limits={"reviews_today": 12, "last_review_same_dir_at": (NOW - timedelta(minutes=30)).isoformat()}))
    assert {"RISK_DAILY_LIMIT", "RISK_COOLDOWN"} <= set(d["blockers"])


def test_env_counts_todays_reviews_from_the_ledger(tmp_path):
    conn = _env_db(tmp_path)
    L.ensure(conn)
    sig = L.upsert_signal(conn, "k1", {"scope": SCOPE, "code": "XAUUSD", "direction": "long", "timeframe": "H1"}, 3600, NOW)
    dec = L.record_decision(conn, {**decide(_good_input()), "signal_id": sig["signal_id"],
                                   "evaluated_at": (NOW - timedelta(hours=1)).isoformat()})
    L.mark_alerted(conn, dec["decision_id"])
    env = G.Env.load(conn, now=NOW, source="mt5", last_cycle_at=NOW.isoformat())
    assert env.reviews_today == 1
    inp = G.build_input(env, {"code": "XAUUSD", "kind": "Metals"}, {"code": "XAUUSD", "kind": "Metals"},
                        {"setup": "trend_pullback", "direction": "long", "entry": 1.0, "stop": 0.9, "tp1": 1.2}, "H1", None)
    assert inp["limits"]["last_review_same_dir_at"] and inp["calibrated_at"]


def test_an_alerted_signal_is_not_blocked_by_its_own_review(tmp_path):
    conn = _env_db(tmp_path)
    L.ensure(conn)
    sig = L.upsert_signal(conn, "k1", {"scope": SCOPE, "code": "XAUUSD", "direction": "long", "timeframe": "H1"}, 3600, NOW)
    dec = L.record_decision(conn, {**decide(_good_input()), "signal_id": sig["signal_id"],
                                   "evaluated_at": (NOW - timedelta(minutes=15)).isoformat()})
    L.mark_alerted(conn, dec["decision_id"])
    env = G.Env.load(conn, now=NOW, source="mt5", last_cycle_at=NOW.isoformat())
    cand = {"setup": "trend_pullback", "direction": "long", "entry": 1.0, "stop": 0.9, "tp1": 1.2}
    same = G.build_input(env, {"code": "XAUUSD"}, {"code": "XAUUSD", "kind": "Metals"}, cand, "H1", None, sig)
    assert same["limits"]["last_review_same_dir_at"] is None and same["limits"]["reviews_today"] == 0
    other = G.build_input(env, {"code": "XAUUSD"}, {"code": "XAUUSD", "kind": "Metals"}, cand, "H1", None, {"signal_id": "new"})
    assert other["limits"]["last_review_same_dir_at"] and other["limits"]["reviews_today"] == 1
