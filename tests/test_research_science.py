"""K07 research science and K10 context/confidence: robust statistics, the experiment registry, the holdout log,
walk-forward purge/embargo, the whole-pipeline null battery, regime/calibration reports and the five-part confidence."""
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.analyst import autopilot as AP
from src.analyst import context_reports as CR
from src.governance import confidence as CF
from src.governance import experiments as EX
from src.governance import robust as RB
from src.store.db import get_connection

from tests.test_autopilot import META, _walk

T0 = datetime(2026, 1, 5, tzinfo=timezone.utc)


def _conn(tmp_path):
    c = get_connection(Path(tmp_path) / "t.db")
    EX.ensure(c)
    return c


# --- robust statistics (K07-c) ---------------------------------------------------------------------------------

def test_clustered_trades_have_fewer_effective_observations():
    rnd = random.Random(1)
    # 40 trades on 4 days; each day's trades move together (shared news, same swing)
    rs, keys = [], []
    for d in range(4):
        day_shift = rnd.gauss(0, 1)
        for _ in range(10):
            rs.append(day_shift + rnd.gauss(0, 0.1))
            keys.append((T0 + timedelta(days=d, hours=1)).isoformat())
    cs = RB.cluster_stats(rs, keys)
    assert cs["clusters"] == 4 and cs["n"] == 40
    assert cs["n_eff"] < 10                         # ~4 independent days, not 40 trades
    # the same numbers spread one per day are close to independent
    spread = RB.cluster_stats(rs, [(T0 + timedelta(days=i)).isoformat() for i in range(40)])
    assert spread["n_eff"] > 25
    assert (cs["hi"] - cs["lo"]) > (spread["hi"] - spread["lo"])


def test_cluster_stats_edge_cases():
    assert RB.cluster_stats([], [])["n"] == 0
    one_day = RB.cluster_stats([1.0, 2.0, 3.0], ["2026-01-05T01"] * 3)
    assert one_day["lo"] is None and one_day["n_eff"] == 1.0          # one day can't give a range


def test_t_tail_and_conservative_p():
    assert abs(RB.t_sf(1.96, 10 ** 6) - 0.025) < 1e-3
    assert abs(RB.t_sf(2.069, 23) - 0.025) < 1e-3
    assert abs(RB.t_sf(-1.0, 5) - 0.8184) < 1e-3
    keys = [(T0 + timedelta(days=i)).isoformat() for i in range(20)]
    rs = [1.2 if i % 2 else -0.6 for i in range(20)]
    assert RB.conservative_p(rs, keys) >= RB.block_bootstrap_p(rs, keys)
    assert RB.conservative_p(rs, keys) >= RB.cluster_t_p(rs, keys)


def test_block_bootstrap_p():
    keys = [(T0 + timedelta(days=i // 2)).isoformat() for i in range(60)]
    good = [0.5 + (0.3 if i % 3 else -0.6) for i in range(60)]
    flat = [(1 if i % 2 else -1) for i in range(60)]
    assert RB.block_bootstrap_p(good, keys) < 0.05
    assert RB.block_bootstrap_p(flat, keys) > 0.3
    assert RB.block_bootstrap_p([1.0], keys[:1]) == 1.0


# --- walk-forward with purge and embargo (K07-d) ---------------------------------------------------------------

def test_walk_forward_purge_and_embargo():
    folds = RB.walk_forward(1000, folds=3, start=100, purge=20, embargo=10)
    assert len(folds) == 3
    for f in folds:
        t0, t1 = f["test"]
        for a, b in f["train"]:
            assert b <= t0 - 20 or a >= t1           # nothing in the 20 bars before a test slice
            assert not (a < t1 and b > t0)            # never overlaps the test
    last = folds[-1]
    # the earlier test slices are training now, but each is followed by a 10-bar embargo
    size = (1000 - 100) // 4
    for g in (1, 2):
        g1 = 100 + size * (g + 1)
        assert all(not (a <= g1 + 5 < b) for a, b in last["train"])
    assert folds[-1]["test"][1] == 1000
    assert RB.purged_cut(500, 48) == 452 and RB.purged_cut(10, 48) == 0


# --- experiment registry and holdout log (K07-a, K07-b) --------------------------------------------------------

def test_registry_is_append_only_and_counts_holdout_reuse(tmp_path):
    c = _conn(tmp_path)
    rid = EX.start_run(c, "lab", "TEST", "H1", seed=1, bars=3000, dataset="abc", costs={"spread": 0.02}, now=T0)
    EX.record(c, rid, family=("TEST", "H1", "ema"), params={"a": 1}, origin="autopilot", stage="discovery",
              status="rejected", reasons=["no edge"], now=T0)
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("UPDATE exp_candidates SET status = 'born'")
    assert EX.holdout_look(c, rid, "TEST", "H1", "ema", {"a": 1}, "2026-03-01", "2026-04-01", now=T0) == 0
    assert EX.holdout_look(c, rid, "TEST", "H1", "ema", {"a": 2}, "2026-03-15", "2026-05-01", now=T0) == 1   # overlaps
    assert EX.holdout_look(c, rid, "TEST", "H1", "ema", {"a": 3}, "2026-06-01", "2026-07-01", now=T0) == 0   # fresh window
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("DELETE FROM exp_holdout_log")
    t = EX.totals(c)
    assert t["candidates"] == 1 and t["holdout_looks"] == 3 and t["reused_holdout_looks"] == 1
    # old discovery rejects are pruned; nothing else is
    assert EX.prune(c, now=T0 + timedelta(days=EX.REJECT_KEEP_DAYS + 1)) == 1


def test_record_research_logs_every_preset(tmp_path):
    c = _conn(tmp_path)
    store = {"instruments": {"XAGUSD": {"bars": {"H1": 4000}, "cost": 0.02, "rows": [
        {"preset": "mr", "family": "mean_rev", "tf": "H1", "status": "tested", "promoted": True, "oos_from": "2026-01-01",
         "oos_to": "2026-02-01", "is_stats": {"n": 40, "expectancy": 0.2}, "oos_stats": {"n": 20, "expectancy": 0.1}},
        {"preset": "brk", "family": "breakout", "tf": "H1", "status": "rejected_is"}]}}}
    assert EX.record_research(c, store, now=T0) == 2
    run = EX.runs(c)[0]
    assert run["trials"] == 2 and run["summary"]["promoted"] == 1
    EX.record_research(c, store, now=T0)                           # same window looked at again
    assert store["instruments"]["XAGUSD"]["rows"][0]["oos_prior_looks"] == 1


# --- whole-pipeline null battery (K07-e) -----------------------------------------------------------------------

def test_null_battery_births_nothing_and_registers_everything(tmp_path):
    """The lab as run() runs it: many searches, births judged once with a haircut for every holdout test."""
    c = _conn(tmp_path)
    runs = [AP.search("TEST", META, "H1", _walk(3000, seed=seed), 0.02, 60, seed=seed, n_random=25, conn=c, defer=True)
            for seed in (21, 22, 23, 24, 25, 26)]
    m_total = sum(r["holdout_tests"] for r in runs)
    born = [b for r in runs for b in AP.judge(r, m_total, r["code"], r["tf"], r["born_at"], c, r["run_id"])]
    c.commit()
    assert born == []                               # no edge exists in a random walk
    tried = sum(r["tried"] for r in runs)
    rows = c.execute("SELECT COUNT(DISTINCT run_id || param_hash || COALESCE(origin, '')) FROM exp_candidates").fetchone()[0]
    assert c.execute("SELECT COUNT(*) FROM exp_candidates WHERE stage = 'discovery'").fetchone()[0] <= tried
    assert rows >= tried - 2                        # every idea is on the record, rejects included (rare hash twins)
    assert AP.BIRTH_CONF >= 0.90


def test_noise_that_slipped_a_per_search_haircut_is_caught_run_wide(tmp_path):
    """Seed 22 is a random walk whose best idea reached +0.50R on 28 holdout trades. One search alone passes 4
    ideas to the holdout; a run counts all of them."""
    res = AP.search("TEST", META, "H1", _walk(3000, seed=22), 0.02, 60, seed=22, n_random=25, defer=True)
    assert res["finalists"]
    assert AP.judge(dict(res, finalists=list(res["finalists"])), 40, "TEST", "H1", res["born_at"]) == []


# --- regime and calibration reports (K10-b, K10-c) -------------------------------------------------------------

def _x(trend=0.0, vol=0.5, sess=(1, 0, 0)):
    return [trend, 0, 0, vol, 0, 0, 0, 2, 1, 50, 0, *sess]


def test_regime_report_shrinks_small_cells_and_flags_support():
    samples = [{"x": _x(trend=0.5), "r": 1.0, "code": "X", "setup": "s"} for _ in range(5)]
    samples += [{"x": _x(trend=-0.5), "r": -0.2, "code": "X", "setup": "s"} for _ in range(45)]
    rep = CR.regime_report(samples)
    with_trend = next(r for r in rep["cells"] if r["value"] == "with the trend")
    assert with_trend["n"] == 5 and not with_trend["enough"]
    assert with_trend["pooled_mean"] < with_trend["shrunk_mean"] < with_trend["raw_mean"]   # pulled toward pooled
    against = next(r for r in rep["cells"] if r["value"] == "against the trend")
    assert against["enough"]


def test_calibration_report_needs_skill_over_base_rate():
    rnd = random.Random(3)
    wins = [1 if rnd.random() < 0.4 else 0 for _ in range(300)]
    flat = CR.calibration_report([0.4] * 300, wins)
    assert not flat["calibrated"] and abs(flat["skill"]) < 0.02
    good = CR.calibration_report([0.8 if w else 0.15 for w in wins], wins)
    assert good["calibrated"] and good["skill"] > 0.3 and good["table"]
    assert CR.calibration_report([], [])["n"] == 0


# --- five-part confidence (K10-a) ------------------------------------------------------------------------------

def test_confidence_parts_never_invent_a_probability():
    cand = {"confidence": 72, "fit": "full", "context": {"p": 0.61}, "decision": {"status": "WATCH", "label": "Watch",
                                                                                     "tone": "a", "reasons": []}}
    rep = {"code": "X", "bar_closed": True}
    shadow = {"calibration": {"calibrated": False, "n": 400, "skill": -0.01}}
    out = CF.parts(rep, cand, None, shadow)
    keys = [p["key"] for p in out["parts"]]
    assert keys == ["observation", "evidence", "probability", "suitability", "decision"]
    prob = out["parts"][2]
    assert prob["value"] is None and "isn't calibrated" in prob["text"]
    assert out["score"]["label"] == "Setup score" and "not a probability" in out["score"]["help"]
    assert out["parts"][1]["value"] == "none"
    cal = {"calibration": {"calibrated": True, "n": 400, "skill": 0.05}}
    assert CF.parts(rep, cand, None, cal)["parts"][2]["value"] == 0.61
    bad = CF.parts({"code": "X", "bar_closed": False, "data_quality": {"grade": "bad", "issues": ["3 gaps"]}}, cand, None, None)
    assert bad["parts"][0]["value"] == "bad"


# --- feedback -> experiment (K11-c) and the source registry (K12-a) --------------------------------------------

def test_feedback_opens_an_experiment_and_its_closure_is_logged(tmp_path, monkeypatch):
    import src.dashboard.app as A
    from src.feedback import store as FB
    db = tmp_path / "w.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    conn = get_connection(db)
    it = FB.capture(conn, "missed_setup", "Crash 1000 spike reversal at 14:20 wasn't flagged", code="CRASH1000", target_kind="chart")
    c = A.app.test_client()
    assert c.post(f"/api/feedback/{it['capture_id']}/experiment", json={}).status_code == 409      # triage first
    c.post(f"/api/feedback/{it['capture_id']}", json={"status": "triaged", "why": "worth a look"})
    r = c.post(f"/api/feedback/{it['capture_id']}/experiment", json={}).get_json()
    assert r["ok"] and r["experiment_id"].startswith("EXP-FEED-") and r["item"]["status"] == "testing"
    c.post(f"/api/feedback/{it['capture_id']}", json={"status": "done", "why": "tested on M5: -0.08R after costs"})
    m = EX.manual(conn, "feedback")[0]
    assert m["summary"]["outcome"] == "done" and "-0.08R" in m["summary"]["note"]
    assert any(v["field"] == "experiment_id" for v in FB.revisions(conn, it["capture_id"]))


def test_source_registry_is_untrusted_and_append_only(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(ValueError):
        EX.add_source(c, "file:///etc/passwd", "a long enough claim here")
    with pytest.raises(ValueError):
        EX.add_source(c, "https://x.example/v", "works great")                    # not testable
    sid = EX.add_source(c, "https://x.example/v", "XAGUSD H1: RSI(2) under 10 then reclaim averages > 0.2R after costs",
                        author="someone", market="xagusd")
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("UPDATE exp_sources SET hypothesis = 'changed' WHERE id = ?", (sid,))
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("DELETE FROM exp_sources")
    rid = EX.source_experiment(c, sid)
    assert EX.source_experiment(c, sid) == rid                                    # one experiment per source
    EX.set_source_status(c, sid, "not_supported", "OOS -0.11R over 64 trades")
    src = EX.sources(c)[0]
    assert src["status"] == "not_supported" and src["market"] == "XAGUSD"
    assert EX.manual(c, "source")[0]["summary"]["outcome"] == "not_supported"
