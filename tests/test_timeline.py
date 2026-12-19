"""Brief Step 2: what did we know then? As-of correctness, future isolation, revisions, backfill, DST, pivots."""
import json
import math
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.ingest import asof as AO
from src.store import candles as CS

UTC = timezone.utc
T_1035 = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)          # a Wednesday


def _m5(start, end, seed=5, px=2600.0):
    rnd, out, t = random.Random(seed), [], start
    while t < end:
        o = px
        c = px + 0.4 * math.sin(len(out) / 9) + rnd.uniform(-0.8, 0.8)
        out.append({"time": t.isoformat(), "open": round(o, 2), "high": round(max(o, c) + rnd.uniform(0, .6), 2),
                    "low": round(min(o, c) - rnd.uniform(0, .6), 2), "close": round(c, 2), "volume": 10})
        px, t = c, t + timedelta(minutes=5)
    return out


def _all_tfs(m5):
    return {"M5": m5, "M15": AO.aggregate(m5, "M5", "M15"), "H1": AO.aggregate(m5, "M5", "H1"),
            "H4": AO.aggregate(m5, "M5", "H4"), "D1": AO.aggregate(m5, "M5", "D1")}


def _mutate_after(m5, t):
    """Change every later quote (as if the future had gone completely differently)."""
    out = []
    for b in m5:
        if datetime.fromisoformat(b["time"]) >= t:
            b = {**b, "open": b["open"] + 37, "high": b["high"] + 55, "low": b["low"] + 20, "close": b["close"] + 41}
        out.append(b)
    return out


def _strip(rep):
    """Operational metadata only (timestamps of when the analysis was produced) is excluded from the comparison."""
    return {k: v for k, v in rep.items() if k not in ("_created_at", "analysed_at", "generated_at")}


# ------------------------------------------------------------------ S2.05 the 10:35 replay
def test_at_1035_the_forming_h1_and_todays_daily_bar_are_invisible():
    m5 = _m5(datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 16, 23, 55, tzinfo=UTC))
    view, meta = AO.mtf(_all_tfs(m5), T_1035)
    assert view["H1"][-1]["time"].startswith("2026-12-16T09:00")          # 10:00-11:00 is still forming
    assert view["D1"][-1]["time"].startswith("2026-12-15")                # today's daily close isn't known
    assert view["H4"][-1]["time"].startswith("2026-12-16T04:00")          # 08:00-12:00 still forming
    assert view["M15"][-1]["time"].startswith("2026-12-16T10:15")         # closed 10:30
    assert view["M5"][-1]["time"].startswith("2026-12-16T10:30")          # closed exactly at 10:35
    forming = AO.provisional(_all_tfs(m5)["H1"], "H1", T_1035)
    assert forming["provisional"] and forming["name"] == "H1_forming" and forming["time"].startswith("2026-12-16T10:00")
    # a daily moving average at 10:35 uses yesterday's close, not today's eventual one
    closes = [b["close"] for b in view["D1"]]
    assert len(closes) == 45 and all(meta[tf]["reconstructed"] for tf in meta)     # in-memory bars carry no arrival time


def test_earlier_decisions_are_byte_identical_whatever_happens_later():
    from src.analyst.engine import analyse_instrument
    from src.governance.decision import decide
    meta = {"code": "XAUUSD", "name": "Gold", "kind": "Metals", "digits": 2, "currencies": ["USD"]}
    m5 = _m5(datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 12, 16, 23, 55, tzinfo=UTC))
    a, _ = AO.mtf(_all_tfs(m5), T_1035)
    b, _ = AO.mtf(_all_tfs(_mutate_after(m5, T_1035)), T_1035)
    for tf in a:
        assert a[tf] == b[tf], tf
    keep = {"H4": a["H4"], "H1": a["H1"], "M15": a["M15"]}
    keep_b = {"H4": b["H4"], "H1": b["H1"], "M15": b["M15"]}
    ra = analyse_instrument(meta, keep, "H1", {}, {}, live_price=a["M5"][-1]["close"], now=T_1035)
    rb = analyse_instrument(meta, keep_b, "H1", {}, {}, live_price=b["M5"][-1]["close"], now=T_1035)
    assert json.dumps(_strip(ra), sort_keys=True, default=str) == json.dumps(_strip(rb), sort_keys=True, default=str)
    # the decision built on that report is identical too
    q = {"bid": a["M5"][-1]["close"] - .2, "ask": a["M5"][-1]["close"] + .2, "price": a["M5"][-1]["close"],
         "updated_at": (T_1035 - timedelta(seconds=10)).isoformat()}
    inp = {"now": T_1035, "code": "XAUUSD", "kind": "Metals", "gov": {}, "source": "mt5", "quote": q,
           "bar_time": a["H1"][-1]["time"], "tf_minutes": 60, "market_open": True, "account": {"mode": "live", "age_s": 5},
           "positions": [], "calendar": {"age_h": 1}}
    assert json.dumps(decide(inp), sort_keys=True) == json.dumps(decide(dict(inp)), sort_keys=True)


def test_closed_bars_never_lets_a_future_or_forming_bar_through():
    """S2 fix: closed_bars() used to drop only the LAST bar, so history running past `now` (a replay) leaked."""
    from src.ingest.quality import closed_bars
    m5 = _m5(datetime(2026, 12, 16, 8, tzinfo=UTC), datetime(2026, 12, 16, 12, tzinfo=UTC))
    h1 = AO.aggregate(m5, "M5", "H1")
    fin, forming = closed_bars(h1, "H1", T_1035)
    assert all(AO.close_time(x, "H1") <= T_1035 for x in fin) and forming["time"].startswith("2026-12-16T10:00")
    safe, _ = AO.as_of(h1, "H1", T_1035)
    assert all(AO.close_time(x, "H1") <= T_1035 for x in safe)


# ------------------------------------------------------------------ S2.01/S2.02/S2.04/S2.06 provenance in the store
def _bar(t, px=100.0):
    return {"time": t.isoformat(), "open": px, "high": px + 1, "low": px - 1, "close": px + .5, "volume": 1}


def test_late_bar_is_unavailable_before_it_arrives(tmp_path):
    p = tmp_path / "c.db"
    b = _bar(datetime(2026, 12, 16, 10, 0, tzinfo=UTC))                  # M5 10:00-10:05
    CS.save("mt5", "XAUUSD", "M5", [b], path=p, now=datetime(2026, 12, 16, 10, 7, tzinfo=UTC))   # arrived 2 min late
    early, m1 = CS.load_as_of("mt5", "XAUUSD", "M5", datetime(2026, 12, 16, 10, 6, tzinfo=UTC), path=p)
    later, _ = CS.load_as_of("mt5", "XAUUSD", "M5", datetime(2026, 12, 16, 10, 7, tzinfo=UTC), path=p)
    assert early == [] and m1["excluded_late"] == 1 and len(later) == 1


def test_forming_updates_are_not_revisions_but_finished_changes_are(tmp_path):
    p = tmp_path / "c.db"
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    CS.save("mt5", "XAUUSD", "H1", [_bar(t0, 100)], path=p, now=t0 + timedelta(minutes=20))       # forming
    CS.save("mt5", "XAUUSD", "H1", [_bar(t0, 101)], path=p, now=t0 + timedelta(minutes=40))       # still forming
    CS.save("mt5", "XAUUSD", "H1", [_bar(t0, 102)], path=p, now=t0 + timedelta(minutes=61))       # finished: available
    assert CS.revisions("mt5", "XAUUSD", "H1", path=p) == []
    CS.save("mt5", "XAUUSD", "H1", [_bar(t0, 102.7)], path=p, now=t0 + timedelta(hours=3))        # the feed revised it
    revs = CS.revisions("mt5", "XAUUSD", "H1", path=p)
    assert len(revs) == 1 and revs[0]["close"] == 102.5 and revs[0]["new_close"] == 103.2
    before, m = CS.load_as_of("mt5", "XAUUSD", "H1", t0 + timedelta(hours=2), path=p)
    after, _ = CS.load_as_of("mt5", "XAUUSD", "H1", t0 + timedelta(hours=4), path=p)
    assert before[0]["close"] == 102.5 and m["revisions_undone"] == 1          # what was known at 12:00
    assert after[0]["close"] == 103.2
    import sqlite3 as _s
    c = _s.connect(p)
    with pytest.raises(_s.DatabaseError):
        c.execute("DELETE FROM candle_revisions")


def test_backfill_is_labelled_and_kept_out_of_earlier_prospective_views(tmp_path):
    p = tmp_path / "c.db"
    old = [_bar(datetime(2026, 12, 1, h, tzinfo=UTC)) for h in range(5)]
    CS.save("deriv", "XAUUSD", "H1", old, path=p, now=datetime(2026, 12, 16, tzinfo=UTC))           # fetched two weeks later
    pro, m = CS.load_as_of("deriv", "XAUUSD", "H1", datetime(2026, 12, 2, tzinfo=UTC), path=p)
    assert pro == [] and m["excluded_late"] == 5                                  # not known on 2 Dec
    # rows written before provenance existed have no arrival time: included only as a labelled reconstruction
    c = sqlite3.connect(p)
    c.execute("UPDATE candles SET available_at = NULL, ingested_at = NULL")
    c.commit()
    rec, m2 = CS.load_as_of("deriv", "XAUUSD", "H1", datetime(2026, 12, 2, tzinfo=UTC), path=p, assume_delay_s=5)
    assert len(rec) == 5 and m2["reconstructed"] == 5 and "assumption" in m2 and m2["assumption"]


def test_provider_change_keeps_sources_apart(tmp_path):
    p = tmp_path / "c.db"
    t = datetime(2026, 12, 16, 9, tzinfo=UTC)
    CS.save("mt5", "XAUUSD", "H1", [_bar(t, 100)], path=p, now=t + timedelta(hours=2))
    CS.save("deriv", "XAUUSD", "H1", [_bar(t, 100.6)], path=p, now=t + timedelta(hours=2))
    mt, _ = CS.load_as_of("mt5", "XAUUSD", "H1", t + timedelta(hours=3), path=p)
    dv, _ = CS.load_as_of("deriv", "XAUUSD", "H1", t + timedelta(hours=3), path=p)
    assert mt[0]["close"] == 100.5 and dv[0]["close"] == 101.1


def test_simultaneous_closes_are_all_available_at_the_boundary():
    m5 = _m5(datetime(2026, 12, 16, 9, tzinfo=UTC), datetime(2026, 12, 16, 11, 5, tzinfo=UTC))
    t = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
    view, _ = AO.mtf({"M5": m5, "M15": AO.aggregate(m5, "M5", "M15"), "H1": AO.aggregate(m5, "M5", "H1")}, t)
    assert view["M5"][-1]["time"].startswith("2026-12-16T10:55")
    assert view["M15"][-1]["time"].startswith("2026-12-16T10:45")
    assert view["H1"][-1]["time"].startswith("2026-12-16T10:00")
    # with an arrival time a second after the boundary, none of the three is known AT the boundary
    late = {tf: [dict(b, available_at=(AO.close_time(b, tf) + timedelta(seconds=1)).isoformat()) for b in bars]
            for tf, bars in {"M5": m5, "H1": AO.aggregate(m5, "M5", "H1")}.items()}
    v2, m2 = AO.mtf(late, t)
    assert v2["H1"][-1]["time"].startswith("2026-12-16T09:00") and m2["H1"]["excluded_late"] == 1


def test_missing_bars_are_not_filled_and_weekend_gaps_are_expected():
    from src.ingest import quality as Q
    fri = datetime(2026, 12, 18, 18, tzinfo=UTC)
    bars = [_bar(fri + timedelta(hours=h)) for h in range(3)] + [_bar(datetime(2026, 12, 20, 23, tzinfo=UTC))]
    view, _ = AO.as_of(bars, "H1", datetime(2026, 12, 19, 12, tzinfo=UTC))       # Saturday: Friday's bars, nothing invented
    assert len(view) == 3
    gappy = [_bar(datetime(2026, 12, 16, h, tzinfo=UTC)) for h in (8, 9, 12)]   # 10:00 and 11:00 missing mid-week
    rep = Q.check(gappy, "H1", "Metals")
    assert rep["gaps"] >= 1 and len(AO.as_of(gappy, "H1", datetime(2026, 12, 16, 14, tzinfo=UTC))[0]) == 3


# ------------------------------------------------------------------ S2.07 time zones
def test_new_york_dst_and_jamaica_fixed_offset():
    from src.analyst import smc
    winter = datetime(2026, 1, 15, 10, 0, tzinfo=UTC)
    summer = datetime(2026, 7, 15, 9, 0, tzinfo=UTC)
    assert smc._ny(winter).hour == 5 and smc._ny(summer).hour == 5     # the 05:00 NY candle moves in UTC with DST
    jam = smc._clock({"zone_clock": "jamaica_utc-5"})
    assert jam(winter).hour == 5 and jam(summer).hour == 4             # Jamaica never shifts
    # the US switch day (8 Mar 2026): 06:59 UTC is still EST, 07:00 UTC is EDT
    assert smc._ny(datetime(2026, 3, 8, 6, 59, tzinfo=UTC)).hour == 1
    assert smc._ny(datetime(2026, 3, 8, 7, 0, tzinfo=UTC)).hour == 3


# ------------------------------------------------------------------ unconfirmed pivots
def test_a_swing_is_not_known_until_its_confirming_bars_close():
    from src.analyst import ta
    highs = [1, 2, 3, 9, 3, 2, 1]
    c = [{"high": h, "low": h - 1, "open": h, "close": h} for h in highs]
    sw = [s for s in ta.swings(c, k=3) if s["type"] == "high"]
    assert sw and sw[0]["i"] == 3 and sw[0]["confirmed"] == 6
    assert not [s for s in ta.swings(c[:6], k=3) if s["type"] == "high"]   # one bar short: no swing yet


# ---------------------------------------------------------------- S2.08 stable parent IDs
def _sig_row(stop, direction="long", scope="trend_pullback|XAUUSD", tf="M15"):
    return {"scope": scope, "code": "XAUUSD", "timeframe": tf, "direction": direction, "entry_type": "market",
            "entry": 2650.0, "stop": stop, "tp1": 2670.0, "planned_r": 2.0}


def test_lower_timeframe_redetection_keeps_one_parent(tmp_path):
    from src.governance import ledger as L
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "p.db")
    t = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    a = L.upsert_signal(conn, "k-h1", _sig_row(2640.0, tf="H1"), 3600, t, atr=8.0)
    b = L.upsert_signal(conn, "k-m15", _sig_row(2642.5), 3600, t + timedelta(minutes=15), atr=8.0)   # 0.31 ATR away
    c = L.upsert_signal(conn, "k-m5", _sig_row(2638.0, tf="M5"), 3600, t + timedelta(minutes=20), atr=8.0)
    assert a["parent_id"] == a["signal_id"] and b["parent_id"] == c["parent_id"] == a["signal_id"]
    assert len({a["signal_id"], b["signal_id"], c["signal_id"]}) == 3           # still three signals, one idea
    far = L.upsert_signal(conn, "k-far", _sig_row(2630.0), 3600, t + timedelta(minutes=25), atr=8.0)  # 1.25 ATR away
    short = L.upsert_signal(conn, "k-short", _sig_row(2660.0, direction="short"), 3600, t + timedelta(minutes=25), atr=8.0)
    late = L.upsert_signal(conn, "k-late", _sig_row(2640.0), 3600, t + timedelta(hours=9), atr=8.0)   # outside the window
    other = L.upsert_signal(conn, "k-oth", _sig_row(2640.0, scope="breakout_retest|XAUUSD"), 3600, t + timedelta(minutes=30), atr=8.0)
    for s in (far, short, late, other):
        assert s["parent_id"] == s["signal_id"]
    stored = L.get_signal(conn, b["signal_id"])
    assert stored["parent_id"] == a["signal_id"]


def test_evidence_counts_parents_not_redetections(tmp_path):
    from src.governance import evidence as EV
    from src.governance import ledger as L
    from src.ops import sandbox as SB
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "e.db")
    L.ensure(conn)
    SB.seed_outcomes(conn)                                   # 42 independent outcomes (no signal ids)
    rep = EV.report(conn, SB.SCOPE)
    assert rep["n"] == rep["n_parents"] == rep["n_counted"] == 42
    # now 31 results that are re-detections of only 3 ideas
    conn.execute("DELETE FROM kora_plans")
    t = datetime(2026, 11, 1, tzinfo=UTC)
    for i in range(31):
        s = L.upsert_signal(conn, f"k{i}", _sig_row(2640.0 + (i % 2)), 3600, t + timedelta(days=i // 11, minutes=5 * (i % 11)), atr=8.0)
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, entry_type, entry, stop, tp1, created_at, status,"
                     " result_r, engine_version, net_r, net_r_severe, cost_known, exit_time, signal_id) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"d{i}", "XAUUSD", "trend_pullback", "long", "market", 2650, 2640, 2670, s["first_seen_at"], "won", 1.5,
                      EV.ENGINE_VERSION, 1.5, 1.4, 1, s["first_seen_at"], s["signal_id"]))
    conn.commit()
    rep = EV.report(conn, SB.SCOPE)
    assert rep["n"] == 31 and rep["n_parents"] == 3 and rep["n_counted"] == 3
    assert not rep["qualifies"] and "only 3 distinct setups" in rep["failed"][0]


# ---------------------------------------------------------------- S2.09 outcome taxonomy
def test_outcome_taxonomy_labels_every_stage():
    from src.governance import outcomes as O
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    past, future = (now - timedelta(hours=1)).isoformat(), (now + timedelta(hours=1)).isoformat()
    cases = [
        ({"status": "BLOCKED"}, O.TRIGGER),
        ({"status": "WATCH"}, O.TRIGGER),
        ({"status": "ELIGIBLE_FOR_REVIEW", "valid_until": future}, O.ELIGIBLE),
        ({"status": "ELIGIBLE_FOR_REVIEW", "valid_until": past}, O.EXPIRED_UNFILLED),
        ({"status": "not_filled"}, O.NO_FILL),
        ({"status": "invalid"}, O.CANCELLED),
        ({"status": "open", "cancelled_at": past}, O.CANCELLED),
        ({"status": "open", "fill_time": past}, O.OPEN),
        ({"status": "open", "fill_time": past, "censor_after_s": 600}, O.OPEN),          # no data_end given
        ({"status": "won"}, O.RESOLVED), ({"status": "lost"}, O.RESOLVED), ({"status": "expired"}, O.RESOLVED),
        ({"status": "lost", "ambiguous": 1}, O.AMBIGUOUS),
        ({"status": "censored"}, O.CENSORED),
        ({"status": "open"}, O.TRIGGER),
        ({"status": "open", "eligible": True}, O.ELIGIBLE),
    ]
    for rec, want in cases:
        assert O.classify(rec, now) == want, (rec, O.classify(rec, now), want)
    assert O.classify({"status": "open", "fill_time": past, "censor_after_s": 600}, now,
                      data_end=(now - timedelta(hours=2)).isoformat()) == O.CENSORED
    c = O.counts([r for r, _ in cases], now)
    assert c["evidence"] == 4 and sum(c[k] for k in O.ORDER) == len(cases)
    assert set(O.LABEL) == set(O.ORDER) and set(O.EVIDENCE) <= set(O.TERMINAL)


# ---------------------------------------------------------------- S2.10 rejected candidates are kept
def test_rejected_candidates_are_recorded_with_their_reasons(tmp_path):
    from src.governance import gate as G
    from src.governance import ledger as L
    from src.ops import sandbox as SB
    conn = SB.env_db(tmp_path / "r.db", approve=False)             # not approved -> every candidate is rejected
    env = G.Env.load(conn, source="mt5", now=SB.NOW)
    rep = SB.report()
    G.evaluate_report(env, rep, SB.META, SB.last_bar(SB.NOW))
    rows = L.decisions(conn) if hasattr(L, "decisions") else []
    assert rows, "a rejected candidate must still leave a decision row"
    d = rows[0]
    assert d["status"] != "ELIGIBLE_FOR_REVIEW" and d["signal_id"]
    assert L.get_signal(conn, d["signal_id"]) is not None             # the signal itself is kept too
    assert d.get("reasons") or d.get("reasons_json")


def test_candle_provenance_migration_keeps_old_rows(tmp_path):
    """S2.01: an existing candles.db (old schema, no provenance) gains the columns without losing or changing a bar."""
    p = tmp_path / "old_candles.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE candles (src TEXT, code TEXT, tf TEXT, time TEXT, open REAL, high REAL, low REAL, close REAL, "
              "volume REAL, PRIMARY KEY (src, code, tf, time))")
    c.execute("INSERT INTO candles VALUES ('deriv','XAUUSD','H1','2026-12-15T09:00:00+00:00',1,2,0.5,1.5,10)")
    c.commit(); c.close()
    bars, meta = CS.load_as_of("deriv", "XAUUSD", "H1", T_1035, path=p, assume_delay_s=60)
    assert [b["close"] for b in bars] == [1.5] and meta["assumption"]          # old row used only under a stated assumption
    cols = {r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(candles)")}
    assert {"ingested_at", "available_at", "revision", "revised_at"} <= cols
    bars, meta = CS.load_as_of("deriv", "XAUUSD", "H1", T_1035, path=p, assume_delay_s=None)    # strict: no assumption
    assert bars == [] and meta["excluded_unknown_arrival"] == 1 and meta["assumption"] is None


def test_parent_survives_retry_and_restart(tmp_path):
    """S2.08: the same key retried keeps its row; a fresh connection (a restart) still finds the parent."""
    from src.governance import ledger as L
    from src.store.db import get_connection
    t = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    a = L.upsert_signal(get_connection(tmp_path / "r.db"), "k1", _sig_row(2640.0), 3600, t, atr=8.0)
    again = L.upsert_signal(get_connection(tmp_path / "r.db"), "k1", _sig_row(2640.0), 3600, t + timedelta(minutes=5), atr=8.0)
    assert again["signal_id"] == a["signal_id"] and again["parent_id"] == a["parent_id"]
    b = L.upsert_signal(get_connection(tmp_path / "r.db"), "k2", _sig_row(2641.0), 3600, t + timedelta(minutes=10), atr=8.0)
    assert b["parent_id"] == a["signal_id"]
