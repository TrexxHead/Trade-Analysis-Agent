"""Brief Step 4: preregistration, fingerprints, duplicates, reserved windows, metrics, uncertainty, policy fixtures."""
import random
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from src.governance import evaluate as EV
from src.governance import protect as PR
from src.store.db import get_connection

UTC = timezone.utc
T0 = datetime(2026, 11, 2, tzinfo=UTC)

SPEC = {"rules": {"entry": [{"ind": "rsi", "len": 2, "op": "<", "v": 10}, {"ind": "ema", "len": 200, "op": "above"}],
                  "exit": "fixed_r"},
        "params": {"tp_r": 2.0, "stop_atr": 1.5}, "timing": {"tf": "M15", "session": "london"}, "horizon": {"max_hold": 48},
        "scope": {"instruments": ["XAUUSD"]}, "risk": {"r": 1}, "execution": {"engine": "sim-1.0"}}
FIELDS = {"hypothesis": "short-term oversold in an uptrend reverts", "baseline": "random entry, same geometry",
          "rationale": "liquidity providers fade extremes", "family": "mean_reversion", "budget": "1 test",
          "metric": "net R per opportunity", "min_effect": "+0.10R", "regimes": "trend up", "risk": "1R",
          "design": "chronological, reserved final window", "stopping": "60 outcomes or 90 days",
          "review_date": (T0 + timedelta(days=30)).isoformat(), "failure_criteria": "95% lower bound <= 0"}


@pytest.fixture
def conn(tmp_path):
    c = get_connection(tmp_path / "rp.db")
    PR.ensure(c)
    return c


# ---------------------------------------------------------------- S4.04 fingerprint vs run id
def test_renaming_and_reordering_keep_the_fingerprint_but_edits_do_not(conn):
    fp = PR.fingerprint(SPEC)
    renamed = {**SPEC, "name": "Gold dip buyer v2", "notes": "nicer name",
               "rules": {**SPEC["rules"], "entry": list(reversed(SPEC["rules"]["entry"]))}}
    assert PR.fingerprint(renamed) == fp
    edited = {**SPEC, "params": {**SPEC["params"], "tp_r": 2.5}}
    assert PR.fingerprint(edited) != fp
    r1 = PR.run_id(fp, {"bars": 1000, "hash": "a"}, ("2026-01-01", "2026-06-01"), "linux", 7)
    assert r1 != PR.run_id(fp, {"bars": 1000, "hash": "a"}, ("2026-01-01", "2026-06-01"), "linux", 8)   # seed is in the run
    a = PR.freeze(conn, SPEC, "Gold dip")
    b = PR.freeze(conn, renamed, "Gold dip buyer v2")
    assert a == b and PR.strategy(conn, a)["names"] == ["Gold dip", "Gold dip buyer v2"]
    PR.record_trial(conn, a, "failed", note="first try")
    assert PR.trial_count(conn, b) == 1                                            # renaming didn't reset it
    c = PR.freeze(conn, edited, "Gold dip 2.5R", parent_fp=a)
    PR.record_trial(conn, c, "completed")
    assert PR.lineage(conn, a) == {a, c} and PR.trial_count(conn, a) == 2           # linked version, counted together
    assert PR.trials(conn, c, lineage_wide=False)[0]["fp"] == c                    # separate evidence per version


def test_frozen_strategy_cannot_be_mutated(conn):
    fp = PR.freeze(conn, SPEC, "x")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE exp_strategies SET spec_json = '{}' WHERE fp = ?", (fp,))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM exp_strategies")
    pid = PR.register(conn, SPEC, FIELDS, "user")["prereg_id"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE exp_prereg SET fields_json = '{}' WHERE prereg_id = ?", (pid,))


# ---------------------------------------------------------------- S4.01 preregistration, S4.02 trial history
def test_preregistration_is_required_and_complete(conn):
    with pytest.raises(PR.ProtectionError, match="missing: hypothesis"):
        PR.register(conn, SPEC, {**FIELDS, "hypothesis": ""}, "user")
    fp = PR.freeze(conn, SPEC, "x")
    with pytest.raises(PR.ProtectionError, match="no preregistration"):
        PR.require_prereg(conn, fp)
    out = PR.register(conn, SPEC, FIELDS, "user")
    assert out["fp"] == fp and PR.require_prereg(conn, fp)["fields"]["metric"] == "net R per opportunity"


def test_failed_abandoned_and_interrupted_trials_are_kept(conn):
    pid = PR.register(conn, SPEC, FIELDS, "user")["prereg_id"]
    fp = PR.fingerprint(SPEC)
    PR.record_trial(conn, fp, "started", prereg_id=pid, features=["rsi2", "ema200"])
    PR.record_trial(conn, fp, "interrupted", prereg_id=pid, note="PC slept")
    PR.record_trial(conn, fp, "failed", prereg_id=pid, variant_of="rsi3", note="lower bound below zero")
    states = [t["status"] for t in PR.trials(conn, fp)]
    assert states == ["started", "interrupted", "failed"]
    assert PR.abandoned(conn, now=T0 + timedelta(days=60)) == []                  # it has a failed outcome recorded
    other = {**SPEC, "params": {"tp_r": 9.0, "stop_atr": 4.0}, "timing": {"tf": "H4"}}
    PR.register(conn, other, FIELDS, "user")
    ab = PR.abandoned(conn, now=T0 + timedelta(days=60))
    assert [a["fp"] for a in ab] == [PR.fingerprint(other)]                        # past review date, no outcome


# ---------------------------------------------------------------- S4.03 duplicates and reopen rules
def test_identical_and_near_duplicates_of_a_failure_need_a_reason_to_reopen(conn):
    PR.register(conn, SPEC, FIELDS, "user")
    PR.record_trial(conn, PR.fingerprint(SPEC), "failed")
    with pytest.raises(PR.ProtectionError, match="identical"):
        PR.register(conn, {**SPEC, "name": "same thing, new name"}, FIELDS, "user")
    near = {**SPEC, "params": {"tp_r": 2.1, "stop_atr": 1.5}}                    # 5% tweak of one number
    assert PR.find_duplicates(conn, near)["near"][0]["similarity"] >= PR.NEAR_DUP
    with pytest.raises(PR.ProtectionError, match="similar"):
        PR.register(conn, near, FIELDS, "user")
    with pytest.raises(PR.ProtectionError):
        PR.register(conn, near, FIELDS, "user", reopen={"kind": "because", "detail": "I feel like it this time"})
    ok = PR.register(conn, near, FIELDS, "user", reopen={"kind": "named_change", "detail": "target moved to 2.1R after spread study"})
    assert ok["reopened"] is True
    different = {**SPEC, "rules": {"entry": [{"ind": "macd", "op": "crosses_above"}], "exit": "trail"},
                 "timing": {"tf": "H4"}, "params": {"x": 1}}
    assert PR.register(conn, different, FIELDS, "user")["reopened"] is False


# ---------------------------------------------------------------- S4.06 / S4.12 reserved windows
def _reserved(conn, start=T0, days=30):
    return PR.reserve(conn, "XAUUSD", "M15", start.isoformat(), (start + timedelta(days=days)).isoformat(),
                      "final evaluation", cohort=["fp-a"], now=start - timedelta(days=120))


def test_only_the_evaluator_can_open_a_window_and_only_with_a_prereg(conn):
    wid = _reserved(conn)
    fp = PR.freeze(conn, SPEC, "x", now=T0 - timedelta(days=60))
    for who in ("kora", "atlas", "dashboard", "export", "research"):
        with pytest.raises(PR.ProtectionError, match="evaluator"):
            PR.access(conn, wid, who, fp)
    with pytest.raises(PR.ProtectionError, match="no preregistration"):
        PR.access(conn, wid, "evaluator", fp)
    PR.register(conn, SPEC, FIELDS, "user")
    a = PR.access(conn, wid, "evaluator", fp)
    assert a["fresh"] is True and a["attempt"] == 1


def test_repeat_access_renamed_trial_and_new_hash_are_never_fresh(conn):
    wid = _reserved(conn)
    PR.register(conn, SPEC, FIELDS, "user", now=T0 - timedelta(days=60))
    fp = PR.fingerprint(SPEC)
    first = PR.access(conn, wid, "evaluator", fp)
    PR.complete(conn, first["token"], {"mean_r": 0.3})
    again = PR.access(conn, wid, "evaluator", fp)
    assert first["fresh"] and not again["fresh"] and "development" in again["reason"]
    renamed = PR.access(conn, wid, "evaluator", PR.freeze(conn, {**SPEC, "name": "fresh name!"}, "fresh name!"))
    assert renamed["fresh"] is False                                              # same fp, same answer
    other = {**SPEC, "params": {"tp_r": 3.0, "stop_atr": 2.0}}
    PR.register(conn, other, FIELDS, "user", now=T0 - timedelta(days=60))
    assert PR.access(conn, wid, "evaluator", PR.fingerprint(other))["fresh"] is False   # new hash, same used data
    with pytest.raises(PR.ProtectionError, match="already completed"):
        PR.complete(conn, first["token"], {"mean_r": 0.9})


def test_window_reserved_after_discovery_is_not_unseen(conn):
    PR.register(conn, SPEC, FIELDS, "user", now=T0 - timedelta(days=200))
    late = PR.reserve(conn, "XAUUSD", "M15", T0.isoformat(), (T0 + timedelta(days=30)).isoformat(), "late", now=T0 - timedelta(days=10))
    a = PR.access(conn, late, "evaluator", PR.fingerprint(SPEC))
    assert a["fresh"] is False and "reserved after" in a["reason"]
    pro = PR.prospective_window(conn, "XAUUSD", "M15", now=T0)
    assert PR.windows(conn, "XAUUSD")[-1]["prospective"] == 1 and pro.startswith("win-")


def test_interrupted_attempt_is_logged_and_recovery_is_audited(conn):
    wid = _reserved(conn)
    PR.register(conn, SPEC, FIELDS, "user", now=T0 - timedelta(days=60))
    a = PR.access(conn, wid, "evaluator", PR.fingerprint(SPEC))
    log = PR.access_log(conn, wid)
    assert log[0]["interrupted"] is True                                          # started, never completed
    with pytest.raises(PR.ProtectionError):
        PR.recover(conn, a["token"], "kora", "kora wants to retry")
    rec = PR.recover(conn, a["token"], "user", "PC restarted during the evaluation")
    assert rec == {"token": a["token"], "may_complete": True}                     # no results revealed
    PR.complete(conn, a["token"], {"mean_r": 0.1})
    states = [r["state"] for r in PR.access_log(conn, wid)]
    assert states == ["started", "recovered", "completed"]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM exp_reserved_access")


def test_simultaneous_workers_get_one_fresh_access(tmp_path):
    path = tmp_path / "con.db"
    c0 = get_connection(path)
    PR.ensure(c0)
    wid = _reserved(c0)
    PR.register(c0, SPEC, FIELDS, "user", now=T0 - timedelta(days=60))
    fp = PR.fingerprint(SPEC)
    res, errs = [], []
    barrier = threading.Barrier(4)

    def worker():
        try:
            c = sqlite3.connect(path, timeout=10, check_same_thread=False)
            c.row_factory = sqlite3.Row
            barrier.wait()
            res.append(PR.access(c, wid, "evaluator", fp))
        except Exception as e:     # pragma: no cover - surfaced below
            errs.append(e)

    ts = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len(res) == 4
    assert sum(1 for r in res if r["fresh"]) == 1 and sorted(r["attempt"] for r in res) == [1, 2, 3, 4]


def test_reserved_observations_never_reach_research(conn):
    _reserved(conn)
    bars = [{"time": (T0 - timedelta(days=5) + timedelta(hours=h)).isoformat(), "close": 1.0} for h in range(24 * 50)]
    kept = PR.exclude_reserved(conn, "XAUUSD", bars, "H1")
    assert kept and all(not (T0.isoformat() <= b["time"] < (T0 + timedelta(days=30)).isoformat()) for b in kept)
    assert len(kept) == len(bars) - 24 * 30
    fn = PR.guarded(conn, lambda meta, tf, n: bars)
    assert fn({"code": "XAUUSD"}, "H1", 10) == kept and fn({"code": "XAGUSD"}, "H1", 10) == bars
    assert PR.isolation_limits()                                                  # limits are stated, not hidden


def test_future_contamination_overlapping_windows_share_inspection(conn):
    a = _reserved(conn)
    b = PR.reserve(conn, "XAUUSD", "H1", (T0 + timedelta(days=20)).isoformat(), (T0 + timedelta(days=50)).isoformat(),
                   "alias via another timeframe", now=T0 - timedelta(days=120))
    assert [w["window_id"] for w in PR.overlaps(conn, a)] == [b]
    PR.register(conn, SPEC, FIELDS, "user", now=T0 - timedelta(days=60))
    PR.complete(conn, PR.access(conn, a, "evaluator", PR.fingerprint(SPEC))["token"], {})
    assert PR.inspected(conn, b) is True                                          # overlapping data is no longer fresh


# ---------------------------------------------------------------- S4.08 metrics, S4.09 uncertainty, S4.10 comparisons
def _records():
    rnd = random.Random(3)
    out = []
    for i in range(60):
        t = (T0 + timedelta(hours=7 * i)).isoformat()
        st = "no_fill" if i % 10 == 0 else ("unresolved" if i % 17 == 0 else "filled")
        r = rnd.choice([2.0, -1.0, -1.0, 2.0, -1.0]) if st == "filled" else None
        out.append({"t": t, "status": st, "r": r, "r_severe": (r - 0.3) if r is not None else None, "day": t[:10],
                    "cluster": i // 4, "direction": "long" if i % 2 else "short", "regime": "trend" if i % 3 else "range",
                    "cash": (r * 5) if r is not None else None})
    return out


def test_metrics_keep_no_fills_apart_from_missing_and_report_concentration():
    m = EV.metrics(_records(), days=18)
    assert m["no_fill"] == 6 and m["unresolved_or_missing"] >= 2
    assert m["opportunities"] == 60 and m["filled"] + m["no_fill"] + m["unresolved_or_missing"] == 60
    rs = [x["r"] for x in _records() if x["status"] == "filled"]
    assert m["expectancy_per_fill"] == pytest.approx(sum(rs) / len(rs))
    assert m["expectancy_per_opportunity"] == pytest.approx(sum(rs) / (len(rs) + 6))         # no-fill = 0R, missing excluded
    for k in ("mean_ex_best_trade", "mean_ex_best_day", "mean_ex_best_cluster", "cvar5_r", "p5_r", "severe_cost_mean_r"):
        assert m[k] is not None
    assert m["severe_cost_mean_r"] < m["expectancy_per_fill"] and set(m["by_direction"]) == {"long", "short"}
    assert m["cash_total"] == pytest.approx(5 * sum(rs))                                      # money kept apart from R
    ctl = EV.control_compare(rs, [0.0] * 10)
    assert ctl["difference"] == pytest.approx(ctl["strategy_mean"])


def test_random_entry_control_on_the_shared_simulator():
    rnd = random.Random(5)
    px, bars = 100.0, []
    for k in range(600):
        o = px
        px += rnd.gauss(0, 0.5)
        bars.append({"time": (T0 + timedelta(hours=k)).isoformat(), "open": o, "high": max(o, px) + 0.2,
                     "low": min(o, px) - 0.2, "close": px})
    ctl = EV.random_entry_control(bars, 40, 1.0, 2.0, seed=1, spread=0.05)
    assert len(ctl) >= 20 and sum(ctl) / len(ctl) < 0.3                         # no edge from random entries after costs


def test_aligned_blocks_count_inactive_as_zero_and_exclude_missing():
    trades = [{"t": (T0 + timedelta(days=d)).isoformat(), "r": 1.0} for d in (1, 2, 30)]
    blocks = EV.aligned_blocks(trades, T0, T0 + timedelta(days=42), 7,
                               missing=[((T0 + timedelta(days=14)).isoformat(), (T0 + timedelta(days=21)).isoformat())])
    assert [b["status"] for b in blocks] == ["active", "inactive", "missing", "inactive", "active", "inactive"]
    assert blocks[1]["sum_r"] == 0 and blocks[1]["n"] == 0
    bs = EV.block_bootstrap(blocks, block_len=1, resamples=200)
    assert bs["unreliable"] is True and bs.get("excluded_missing_blocks", 1) >= 1   # far too few blocks: flagged


def test_block_bootstrap_documents_itself():
    rnd = random.Random(9)
    trades = [{"t": (T0 + timedelta(hours=13 * i)).isoformat(), "r": rnd.choice([2.0, -1.0, -1.0])} for i in range(400)]
    blocks = EV.aligned_blocks(trades, T0, T0 + timedelta(days=220), 7)
    bs = EV.block_bootstrap(blocks, block_len=2, resamples=500, seed=4)
    for k in ("seed", "block_len", "distinct_blocks", "mc_error", "sensitivity", "assumptions", "lo95", "hi95"):
        assert k in bs
    assert bs["distinct_blocks"] >= 30 and bs["sensitivity"]["half"]["block_len"] == 1 and bs["sensitivity"]["double"]["block_len"] == 4
    assert any("not 500 new observations" in a for a in bs["assumptions"])


def test_multiple_comparisons_on_null_data_find_little():
    rnd = random.Random(1)
    null_p = [rnd.random() for _ in range(200)]
    assert sum(EV.holm(null_p)) == 0 and sum(EV.bh(null_p, 0.10)) <= 2
    assert EV.holm([0.001, 0.2, 0.04]) == [True, False, False]
    assert EV.interim_alpha(2, 4) == pytest.approx(0.0125)
    with pytest.raises(ValueError):
        EV.interim_alpha(5, 4)                                                    # an unplanned look is refused


# ---------------------------------------------------------------- S4.11 policy fixtures: nothing promotes on counts
TSLA_1 = {"source": "illustrative TSLA summary (policy fixture only)", "unseen_n": 9, "total_r": 10.4,
          "positive_resample_pct": 100, "robustness_pct": 17, "robustness_required_pct": 60,
          "gates": {"interval": None, "severe_cost": None}}
TSLA_2 = {"source": "illustrative TSLA summary #2 (policy fixture only)", "total_r": 4.35, "positive_resample_pct": 93}


def test_tsla_fixture_shows_small_sample_and_failed_robustness():
    j = EV.judge_claims(TSLA_1)
    assert j["qualified"] is False and j["flags"]["small_sample"] and j["flags"]["failed_robustness"]
    assert j["invented_trades"] == 0 and any("17% of nearby settings" in r for r in j["reasons"])
    j2 = EV.judge_claims(TSLA_2)
    assert j2["qualified"] is False and j2["flags"]["missing_gates"] and j2["flags"]["small_sample"]


@pytest.mark.parametrize("summary", [
    {"in_sample_n": 20, "out_sample_n": 20, "mean_r": 0.4, "gates": {"interval": True}},            # 20 + 20 trades
    {"n": 30, "mean_r": 0.15, "gates": {"interval": True, "severe_cost": True}},                    # old promote rule
    {"n": 80, "positive_windows": 3, "windows": 3, "gates": {"interval": True}},                     # three positive windows
    {"n": 80, "neighbour_pct": 60, "gates": {"interval": True}},                                     # 60% neighbours
    {"n": 80, "positive_resample_pct": 99.9, "gates": {"interval": True}},                           # impressive resamples
])
def test_no_summary_ever_qualifies(summary):
    assert EV.judge_claims(summary)["qualified"] is False


def test_playbook_and_lab_never_promote_on_counts(tmp_path, monkeypatch):
    from src.analyst import playbook as PB
    conn = get_connection(tmp_path / "pb.db")
    monkeypatch.setattr(PB, "entries", lambda c: [
        {"setup": "trend_pullback", "code": "XAUUSD", "name": "T", "status": "training",
         "forward": {"n": 31, "avg_r": 0.55, "loss_streak": 0, "won": 20}},
        {"setup": "res:x", "code": "XAUUSD", "name": "R", "status": "training", "row": {"promoted": True, "confidence": 99},
         "forward": {"n": 0, "avg_r": 0, "loss_streak": 0, "won": 0}}])
    assert [s for s in PB.suggestions(conn) if s["to"] == "live"] == []
    from src.analyst import autopilot as AP
    assert AP._qualifies(conn, {"id": "x", "code": "XAUUSD"}) is False            # no P1 evidence: no review flag


# ---------------------------------------------------------------- S4.07 incubator, S4.13 defect
def test_incubator_routes_by_evidence_and_shows_unknown_checks(tmp_path):
    from src.governance import incubator as INC
    from src.governance import ledger as L
    from src.governance import lifecycle as LC
    from src.ops import sandbox as SB
    conn = get_connection(tmp_path / "inc.db")
    L.ensure(conn)
    SB.seed_outcomes(conn, rs=[1.5, -1.0] * 5)                                    # 10 outcomes: too few
    r = INC.route(conn, SB.SCOPE)
    assert r["group"] == "frozen_observation" and r["unknown_checks"] and r["progress_bar"] is None
    assert r["mature_outcomes"] == 10 and "10/30" in r["reasons"][0]
    SB.seed_outcomes(conn, setup="breakout_retest", rs=[-1.05] * 40, tag="bad")    # enough data, and it loses
    b = INC.route(conn, "breakout_retest|XAUUSD")
    assert b["group"] == "blocked_investigation" and any("severe" in x or "lower bound" in x for x in b["blockers"])
    LC.quarantine(conn, SB.SCOPE, "spread blew out on news", actor="kora")
    assert INC.route(conn, SB.SCOPE)["group"] == "blocked_investigation"
    LC.retire(conn, SB.SCOPE, "you retired it")
    assert INC.route(conn, SB.SCOPE)["group"] == "archived"


def test_playbook_page_has_incubator_and_no_count_promotion_wording(tmp_path, monkeypatch):
    from src.dashboard import app as A
    conn = get_connection(tmp_path / "pg.db")
    monkeypatch.setattr(A, "_conn", lambda: conn)
    c = A.app.test_client()
    board = c.get("/playbook").get_data(as_text=True)
    assert "earns live status" not in board and "earned live status" not in board and "PROVEN" not in board
    assert 'style="width:' not in board.split('id="lab"')[0]                     # no progress bar on setup rows
    inc = c.get("/playbook?view=incubator").get_data(as_text=True)
    assert "Frozen observation" in inc and "Blocked: investigation" in inc and "Waiting for your review" in inc
