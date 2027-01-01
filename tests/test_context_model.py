import random

from src.analyst import context_model as CM


def _samples(n, informative, seed=1):
    rnd = random.Random(seed)
    out = []
    for k in range(n):
        x = [rnd.uniform(-1, 1) for _ in CM.FEATURES]
        p = 0.5 + (0.3 * x[0] if informative else 0.0)   # 'trend_agree' drives the win odds
        r = 1.5 if rnd.random() < p else -1.0
        out.append({"time": f"2025-01-01T00:00:{k:06d}", "x": x, "r": r, "rr1": 1.5})
    return out


def test_learns_a_real_context_edge_and_switches_on():
    m = CM.fit_one(_samples(1200, True))
    assert m["enabled"], m["note"]
    assert m["test"]["kept_avg"] > m["test"]["base_avg"]
    assert m["w"][0] == max(m["w"])                     # the informative feature dominates
    good = CM.judge(m, [0.9] + [0.0] * (len(CM.FEATURES) - 1), 1.5)
    bad = CM.judge(m, [-0.9] + [0.0] * (len(CM.FEATURES) - 1), 1.5)
    assert good["verdict"] == "favourable" and good["adj"] > 0
    assert bad["verdict"] == "unfavourable" and bad["adj"] < 0
    assert "trend" in CM.describe(good)


def test_stays_in_shadow_mode_on_noise():
    for seed in (2, 3, 4):
        m = CM.fit_one(_samples(1200, False, seed))
        assert not m["enabled"], m["note"]
        j = CM.judge(m, [0.5] * len(CM.FEATURES), 1.5)
        assert j["adj"] == 0 and not j["live"]


def test_too_few_samples():
    m = CM.fit_one(_samples(50, True))
    assert not m["enabled"] and "needs" in m["note"]
    assert CM.judge(m, [0.0] * len(CM.FEATURES), 1.5) is None


def test_replay_features_are_causal_and_shaped():
    from tests.test_autopilot import _walk
    from src.analyst.calibration import replay
    c = _walk(1500, seed=5, drift=0.0002, tf_min=60)
    trades = replay(c, {"code": "XAUUSD", "digits": 2})
    assert trades
    for t in trades[:50]:
        assert len(t["x"]) == len(CM.FEATURES)
    # features at a bar must not change when future bars are appended
    from src.analyst.technical import Features
    f_short, f_long = Features(c[:900]), Features(c)
    cand = {"direction": "long", "rr1": 2.0, "risk_atr": 1.2, "score": 60, "entry_type": "limit"}
    assert CM.features(f_short, 899, {"trend_score": 0.4}, cand) == CM.features(f_long, 899, {"trend_score": 0.4}, cand)


def test_plan_context_roundtrip(tmp_path):
    from src.store import db
    conn = db.get_connection(tmp_path / "t.db")
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "grade": "B", "confidence": 60,
            "entry_type": "limit", "entry": 1.0, "stop": 0.9, "tp1": 1.2, "tp2": 1.3, "rr1": 2.0, "ctx_x": [0.1] * len(CM.FEATURES)}
    assert db.record_plan(conn, "k1", "XAUUSD", cand, 2, None)
    pid = db.open_plans(conn)[0]["id"]
    db.resolve_plan_row(conn, pid, "won", 2.0)
    fs = CM.forward_samples(conn)
    assert len(fs) == 1 and fs[0]["r"] == 2.0 and len(fs[0]["x"]) == len(CM.FEATURES)


def test_per_instrument_models_and_fallback():
    a = [{**s, "code": "CRASH1000"} for s in _samples(900, True, 7)]
    b = [{**s, "code": "EURUSD"} for s in _samples(900, False, 8)]
    store = CM.train(a + b)
    assert store["by_code"]["CRASH1000"]["enabled"] and not store["by_code"]["EURUSD"]["enabled"]
    x = [0.9] + [0.0] * (len(CM.FEATURES) - 1)
    assert CM.judge(store, x, 1.5, "CRASH1000")["live"]
    assert CM.model_for(store, "EURUSD") is store["global"]
    assert "CRASH1000" in store["note"]
