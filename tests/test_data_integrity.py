"""K03 (records) and K06 (data integrity): finished bars, candle quality, incidents, registries, links, feed labels."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.governance import ledger as GL
from src.governance import policy as P
from src.governance import registry as RG
from src.governance.decision import decide
from src.ingest import quality as Q
from src.store.db import get_connection

NOW = datetime(2026, 12, 16, 15, 7, tzinfo=timezone.utc)


def _bars(n, tf_min=60, end=NOW, px=100.0):
    t0 = end - timedelta(minutes=tf_min * n)
    return [{"time": (t0 + timedelta(minutes=tf_min * k)).isoformat(), "open": px, "high": px + 1, "low": px - 1, "close": px + 0.2}
            for k in range(n)]


# ------------------------------------------------------------------ finished bars (K06-a)
def test_forming_bar_is_split_off():
    c = _bars(10, end=NOW.replace(minute=0) + timedelta(hours=1))      # last bar opened 15:00, closes 16:00 -> forming at 15:07
    fin, fb = Q.closed_bars(c, "H1", NOW)
    assert fb is c[-1] and fin == c[:-1]
    fin2, fb2 = Q.closed_bars(c[:-1], "H1", NOW)                         # last bar 14:00-15:00 has finished
    assert fb2 is None and len(fin2) == 9


def test_engine_never_judges_the_forming_bar():
    from src.analyst.engine import analyse_instrument
    meta = {"code": "XAUUSD", "name": "Gold", "kind": "Metals", "digits": 2}
    c = _bars(300, end=NOW.replace(minute=0) + timedelta(hours=1))
    spike = {**c[-1], "high": 150.0, "close": 149.0}                    # a wild forming bar
    rep_a = analyse_instrument(meta, {"H1": c[:-1] + [spike]}, "H1", {}, {}, now=NOW)
    rep_b = analyse_instrument(meta, {"H1": c[:-1] + [c[-1]]}, "H1", {}, {}, now=NOW)
    assert rep_a["bar_closed"] == c[-2]["time"] and rep_a["forming_excluded"] == ["H1"]
    assert rep_a["candidates"] == rep_b["candidates"]                    # the forming bar changed nothing but the price
    assert rep_a["price"] == 149.0


def test_strategy_watch_evaluates_newest_finished_bar():
    from src.analyst import strategy_watch as SW
    c = _bars(80, end=datetime.now(timezone.utc) - timedelta(hours=3))  # every bar has finished
    out = SW._with_forming(c, "H1")
    assert len(out) == 81 and out[-1].get("placeholder") and out[-2] is c[-1]
    live = _bars(80, end=datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    assert SW._with_forming(live, "H1") is live                          # a real forming bar is left alone


# ------------------------------------------------------------------ candle quality (K06-b)
def test_quality_flags_duplicates_disorder_and_broken_bars():
    c = _bars(120)
    c[50] = {**c[50], "high": c[50]["low"] - 1}                         # impossible
    c.insert(60, dict(c[59]))                                            # duplicate
    c[70], c[71] = c[71], c[70]                                          # out of order
    r = Q.check(c, "H1", "Synthetics", NOW)
    assert r["duplicates"] == 1 and r["out_of_order"] >= 1 and r["bad_bars"] == 1 and r["grade"] == "bad"


def test_weekend_is_expected_for_fx_but_a_gap_for_synthetics():
    fri = datetime(2026, 12, 11, 20, 0, tzinfo=timezone.utc)           # Friday 20:00 UTC
    c = _bars(30, end=fri) + _bars(30, end=fri + timedelta(hours=50 + 30))
    fx = Q.check(c, "H1", "Forex", NOW)
    syn = Q.check(c, "H1", "Synthetics", NOW)
    assert fx["gaps"] == 0 and fx["expected_breaks"] == 1 and fx["grade"] == "good"
    assert syn["gaps"] == 1 and syn["largest_gap_bars"] >= 40 and syn["grade"] == "watch"


def test_coverage_reads_the_store(tmp_path):
    from src.store import candles as CS
    path = tmp_path / "c.db"
    CS.save("deriv", "V75", "H1", _bars(200), path=path)
    rows = Q.coverage({"V75": {"kind": "Synthetics"}}, path=path, max_age_s=0)
    assert rows[0]["code"] == "V75" and rows[0]["bars"] == 200 and rows[0]["grade"] == "good" and rows[0]["days"] > 8


# ------------------------------------------------------------------ incidents (K03-e) and outage reconciliation (K04-b)
def test_incidents_open_resolve_and_are_append_only(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    a = RG.open_incident(conn, "feed_fallback", "mt5", "MT5 down", now=NOW)
    assert RG.open_incident(conn, "feed_fallback", "mt5", "again", now=NOW) == a        # one open incident per key
    assert RG.resolve_incident(conn, "feed_fallback", "mt5", "back", now=NOW + timedelta(minutes=30)) == 1
    inc = RG.incidents(conn)[0]
    assert inc["minutes"] == 30 and inc["resolution"] == "back"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE gov_incidents SET resolved_at = 'x' WHERE incident_id = ?", (a,))   # already resolved
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM gov_incidents")


def test_scan_gap_is_recorded_and_pending_alerts_dropped(tmp_path):
    from src.analyst.service import KoraService
    from src.store.db import kv_set
    conn = get_connection(tmp_path / "t.db")
    kv_set(conn, "last_cycle", {"at": (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()})
    svc = KoraService.__new__(KoraService)
    svc.conn, svc._pending_alerts = conn, [{"stale": True}]
    assert svc.reconcile_gap({"interval_minutes": 15}) is True
    assert svc._pending_alerts == []
    inc = RG.incidents(conn)[0]
    assert inc["kind"] == "scan_gap" and inc["resolved_at"] and inc["minutes"] >= 280
    kv_set(conn, "last_cycle", {"at": datetime.now(timezone.utc).isoformat()})
    assert svc.reconcile_gap({"interval_minutes": 15}) is False


# ------------------------------------------------------------------ registries (K03-b/c) and spreads (K06-e)
def test_version_registry_keeps_rules_immutable(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    RG.see_version(conn, "my:x@abc", "my:x", {"params": {"a": 1}}, NOW)
    RG.see_version(conn, "my:x@abc", "my:x", {"params": {"a": 1}}, NOW + timedelta(days=2))
    v = RG.versions(conn)
    assert len(v) == 1 and v[0]["first_seen_at"] < v[0]["last_seen_at"] and json.loads(v[0]["rules_json"]) == {"params": {"a": 1}}
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE gov_strategy_versions SET rules_json = '{}'")


def test_instrument_registry_from_config(tmp_path):
    from src.analyst.config import instruments
    conn = get_connection(tmp_path / "t.db")
    n = RG.sync_instruments(conn, instruments())
    rows = {r["code"]: r for r in RG.instruments(conn)}
    assert n == len(instruments()) and rows["V75"]["session_tz"] == "UTC" and rows["XAUUSD"]["session_tz"] == "America/New_York"


def test_spread_observations_throttled_and_summarised(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    RG._last_spread.clear()
    q = {"XAUUSD": {"bid": 2650.0, "ask": 2650.3}, "BAD": {"bid": 1.0, "ask": 0.9}}
    assert RG.record_spreads(conn, q, "mt5", NOW) == 1
    assert RG.record_spreads(conn, q, "mt5", NOW + timedelta(minutes=5)) == 0          # throttled
    assert RG.record_spreads(conn, q, "mt5", NOW + timedelta(minutes=16)) == 1
    s = RG.spread_summary(conn, "XAUUSD", days=36500)
    assert s["n"] == 2 and abs(s["median"] - 0.3) < 1e-9


# ------------------------------------------------------------------ trade <-> signal links (K03-d)
def test_trades_link_to_the_signal_they_followed(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    GL.ensure(conn)
    sig = GL.upsert_signal(conn, "k1", {"scope": "trend_pullback|XAUUSD", "code": "XAUUSD", "timeframe": "H1", "direction": "long",
                                        "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0}, 3600, NOW)
    GL.record_decision(conn, {"signal_id": sig["signal_id"], "code": "XAUUSD", "scope": "trend_pullback|XAUUSD",
                              "status": P.WATCH, "reasons": [], "evaluated_at": NOW.isoformat(), **P.versions()})
    trades = [{"id": "t1", "symbol": "XAUUSD", "direction": "buy", "open_time": (NOW + timedelta(minutes=40)).isoformat(),
               "open_price": 2652.0, "account_id": "a"},
              {"id": "t2", "symbol": "XAUUSD", "direction": "sell", "open_time": (NOW + timedelta(minutes=40)).isoformat(),
               "open_price": 2652.0, "account_id": "a"},                                # wrong side
              {"id": "t3", "symbol": "XAUUSD", "direction": "buy", "open_time": (NOW + timedelta(hours=20)).isoformat(),
               "open_price": 2650.0, "account_id": "a"}]                                # too late
    assert RG.link_trades(conn, trades, {"XAUUSD": "XAUUSD"}, lambda a: "live", NOW) == 1
    assert RG.link_trades(conn, trades, {"XAUUSD": "XAUUSD"}, lambda a: "live", NOW) == 0        # written once
    row = conn.execute("SELECT * FROM gov_trade_links").fetchone()
    assert row["trade_id"] == "t1" and abs(row["entry_diff_r"] - 0.2) < 1e-9 and row["account_kind"] == "live"


# ------------------------------------------------------------------ feed label (K06-d) and context snapshot (K03-a)
def _inp(**kw):
    base = {"now": NOW, "code": "XAUUSD", "kind": "Metals", "gov": {}, "source": "deriv", "interval_s": 900,
            "quote": {"updated_at": NOW.isoformat(), "price": 1}, "candidate": None}
    return {**base, **kw}


def test_fallback_feed_is_never_more_than_watch():
    d = decide(_inp(feed_fallback=True))
    assert any(r["code"] == "DATA_FALLBACK_FEED" for r in d["reasons"])
    assert P.R["DATA_FALLBACK_FEED"][0] == P.WATCH and d["status"] != P.ELIGIBLE_FOR_REVIEW


def test_context_snapshot_names_features_and_missing():
    from src.analyst import context_model as CM
    from src.governance.gate import _context
    x = [0.5] * len(CM.FEATURES)
    ctx = _context({"bias": "Bullish", "regime": {"primary": "trend"}, "reads": {"H1": {"adx": 30}}, "exec_tf": "H1",
                    "price": 2650.0, "bar_closed": "t"}, {"ctx_x": x, "score": 70})
    assert ctx["feature_schema_version"] == P.FEATURE_SCHEMA_VERSION and set(ctx["features"]) == set(CM.FEATURES)
    assert "volatility" in ctx["missing"] and "adx" not in ctx["missing"] and ctx["bar_closed"] == "t"
    empty = _context({}, {})
    assert set(CM.FEATURES) <= set(empty["missing"])


def test_data_page_renders(tmp_path, monkeypatch):
    import src.dashboard.app as A
    from src.store import candles as CS
    db, cdb = tmp_path / "t.db", tmp_path / "c.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    _s, _l = CS.stats, CS.load
    monkeypatch.setattr(CS, "stats", lambda path=None: _s(cdb))
    monkeypatch.setattr(CS, "load", lambda src, code, tf, bars=None, path=None: _l(src, code, tf, bars, cdb))
    Q._COVERAGE_CACHE.clear()
    c = A.app.test_client()
    assert "No candles stored yet" in c.get("/data").get_data(as_text=True)
    CS.save("deriv", "V75", "H1", _bars(200), path=cdb)
    conn = get_connection(db)
    RG.open_incident(conn, "feed_fallback", "mt5", "MT5 stopped answering", now=NOW)
    Q._COVERAGE_CACHE.clear()
    body = c.get("/data").get_data(as_text=True)
    assert "V75" in body and "MT5 down, Deriv fallback" in body and "Clean" in body
    assert 'href="/governance"' in c.get("/playbook").get_data(as_text=True)          # Approvals is in the tab strip


def test_uptime_baseline_from_incidents(tmp_path):
    from datetime import datetime, timedelta, timezone
    from src.governance import ledger as L
    from src.governance import registry as RG
    from src.ops import uptime as UP
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "u.db")
    L.ensure(conn)
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    assert UP.baseline(conn, now)["days"] == 0
    conn.execute("INSERT INTO gov_decisions (decision_id, code, status, evaluated_at, reasons_json, policy_version, engine_version) "
                 "VALUES ('d0', 'XAUUSD', 'WATCH', ?, '[]', 'P', 'E')", ((now - timedelta(days=20)).isoformat(),))
    conn.commit()
    # 10 hours asleep over two days, and 5 hours on the fallback feed
    RG.record_gap(conn, "scan_gap", "service", (now - timedelta(days=3, hours=16)).isoformat(),      # 20:00 -> 06:00
                  (now - timedelta(days=3, hours=6)).isoformat(), "asleep", now=now)
    oid = RG.open_incident(conn, "feed_fallback", "mt5", "MT5 down", started_at=(now - timedelta(hours=5)).isoformat(), now=now)
    b = UP.baseline(conn, now)
    assert b["enough"] and b["days"] == 20.0
    assert b["scan_gap_hours"] == 10.0 and b["fallback_hours"] == 5.0
    assert b["scan_uptime"] == round(1 - 10 / (20 * 24), 4)
    assert [d["minutes"] for d in b["by_day"]] == [240, 360]          # split at midnight UTC
    assert "PC is doing the job" in b["verdict"]
    short = UP.baseline(conn, now, window_days=5)
    assert short["days"] == 5.0 and not short["enough"] and "needs 14" in short["verdict"]


def test_every_table_is_in_the_data_dictionary(tmp_path):
    """K00: a new table must be documented in docs/governance/data_dictionary.md."""
    from pathlib import Path as _P
    import src.governance.ledger as L, src.governance.experiments as E, src.feedback.store as F, src.analyst.paper as P
    c = get_connection(tmp_path / "t.db")
    import src.agents.ledger as AG
    import src.governance.authorship as AU
    import src.governance.pause as PZ
    import src.governance.execution as EXE
    import src.governance.protect as PRT
    import src.agents.evaluation as EVA
    import src.ingest.releases as REL
    for m in (L, E, F, AG, AU, PZ, EXE, PRT, EVA, REL):
        m.ensure(c)
    P._schema(c)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")} - {"sqlite_sequence"}
    names |= {"candles", "candle_revisions"}
    doc = (_P(__file__).parent.parent / "docs/governance/data_dictionary.md").read_text()
    assert not [n for n in sorted(names) if f"`{n}`" not in doc]
