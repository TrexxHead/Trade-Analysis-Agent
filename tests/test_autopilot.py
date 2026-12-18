"""Kora's autopilot (her own strategy research) and the candle store."""
import math
import random
from datetime import datetime, timedelta, timezone

from src.analyst import autopilot as AP
from src.analyst import playbook as PB
from src.analyst import rules as R
from src.analyst import strategy_watch as SW
from src.store import candles as CS
from src.store.db import get_connection, kv_get, kv_set

META = {"code": "TEST", "digits": 2, "pip": 0.01}


def _walk(n, seed=1, drift=0.0, tf_min=60, sub=20):
    """A pure random walk (no edge to find) unless drift is given. Each candle is built from `sub` steps so its
    high / low are the real extremes of the path (made-up wicks make stop fills look better than they are)."""
    rnd = random.Random(seed)
    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
    p, out = 100.0, []
    for i in range(n):
        o = hi = lo = p
        for _ in range(sub):
            p = p * math.exp(drift / sub + rnd.gauss(0, 0.004 / math.sqrt(sub)))
            hi, lo = max(hi, p), min(lo, p)
        out.append({"time": (t0 + timedelta(minutes=tf_min * i)).isoformat(), "open": o, "high": hi, "low": lo, "close": p, "volume": 0})
    return out


def test_signals_never_look_ahead():
    """Every condition is causal: a signal on bar k is the same whether or not later candles exist."""
    cs = _walk(900, seed=3, sub=1)
    full = R.Ctx(cs)
    rnd = random.Random(1)
    for _ in range(60):
        p = R.norm(AP.random_idea(rnd, "H1")["params"])
        for k in rnd.sample(range(300, 899), 8):
            a, b = R.signal_at(full, k, p, {"long", "short"}), R.signal_at(R.Ctx(cs[:k + 1]), k, p, {"long", "short"})
            assert bool(a) == bool(b) and (not a or abs(a["stop"] - b["stop"]) < 1e-9)


def test_random_ideas_are_valid_rules():
    rnd = random.Random(3)
    cs = _walk(800)
    ctx = R.Ctx(cs)
    for tf in ("M5", "M15", "H1", "H4"):
        for _ in range(25):
            idea = AP.random_idea(rnd, tf)
            p = R.norm(idea["params"])
            assert p["long"] and all(c["op"] in R.OPS for c in p["long"])
            st = AP.evaluate(ctx, cs, idea["params"], META, 0.0, 210, None)     # must run without error
            assert st["n"] == len(st["rs"])
            m = AP.mutate(rnd, idea["params"])
            R.norm(m)


def test_search_funnel_and_no_false_discoveries_on_noise():
    born = 0
    for seed in (11, 12, 13):
        cs = _walk(6000, seed=seed)
        res = AP.search("TEST", META, "H1", cs, 0.02, 60, seed=5, n_random=60)
        assert res["tried"] >= res["discovery"] >= res["robust"] >= res["validated"] >= res["holdout"] == len(res["born"])
        born += len(res["born"])
    assert born <= 1          # 180 ideas on random walks: there is no edge, so (almost) nothing may pass


def test_born_strategy_shape_and_forward_test_only_after_birth():
    cs = _walk(3000, seed=2)
    idea = AP.random_idea(random.Random(1), "H1")
    s = {"id": "kora_abcd1234", "code": "TEST", "tf": "H1", "params": idea["params"], "label": idea["label"], "origin": "autopilot",
         "born": cs[-1]["time"], "evidence": {"confidence": 80, "holdout": {"n": 12, "expectancy": 0.2}, "validation": {"n": 12, "expectancy": 0.1}},
         "forward": {"n": 0, "won": 0, "avg_r": 0.0, "loss_streak": 0}, "status": "training"}
    assert AP.forward_test(s, cs, META, 0.0)["n"] == 0          # nothing printed after birth yet
    s["born"] = cs[1500]["time"]
    f = AP.forward_test(s, cs, META, 0.0)
    full = AP.evaluate(R.Ctx(cs), cs, s["params"], META, 0.0, 1501, None)
    assert f["n"] == full["n"]
    st = AP.as_strategy(s)
    assert st["template"] == "rules" and st["instruments"] == ["TEST"] and st["kora_made"]


def test_kora_strategies_are_scanned_and_feed_the_playbook(tmp_path):
    conn = get_connection(tmp_path / "a.db")
    idea = AP.random_idea(random.Random(1), "H1")
    kv_set(conn, AP.KEY_STRATS, [{"id": "kora_feedbeef", "code": "XAUUSD", "tf": "H1", "params": idea["params"], "label": "x",
                                  "origin": "autopilot", "born": "2024-01-01T00:00:00+00:00", "status": "training",
                                  "evidence": {"confidence": 70, "holdout": {"n": 10, "expectancy": 0.1}, "validation": {"n": 10, "expectancy": 0.1}},
                                  "forward": {"n": 31, "won": 18, "avg_r": 0.3, "loss_streak": 0}},
                                 {"id": "kora_dead0000", "code": "XAUUSD", "tf": "H1", "params": idea["params"], "label": "y",
                                  "status": "retired", "evidence": {}, "forward": {}}])
    extra = AP.strategies(conn)
    assert [s["id"] for s in extra] == ["kora_feedbeef"]
    pairs = SW.targets({"strategies": []}, ["XAUUSD", "V75"], extra)
    assert [(s["id"], c) for s, c in pairs] == [("kora_feedbeef", "XAUUSD")]
    f = PB.forward(conn, "my:kora_feedbeef", "XAUUSD")
    assert f["n"] == 31 and f["avg_r"] == 0.3
    # policy P1: a strong legacy forward record no longer makes anything live by itself
    assert PB.proposal(conn, "my:kora_feedbeef", "XAUUSD") == "training"


def test_auto_suggestions_never_promote_and_respect_your_recent_choices(tmp_path, monkeypatch):
    conn = get_connection(tmp_path / "a.db")
    PB.set_status(conn, "trend_pullback", "XAUUSD", "live", by="you")
    PB.set_status(conn, "range_reversion", "XAUUSD", "live", by="kora")
    monkeypatch.setattr(PB, "suggestions", lambda c: [
        {"setup": "breakout_retest", "code": "XAUUSD", "name": "Breakout retest", "status": "training", "to": "live", "why": "x"},
        {"setup": "trend_pullback", "code": "XAUUSD", "name": "Trend pullback", "status": "live", "to": "training", "why": "y"},
        {"setup": "range_reversion", "code": "XAUUSD", "name": "Range reversion", "status": "live", "to": "training", "why": "z"}])
    done = AP.apply_suggestions(conn)
    assert len(done) == 1 and "Range reversion" in done[0]                 # demotion applied
    assert PB.status(conn, "breakout_retest", "XAUUSD") == "training"     # promotion never applied (policy P1)
    assert PB.status(conn, "trend_pullback", "XAUUSD") == "live"          # you set it by hand; left alone


def test_due(tmp_path):
    conn = get_connection(tmp_path / "a.db")
    on = {"autopilot": {"enabled": True, "every_hours": 24}}
    assert AP.due(conn, on)
    kv_set(conn, AP.KEY_LOG, {"last_at": datetime.now(timezone.utc).isoformat()})
    assert not AP.due(conn, on)
    kv_set(conn, "autopilot_now", True)
    assert AP.due(conn, on)
    assert AP.due(conn, {"autopilot": {"enabled": False}})      # "Run now" works even when the schedule is off
    conn.execute("DELETE FROM kv WHERE key = 'autopilot_now'")
    assert not AP.due(conn, {"autopilot": {"enabled": False}})


def test_run_end_to_end_logs_and_rotates(tmp_path, monkeypatch):
    conn = get_connection(tmp_path / "a.db")
    monkeypatch.setattr(AP, "_claude_ideas", lambda c, codes: [])
    data = {tf: _walk(2500, seed=i, tf_min=m) for i, (tf, m) in enumerate((("M5", 5), ("M15", 15), ("H1", 60), ("H4", 240)))}
    settings = {"watchlist": ["XAUUSD"], "research_universe": [], "autopilot": {"auto_promote": False}}
    res = AP.run(conn, lambda m, tf, n: data[tf][-n:], lambda c: 0.0, settings, budget_minutes=0.5, seed=1)
    assert res["tried"] > 0 and res["instruments"]
    log = kv_get(conn, AP.KEY_LOG)
    assert log["last_at"] and log["runs"] and "cursor" in log


def test_candle_store_merges_and_skips_sim(tmp_path):
    db = tmp_path / "c.db"
    a = _walk(100)
    assert CS.save("sim", "X", "H1", a, path=db) == 0
    CS.save("deriv", "X", "H1", a[:60], path=db)
    changed = [dict(c) for c in a[50:]]
    changed[0]["close"] = 999.0                    # a re-fetched (corrected / still-forming) bar replaces the stored one
    CS.save("deriv", "X", "H1", changed, path=db)
    got = CS.load("deriv", "X", "H1", path=db)
    assert len(got) == 100 and [c["time"] for c in got] == [c["time"] for c in a]
    assert got[50]["close"] == 999.0
    assert len(CS.load("deriv", "X", "H1", bars=30, path=db)) == 30
    assert CS.load("deriv", "X", "M5", path=db) == []
