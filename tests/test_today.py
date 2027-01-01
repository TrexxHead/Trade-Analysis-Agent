"""K08 Today board, K01-e readiness checklist and K09 chart workspace: read-only, real data only, no account numbers."""
import json
from datetime import datetime, timedelta, timezone

from src.dashboard import today as TD
from src.governance import confidence as CF
from src.governance import ledger as GL
from src.governance import policy as P
from src.store.db import get_connection, kv_set, save_analysis

NOW = datetime.now(timezone.utc)


def _decision(status, reasons=()):
    return {"status": status, "label": P.LABEL[status], "tone": P.TONE[status], "reasons": [P.reason(r) for r in reasons],
            "scope": "trend_pullback|XAUUSD", "expires_at": (NOW + timedelta(hours=1)).isoformat(), "decision_id": 7}


def _cand(status, reasons=(), **kw):
    return {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "timeframe": "H1", "entry_type": "limit",
            "entry": 100.0, "stop": 99.0, "tp1": 102.0, "tp2": 103.0, "rr1": 2.0, "confidence": 66, "grade": "B", "distance_atr": 0.3,
            "invalidation": "H1 close below 99", "decision": _decision(status, reasons), **kw}


def _rep(*cands):
    return {"code": "XAUUSD", "digits": 2, "price": 100.2, "atr": 1.0, "bias": "Bullish", "confidence": 70, "exec_tf": "H1",
            "regime": {"primary": "Trending"}, "key_levels": [], "candidates": list(cands), "bar_closed": True,
            "verdict": "Watch only: Trend pullback long.", "decision": _decision(P.WATCH)}


def _db(tmp_path, settings=None):
    conn = get_connection(tmp_path / "t.db")
    GL.ensure(conn)
    kv_set(conn, "settings", {"watchlist": ["XAUUSD", "XAGUSD"], **(settings or {})})
    kv_set(conn, "account", {"type": "REAL", "login": 99887766, "equity": 50.0, "balance": 50.0})
    kv_set(conn, "terminal_account", {"login": 99887766, "type": "REAL", "at": NOW.isoformat()})
    kv_set(conn, "account_seen", {"at": NOW.isoformat()})
    return conn


def test_today_counts_and_orders_decisions(tmp_path):
    conn = _db(tmp_path)
    save_analysis(conn, "XAUUSD", "c1", _rep(_cand(P.NOT_ELIGIBLE, ["COST_SPREAD_HIGH"]), _cand(P.ELIGIBLE_FOR_REVIEW),
                                             _cand(P.WATCH, ["SCOPE_NOT_APPROVED"])))
    t = TD.build(conn, NOW)
    assert t["counts"] == {"eligible": 1, "watch": 1, "blocked": 1, "none": 0}
    assert [c["bucket"] for c in t["cards"]] == ["eligible", "watch", "blocked"]
    xag = next(m for m in t["markets"] if m["code"] == "XAGUSD")
    assert xag["missing"]                                   # no analysis: said plainly, nothing invented
    assert t["account"]["mode"] == "live"
    assert "99887766" not in json.dumps(t, default=str)      # never the account number
    assert "readiness" not in t["cards"][0]                  # opt-in, off by default


def test_readiness_checklist_is_opt_in_and_honest(tmp_path):
    conn = _db(tmp_path, {"readiness_checklist": True})
    save_analysis(conn, "XAUUSD", "c1", _rep(_cand(P.NOT_ELIGIBLE, ["LATE_ENTRY", "RISK_EXISTING_POSITION"], distance_atr=1.6)))
    conn.execute("INSERT INTO trades (id, source, account_id, symbol, direction, volume, open_price, close_price, open_time, "
                 "close_time, pnl) VALUES ('t1', 'mt5', 'acct', 'XAGUSD', 'buy', 0.01, 30, 29.5, ?, ?, -1.2)",
                 ((NOW - timedelta(hours=1)).isoformat(), (NOW - timedelta(minutes=20)).isoformat()))
    conn.commit()
    card = TD.build(conn, NOW)["cards"][0]
    rq = {q["key"]: q for q in card["readiness"]}
    assert list(rq) == ["invalidation", "confirmation", "late", "exposure", "revenge"]
    assert rq["invalidation"]["ok"] and rq["confirmation"]["ok"]
    assert not rq["late"]["ok"] and "1.6 ATR" in rq["late"]["why"]
    assert not rq["exposure"]["ok"]
    assert not rq["revenge"]["ok"] and "XAGUSD" in rq["revenge"]["why"]
    assert card["decision"]["status"] == P.NOT_ELIGIBLE      # the checklist never changes a decision


def test_observation_quality_follows_the_gates_data_checks():
    cand = _cand(P.DATA_UNAVAILABLE, ["DATA_STALE_BARS"])
    obs = CF.parts({"code": "X", "bar_closed": True}, cand, None, None)["parts"][0]
    assert obs["value"] == "bad" and "too old" in obs["text"]
    fb = CF.parts({"code": "X", "bar_closed": True}, _cand(P.WATCH, ["DATA_FALLBACK_FEED"]), None, None)["parts"][0]
    assert fb["value"] == "watch"
    dec = CF.parts({"code": "X"}, cand, None, None)["parts"][-1]
    assert dec["value"] == "Data unavailable"               # the label, not the raw status code


def _client(tmp_path, monkeypatch, settings=None):
    import src.dashboard.app as A
    conn = _db(tmp_path, settings)
    monkeypatch.setattr(A, "_conn", lambda: get_connection(tmp_path / "t.db"))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    return A.app.test_client(), conn


def test_pages_render_and_link_to_the_chart(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch, {"readiness_checklist": True})
    save_analysis(conn, "XAUUSD", "c1", _rep(_cand(P.ELIGIBLE_FOR_REVIEW)))
    html = c.get("/today").get_data(as_text=True)
    assert "Eligible for review" in html and "Before you act" in html and "/charts/mtf?code=XAUUSD" in html
    body = html.split('class="screen today"', 1)[1]
    assert "99887766" not in body                            # the board itself never shows the login
    assert c.get("/api/today").get_json()["counts"]["eligible"] == 1
    m = c.get("/charts/mtf?code=XAUUSD").get_data(as_text=True)
    assert 'data-chart="H4"' in m and 'data-chart="H1"' in m and 'data-chart="M15"' in m and "Eligible for review" in m
    assert c.get("/charts?code=XAUUSD").status_code == 200


def test_position_lines_are_distinct_from_the_plan(tmp_path, monkeypatch):
    import src.dashboard.app as A
    c, conn = _client(tmp_path, monkeypatch)
    kv_set(conn, "positions", [{"id": 1, "code": "XAUUSD", "symbol": "XAUUSD", "direction": "buy", "volume": 0.01,
                                "open_price": 100.0, "stop_loss": 99.0, "take_profit": 102.5, "current_price": 100.5,
                                "profit": 0.5, "swap": 0, "digits": 2, "risk_amount": 1.0, "open_time": NOW.isoformat()}])
    lines = A.position_overlays(conn, "XAUUSD")
    entry, sl, tp = lines
    assert all(x["pos"] and x["kind"] == "position" and not x["dash"] for x in lines)
    assert entry["label"].startswith("Your BUY 0.01") and "+0.50R" in entry["label"] and "+$0.50" in entry["label"]
    assert "-1R" in sl["label"] and "-$" in sl["label"]
    assert "+2.5R" in tp["label"]
    kv_set(conn, "positions", [{"id": 2, "code": "XAUUSD", "symbol": "XAUUSD", "direction": "sell", "volume": 0.01,
                                "open_price": 100.0, "current_price": 100.5, "profit": -0.5, "digits": 2, "open_time": NOW.isoformat()}])
    only = A.position_overlays(conn, "XAUUSD")
    assert len(only) == 1 and "no stop" in only[0]["label"] and "R" not in only[0]["label"].split("$")[-1]
