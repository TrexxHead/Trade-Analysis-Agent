"""Jan 2027 analysis workspace (from the two TradingView reviews): weekly candles, ranked market search, the
position tool, guardrails, gold/silver checklists, multi-chart layouts and the overfitting checks."""
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.analyst import checklist as CK
from src.analyst import guardrails as GR
from src.analyst import plan_tool as PT
from src.dashboard import search as SR
from src.governance import overfit as OF
from src.ingest import asof as AO
from src.ingest import resample as RS
from src.store.db import get_connection, kv_set
from tests.test_today import _client

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def _daily(n=30, start=datetime(2026, 11, 30, tzinfo=UTC)):           # 2026-11-30 is a Monday
    out, p = [], 100.0
    for i in range(n):
        o = p
        p = p + (1 if i % 3 else -2)
        out.append({"time": (start + timedelta(days=i)).isoformat(), "open": o, "high": max(o, p) + 0.5, "low": min(o, p) - 0.5, "close": p, "volume": 10})
    return out


# ---------------------------------------------------------------- weekly candles
def test_weekly_candles_start_monday_and_only_use_their_own_days():
    d = _daily(16)
    w = RS.weekly(d)
    assert [x["time"][:10] for x in w] == ["2026-11-30", "2026-12-07", "2026-12-14"]
    first = d[:7]
    assert w[0]["open"] == first[0]["open"] and w[0]["close"] == first[-1]["close"]
    assert w[0]["high"] == max(x["high"] for x in first) and w[0]["low"] == min(x["low"] for x in first)
    assert w[0]["bars"] == 7 and w[-1]["bars"] == 2 and w[0]["volume"] == 70
    # the newest week is still forming until Monday 00:00 UTC of the next week
    assert RS.forming(w[-1], 604800, datetime(2026, 12, 16, tzinfo=UTC))
    assert not RS.forming(w[-1], 604800, datetime(2026, 12, 21, tzinfo=UTC))


def test_weekly_bar_is_not_known_before_the_week_closes():
    assert AO.TF_MIN["W1"] == 7 * 24 * 60           # as-of views never treat a weekly bar as known after an hour


def test_chart_api_serves_w1_with_the_server_clock(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    from src.ingest import history as HIST
    seen = {}

    def fake_get_sync(store, code, tf, count, fetch):
        seen["tf"], seen["count"] = tf, count
        return _daily(40), 0
    monkeypatch.setattr(HIST, "get_sync", fake_get_sync)
    d = c.get("/api/chart/XAUUSD?tf=W1&count=60").get_json()
    assert seen["tf"] == "D1" and seen["count"] == 420                    # weeks are built from daily bars
    assert d["tf"] == "W1" and d["tf_seconds"] == 604800 and d["now"] and "forming" in d
    assert all(datetime.fromisoformat(k["time"]).weekday() == 0 for k in d["candles"])
    bad = c.get("/api/chart/XAUUSD?tf=H7")
    assert bad.status_code == 400 and "Unknown timeframe" in bad.get_json()["error"]
    assert "W1 is for reading" in c.get("/api/strategy-marks?code=XAUUSD&tf=W1&ref=x").get_json()["error"]


# ---------------------------------------------------------------- ranked search
CAT = [{"code": c, "name": n, "kind": k, "deriv_symbol": "x"} for c, n, k in (
    ("GOLDIDX", "Gold Basket", "Synthetics"), ("XAUUSD", "Gold", "Metals"), ("XAGUSD", "Silver", "Metals"),
    ("AUDUSD", "Australian Dollar / USD", "Forex"), ("V75", "Volatility 75", "Synthetics"), ("V75S", "Volatility 75 (1s)", "Synthetics"),
    ("EURUSD", "Euro / USD", "Forex"), ("EURGBP", "Euro / Pound", "Forex"), ("NAS100", "US Tech 100", "Indices"))]


def test_search_puts_the_obvious_market_first():
    top = lambda q, **kw: [r["label"] for r in SR.rank(q, CAT, [], **kw)][:2]
    assert top("XAU")[0] == "XAUUSD" and top("xau")[0] == "XAUUSD"
    assert top("gold") == ["XAUUSD", "GOLDIDX"]          # the word you meant beats a ticker that starts with it
    assert top("v75")[0] == "V75" and top("vol 75")[0] == "V75" and top("nasdaq")[0] == "NAS100"
    assert top("eur")[0] == "EURGBP" and top("eur", recents=["EURUSD"])[0] == "EURUSD"      # recents lift within a tier
    assert top("eur", favourites={"EURUSD"})[0] == "EURUSD"
    assert SR.rank("zzz", CAT, []) == []
    r = SR.rank("xau", CAT, [], quoted={"XAUUSD"})[0]
    assert r["href"] == "/charts?code=XAUUSD" and r["alt_href"] == "/kora/XAUUSD" and r["live"] is True


def test_search_api_covers_every_catalogue_market(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    res = c.get("/api/search?q=xau").get_json()["results"]
    assert res[0]["label"] == "XAUUSD" and res[0]["fav"] is True         # XAUUSD is on this test's watchlist
    assert any(r["label"] == "GOLDIDX" for r in c.get("/api/search?q=gold").get_json()["results"])   # a generated Deriv market
    assert c.get("/api/search?q=").get_json() == {"results": []}
    assert any(r["href"] == "/charts/mtf" for r in c.get("/api/search?q=multi").get_json()["results"])


# ---------------------------------------------------------------- position tool (display only)
SPEC = {"tick_size": 0.01, "tick_value": 0.01, "volume_min": 0.01, "volume_step": 0.01}    # $0.01 per 0.01 move per lot


def test_position_tool_charges_the_spread_and_sizes_from_equity():
    sc = PT.scenario("buy", 100.0, 99.0, 102.0, spec=SPEC, equity=1000.0, risk_pct=1.0, spread=0.10)
    assert sc["display_only"] is True
    assert sc["rr_gross"] == pytest.approx(2.0) and sc["rr_net"] == pytest.approx(1.9 / 1.1)
    assert sc["spread_pct_of_stop"] == pytest.approx(10.0) and "spread is 10% of the stop" in sc["warnings"]
    sz = sc["sizing"]                                      # risk per lot = 1.1 / 0.01 * 0.01 = $1.10; $10 target -> 9.09 lots
    assert sz["lots"] == pytest.approx(9.09) and sz["risk_usd"] <= 10.0 + 1e-9
    txt = PT.describe(sc, 2)
    assert "after the spread" in txt["html"] and "never places or sizes a trade" in txt["html"] and txt["chart"]["lots"] == "9.09"


def test_position_tool_blocks_nonsense_and_says_when_the_min_lot_is_too_big():
    assert "below the entry" in PT.scenario("buy", 100, 101, 103, spec=SPEC, equity=100)["error"]
    assert "above the entry" in PT.scenario("sell", 100, 99, 97, spec=SPEC, equity=100)["error"]
    big = {**SPEC, "volume_min": 1.0, "tick_value": 1.0}
    sc = PT.scenario("sell", 100, 110, 80, spec=big, equity=1.51, risk_pct=1.0, max_risk_pct=3.0, spread=None)
    assert sc["sizing"]["tradable"] is False and "no live spread yet" in sc["warnings"]
    assert "before the spread" in PT.describe(sc)["html"]            # never "after the spread" when it isn't known
    none = PT.scenario("buy", 100, 99, 102, spec=None, equity=None, spread=0.1)
    assert none["sizing"]["tradable"] is None and PT.describe(none)["chart"]["lots"] is None


def test_size_api_reads_contract_equity_and_live_spread(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    kv_set(conn, "symbol_specs", {"XAUUSD": SPEC})
    conn.execute("INSERT OR REPLACE INTO quotes (code, bid, ask, price, updated_at) VALUES ('XAUUSD', 99.95, 100.05, 100, ?)",
                 (datetime.now(UTC).isoformat(),))
    conn.commit()
    d = c.post("/api/size", json={"code": "XAUUSD", "direction": "buy", "entry": 100, "stop": 99, "tp": 102}).get_json()
    assert d["spread"] == pytest.approx(0.1) and d["sizing"]["lots"] > 0 and d["chart"]["risk_text"]
    conn.execute("UPDATE quotes SET ask = bid WHERE code = 'XAUUSD'")    # one-price feed: spread unknown, not zero
    conn.commit()
    d = c.post("/api/size", json={"code": "XAUUSD", "direction": "buy", "entry": 100, "stop": 99, "tp": 102}).get_json()
    assert d["spread"] is None
    assert c.post("/api/size", json={"code": "XAUUSD", "direction": "buy", "entry": 100, "stop": 101}).status_code == 400


# ---------------------------------------------------------------- guardrails (informational)
NOW = datetime(2027, 1, 5, 18, 0, tzinfo=UTC)          # 13:00 New York


def _t(i, pnl, opened, closed, acct="1"):
    return {"id": str(i), "account_id": acct, "pnl": pnl, "open_time": opened.isoformat(), "close_time": closed.isoformat()}


def test_guardrails_warn_at_the_daily_loss_and_trade_count():
    s = {"guardrails": {"daily_loss_pct": 4, "max_trades_day": 3}}
    day = NOW.replace(hour=15)
    trades = [_t(1, -2.0, day, day), _t(2, -1.5, day, day + timedelta(minutes=30)),
              _t(3, -9.0, day - timedelta(days=1), day - timedelta(days=1)),                 # yesterday: not counted
              _t(4, -50.0, day, day, acct="demo1")]                                          # demo: not counted
    g = GR.status(s, trades, [{"open_time": day.isoformat(), "ticket": 9}], equity=96.5, demo_of=lambda a: a == "demo1", now=NOW)
    assert g["today"]["closed_pnl"] == -3.5 and g["today"]["opened_n"] == 3
    keys = {w["key"]: w["level"] for w in g["warnings"]}
    assert keys == {"daily_loss": "warn", "max_trades": "stop"}            # 3.5% of 100 is close to 4%; 3 of 3 trades
    g2 = GR.status(s, trades + [_t(5, -1.0, day, day)], [], 95.5, lambda a: a == "demo1", NOW)
    assert any(w["key"] == "daily_loss" and w["level"] == "stop" for w in g2["warnings"])
    assert GR.status({}, trades, [], 96.5, None, NOW)["warnings"] == []              # limits are off until you set them
    assert GR.spread_warning(0.3, 1.0, {}) and GR.spread_warning(0.05, 1.0, {}) is None


def test_guardrail_day_is_the_new_york_day():
    late = datetime(2027, 1, 6, 3, 0, tzinfo=UTC)           # 22:00 New York on Jan 5
    st = GR.today_stats([_t(1, -1, late, late)], [], None, now=datetime(2027, 1, 6, 4, 0, tzinfo=UTC))
    assert st["day"] == "2027-01-05" and st["closed_n"] == 1


def test_settings_api_clamps_guardrails(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    assert c.post("/api/settings", json={"guardrails": {"daily_loss_pct": 500, "max_trades_day": -3}}).status_code == 200
    from src.analyst.config import get_settings
    g = get_settings(get_connection(tmp_path / "t.db"))["guardrails"]
    assert g["daily_loss_pct"] == 50 and g["max_trades_day"] == 0 and g["spread_warn_pct"] == 10


# ---------------------------------------------------------------- gold / silver checklist
def _m15(start, bars):
    out = []
    for i, (o, h, l, c) in enumerate(bars):
        out.append({"time": (start + timedelta(minutes=15 * i)).isoformat(), "open": o, "high": h, "low": l, "close": c})
    return out


def test_model_a_checklist_walks_sweep_bos_and_gap():
    start = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)
    bars = [(100 + i * 0.1, 100.3 + i * 0.1, 99.8 + i * 0.1, 100.1 + i * 0.1) for i in range(32)]     # drifting up
    bars += [(103.2 + i * 0.05, 103.5 + i * 0.05, 103.0 + i * 0.05, 103.3 + i * 0.05) for i in range(16)]   # 08:00-12:00 UTC: bullish 4H
    lo = min(b[2] for b in bars[32:48])
    bars += [(104.0, 104.1, 103.6, 103.9), (103.9, 104.0, lo - 0.2, 103.8),                       # wick below the 4H low, close back in
             (103.8, 104.0, 103.7, 103.95), (103.95, 104.2, 103.9, 104.1), (104.1, 104.9, 104.05, 104.8),
             (104.8, 105.6, 104.5, 105.5), (105.5, 105.9, 105.4, 105.8)]
    steps = {s["key"]: s["state"] for s in CK.model_a(_m15(start, bars))}
    assert steps["a_4h"] == CK.MET and steps["a_sweep"] == CK.MET and steps["a_bos"] == CK.MET and steps["a_fvg"] == CK.MET


def test_checklist_uses_finished_bars_only_and_is_gold_silver_only():
    start = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)
    c = _m15(start, [(1, 2, 0.5, 1.5)] * 5)
    assert len(CK.finished(c, 900, start + timedelta(minutes=70))) == 4          # the bar that opened at 01:00 is still open
    assert CK.build("EURUSD", c)["supported"] is False
    b = CK.build("XAUUSD", c, now=start + timedelta(hours=3))
    assert b["informational"] and [m["id"] for m in b["models"]] == ["A", "D"] and "not evidence of an edge" in b["note"]
    assert CK.session_step(datetime(2027, 1, 5, 15, 0, tzinfo=UTC))["state"] == CK.MET              # London + New York
    assert CK.session_step(datetime(2027, 1, 5, 3, 0, tzinfo=UTC))["state"] == CK.NOT


# ---------------------------------------------------------------- multi-chart layouts
def test_multi_chart_layouts_from_the_url(tmp_path, monkeypatch):
    import src.dashboard.app as A
    c, conn = _client(tmp_path, monkeypatch)
    assert A.parse_panes("XAUUSD:H4,XAGUSD:M15,NOPE:H1,XAUUSD:H9", "XAUUSD") == [{"code": "XAUUSD", "tf": "H4"}, {"code": "XAGUSD", "tf": "M15"}]
    assert len(A.parse_panes(",".join(["XAUUSD:H1"] * 6), "XAUUSD")) == 4
    html = c.get("/charts/mtf?code=XAUUSD&p=XAUUSD:H1,XAGUSD:H1").get_data(as_text=True)
    assert "lay-2" in html and 'data-pane-code="1"' in html               # different markets: a market picker per chart
    same = c.get("/charts/mtf?code=XAUUSD&p=XAUUSD:H4,XAUUSD:D1,XAUUSD:W1,XAUUSD:M5").get_data(as_text=True)
    assert "lay-4" in same and 'data-pane-code="' not in same and 'data-chart="W1"' in same
    unlinked = c.get("/charts/mtf?code=XAUUSD&p=XAUUSD:H4,XAUUSD:H1&same=0").get_data(as_text=True)
    assert 'data-pane-code="0"' in unlinked


def test_chart_page_has_the_new_workspace_and_still_no_order_controls(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    html = c.get("/charts?code=XAUUSD&tf=M15").get_data(as_text=True)
    for bit in ('data-tf="W1"', 'id="style-sel"', 'id="btn-sess"', 'id="btn-obj"', 'id="btn-view"', 'id="ck-side"', "keys 1–8"):
        assert bit in html, bit
    low = html.lower()
    assert "place order" not in low and "buy now" not in low and "sell now" not in low
    assert 'id="ck-side"' not in c.get("/charts?code=EURUSD&tf=M15").get_data(as_text=True)


# ---------------------------------------------------------------- overfitting checks
def test_deflated_sharpe_discounts_the_best_of_many_tries():
    r = random.Random(3)
    series = [[r.gauss(0, 1) for _ in range(60)] for _ in range(200)]
    best = max(series, key=OF.sharpe)
    srs = [OF.sharpe(s) for s in series]
    m = sum(srs) / len(srs)
    v = sum((x - m) ** 2 for x in srs) / (len(srs) - 1)
    assert OF.sharpe(best) > 0.3                                             # looks good on its own...
    assert OF.deflated_sharpe(best, 200, v)["dsr"] < 0.95                    # ...but not after 200 tries
    edge = [r.gauss(0.6, 1) for _ in range(120)]
    assert OF.deflated_sharpe(edge, 200)["dsr"] > 0.95
    assert OF.deflated_sharpe([1, 2], 5)["dsr"] is None
    assert OF.expected_max_sr(1, 0.02) == 0.0 and OF.expected_max_sr(100, 0.02) > OF.expected_max_sr(10, 0.02)


def test_pbo_separates_luck_from_a_real_edge():
    r = random.Random(5)
    noise = [OF.pbo([[r.gauss(0, 1) for _ in range(40)] for _ in range(8)])["pbo"] for _ in range(12)]
    assert 0.3 < sum(noise) / len(noise) < 0.7                                # picking the in-sample winner of noise is a coin toss
    real = OF.pbo([[r.gauss(0, 1) + (3 if j == 0 else 0) for j in range(40)] for _ in range(8)])
    assert real["pbo"] == 0.0 and real["splits"] == 70
    assert OF.pbo([[1.0, 2.0]] * 3)["pbo"] is None                           # odd number of blocks


def test_block_matrix_sums_r_by_time_block():
    rs, times = [1.0, -0.5, 2.0], ["2026-01-01T00:00:00+00:00", "2026-01-01T10:00:00+00:00", "2026-01-02T23:00:00+00:00"]
    M = OF.block_matrix([(rs, times), ([], [])], "2026-01-01T00:00:00+00:00", "2026-01-03T00:00:00+00:00", 2)
    assert M == [[0.5, 0.0], [2.0, 0.0]]


def test_permutation_importance_finds_the_feature_that_matters():
    r = random.Random(9)
    X = [[r.random(), r.random()] for _ in range(400)]
    ys = [1 if x[0] > 0.5 else 0 for x in X]
    imp = OF.permutation_importance(lambda x: 0.9 if x[0] > 0.5 else 0.1, X, ys, ["signal", "noise"])
    assert imp[0]["feature"] == "signal" and imp[0]["importance"] > 0.5 and abs(imp[1]["importance"]) < 1e-9


def test_context_model_reports_feature_importance():
    from src.analyst import context_model as CM
    r = random.Random(2)
    samples = []
    for i in range(600):
        x = [r.random() for _ in CM.FEATURES]
        samples.append({"time": f"2026-01-01T{i // 60:02d}:{i % 60:02d}:00", "x": x, "r": 1.0 if x[0] > 0.5 else -1.0, "rr1": 1.0})
    m = CM.fit_one(samples)
    assert m["importance"] and m["importance"][0]["feature"] == CM.FEATURES[0]


def test_lab_records_deflated_sharpe_and_search_pbo(monkeypatch):
    from src.analyst import autopilot as AP
    r = random.Random(4)
    ho = {"rs": [r.gauss(0.4, 1) for _ in range(80)], "times": [f"2026-02-{1 + i % 27:02d}T10:00:00+00:00" for i in range(80)],
          "n": 80, "expectancy": 0.4, "pf": 1.8, "win_rate": 55}
    st = {"n": 100, "expectancy": 0.3, "pf": 1.5, "win_rate": 52}
    out = {"tried": 50, "holdout": 0, "born": [], "pbo": 0.25,
           "finalists": [{"idea": {"params": {"entry_tf": "H1"}, "origin": "autopilot", "label": "t"}, "st": st, "vb": st, "ho": ho,
                          "prior": 0, "p": 0.0001}]}
    born = AP.judge(out, 3, "XAUUSD", "H1", "2026-03-01T00:00:00+00:00")
    ev = born[0]["evidence"]
    assert ev["deflated_sharpe"] is not None and 0 <= ev["deflated_sharpe"] <= 1 and ev["search_pbo"] == 0.25


# ---------------------------------------------------------------- browser-side time zones (skipped where node isn't installed)
@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_session_clock_follows_daylight_saving():
    js = ("global.window={KORA:{}};global.requestAnimationFrame=()=>0;require(%r);const K=window.KORA;"
          "const f=(z,ms,h,m)=>new Date(K.zoneTime(z,ms,h,m)).toISOString().slice(11,16);"
          "console.log([f('America/New_York',Date.UTC(2026,11,31,12),9,30),f('America/New_York',Date.UTC(2026,6,15,12),9,30),"
          "f('Europe/London',Date.UTC(2026,6,15,12),8,0),f('America/New_York',Date.UTC(2026,2,8,12),5,0)].join(' '))"
          % str(ROOT / "src/dashboard/static/chart.js"))
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20, encoding="utf-8").stdout.strip()
    assert out == "14:30 13:30 07:00 09:00"
