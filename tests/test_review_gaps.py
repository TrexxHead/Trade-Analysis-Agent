"""Gaps found while reconciling the 161-item review (S0.08): A27/A29 drawdown pause, A28 averaging down, A31 abnormal bars."""
from datetime import datetime, timedelta, timezone

from src.governance import drawdown as DD
from src.governance import policy as P
from src.governance.decision import decide

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _hist(values):
    return [[(T0 + timedelta(hours=i)).isoformat(), v] for i, v in enumerate(values)]


# ------------------------------------------------------------------ A27: flow-adjusted drawdown
def test_deposit_does_not_hide_a_loss_and_withdrawal_is_not_a_loss():
    # 100 -> 80 (a real 20% loss), then a 50 deposit -> 130: raw equity is at a new high, the real drawdown is still 20%
    h = _hist([100, 80, 130])
    raw = DD.measure(h, [], flows_known=False)
    adj = DD.measure(h, [{"time": (T0 + timedelta(hours=1, minutes=30)).isoformat(), "amount": 50}])
    assert raw["drawdown"] == 0.0
    assert abs(adj["drawdown"] - 0.20) < 1e-9 and adj["flows_counted"] == 1
    # 100 -> 60 after withdrawing 40: no trading loss at all
    w = DD.measure(_hist([100, 60]), [{"time": (T0 + timedelta(minutes=30)).isoformat(), "amount": -40}])
    assert w["drawdown"] == 0.0
    assert DD.measure(_hist([100]), [])["drawdown"] is None          # one reading: not measurable, not zero


def test_flows_come_only_from_balance_deals_and_merge_by_id():
    deals = [{"id": 1, "type": "DEAL_TYPE_BUY", "time": "2026-12-01T00:00:00+00:00", "profit": 5},
             {"id": 2, "type": 2, "time": "2026-12-02T00:00:00+00:00", "profit": 50},
             {"id": 3, "type": "DEAL_TYPE_BALANCE", "time": "2026-12-03T00:00:00+00:00", "profit": -20}]
    fl = DD.flows_from_deals(deals)
    assert [f["amount"] for f in fl] == [50.0, -20.0]
    assert len(DD.merge_flows(fl, fl)) == 2


def _inp(**kw):
    cand = {"setup": "trend_pullback", "direction": "long", "entry_type": "market", "entry": 100.0, "stop": 99.0,
            "tp1": 102.5, "rr1": 2.5, "sizing": {"tradable": True}, "confidence": 70}
    inp = {"now": T0, "code": "XAUUSD", "kind": "Metals", "source": "mt5", "cand": cand, "gov": kw.pop("gov", {}),
           "quote": {"updated_at": T0.isoformat(), "price": 100.0, "bid": 99.98, "ask": 100.02},
           "bar_time": (T0 - timedelta(minutes=30)).isoformat(), "tf_minutes": 60, "market_open": True,
           "account": {"mode": "live", "age_s": 10}, "positions": [], "interval_s": 900, "service_age_s": 30,
           "calendar": {"age_h": 1, "next_high_min": None}, "calibrated_at": T0.isoformat(),
           "limits": {"reviews_today": 0, "drawdown": kw.pop("drawdown", None)},
           "scope": {"state": P.APPROVED, "approved": True}, "signal": {}}
    inp.update(kw)
    return inp


def _codes(d):
    return [r["code"] for r in d["reasons"]]


def test_drawdown_pause_is_off_by_default_and_blocks_only_new_setups_when_on():
    dd = {"drawdown": 0.12}
    assert "RISK_DRAWDOWN_PAUSE" not in _codes(decide(_inp(drawdown=dd)))                       # default 0 = off
    on = decide(_inp(drawdown=dd, gov={"drawdown_pause_pct": 10}))
    assert "RISK_DRAWDOWN_PAUSE" in _codes(on) and on["status"] != P.ELIGIBLE_FOR_REVIEW
    assert "12.0% below the high" in str(on["reasons"])
    assert "RISK_DRAWDOWN_PAUSE" not in _codes(decide(_inp(drawdown=dd, gov={"drawdown_pause_pct": 15})))
    assert "RISK_DRAWDOWN_PAUSE" not in _codes(decide(_inp(drawdown={"drawdown": None}, gov={"drawdown_pause_pct": 5})))
    assert P.setting({"drawdown_pause_pct": 90}, "drawdown_pause_pct") == 50                    # clamped
    assert "Position warnings still work" in P.R["RISK_DRAWDOWN_PAUSE"][1]


def test_drawdown_setting_is_logged_with_a_reason_and_shown(tmp_path, monkeypatch):
    from tests.test_today import _client
    from src.store.db import kv_get, kv_set
    c, conn = _client(tmp_path, monkeypatch)
    kv_set(conn, "equity_history", _hist([100, 90]))
    conn.commit()
    assert c.post("/api/governance", json={"action": "policy", "drawdown_pause_pct": 10}).status_code == 400   # no reason
    r = c.post("/api/governance", json={"action": "policy", "drawdown_pause_pct": 10, "reason": "protect the account"})
    assert r.status_code == 200 and r.get_json()["drawdown_pause_pct"] == 10
    assert kv_get(conn, "settings")["governance"]["drawdown_pause_pct"] == 10
    html = c.get("/governance").get_data(as_text=True)
    assert "Pause at a drawdown" in html and "10.0%" in html and "flows unknown" in html


# ------------------------------------------------------------------ A28: averaging down
def test_adding_to_a_losing_position_is_flagged_but_adding_to_a_winner_is_not():
    from src.analysis.rules import evaluate_trades, load_rules
    rules = load_rules("config/rules.yaml")

    def tr(i, d, op, o, c):
        return {"id": str(i), "symbol": "XAUUSD", "direction": d, "open_price": op, "pnl": 1.0, "volume": 0.01,
                "open_time": (T0 + timedelta(hours=o)).isoformat(), "close_time": (T0 + timedelta(hours=c)).isoformat()}
    trades = [tr(1, "buy", 2650.0, 0, 5), tr(2, "buy", 2640.0, 1, 5),     # bought lower while #1 was losing
              tr(3, "buy", 2660.0, 2, 5),                                 # bought higher: stacking a winner
              tr(4, "sell", 2700.0, 6, 9), tr(5, "sell", 2710.0, 7, 9)]   # sold higher while short was losing
    flags = evaluate_trades(trades, rules)
    hit = {k for k, v in flags.items() if any(f["rule_id"] == "added_to_loser" for f in v)}
    assert hit == {"2", "5"}
    assert any(m["id"] == "added_to_loser" for m in rules["mistakes"])


# ------------------------------------------------------------------ A31: abnormal bars, past-only and per market
def _bars(n, rng=1.0, last=None, tf_min=60):
    end = T0
    out = [{"time": (end - timedelta(minutes=tf_min * (n - k))).isoformat(), "open": 100, "high": 100 + rng * (1 + (k % 7) / 10),
            "low": 100, "close": 100.2} for k in range(n)]
    if last is not None:
        out[-1] = dict(out[-1], high=100 + last)
    return out


def test_abnormal_bar_uses_the_markets_own_history_and_turns_the_decision_to_watch():
    from src.ingest import quality as Q
    assert Q.abnormal_bar(_bars(300), "H1", T0) is None
    hit = Q.abnormal_bar(_bars(300, last=8.0), "H1", T0)
    assert hit and hit["kind"] == "abnormal range"
    assert Q.abnormal_bar(_bars(100, last=8.0), "H1", T0) is None                       # too little history to judge
    spiky = _bars(300, rng=1.0)
    for k in range(0, 299, 10):                                                          # a market where big bars are normal
        spiky[k] = dict(spiky[k], high=109)
    assert Q.abnormal_bar(spiky[:-1] + [dict(spiky[-1], high=108.5)], "H1", T0) is None
    broken = _bars(300)
    broken[-1] = dict(broken[-1], high=90)                                               # high below low: a feed fault
    assert Q.abnormal_bar(broken, "H1", T0)["kind"] == "impossible bar"
    d = decide(_inp(bar_abnormal=hit))
    assert "DATA_ABNORMAL_BAR" in _codes(d) and d["status"] != P.ELIGIBLE_FOR_REVIEW


def test_gate_runs_the_abnormal_check_on_finished_bars(tmp_path):
    from src.governance import gate as G
    from src.ops import sandbox as SB
    conn = SB.env_db(tmp_path / "g.db")
    env = G.Env.load(conn, source="mt5", now=SB.NOW)
    rep = SB.report()
    bars = _bars(300, last=8.0)
    shift = SB.NOW.replace(minute=0, second=0, microsecond=0) - T0 - timedelta(hours=1)
    bars = [dict(b, time=(datetime.fromisoformat(b["time"]) + shift).isoformat()) for b in bars]
    G.evaluate_report(env, rep, SB.META, {"H1": bars})
    assert rep["bar_check"]["kind"] == "abnormal range"
    assert "DATA_ABNORMAL_BAR" in [r["code"] for r in rep["candidates"][0]["decision"]["reasons"]]
