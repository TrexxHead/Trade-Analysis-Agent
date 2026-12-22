"""X1: actual US release figures from BLS - polled only after a scheduled release, first-seen time kept."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.ingest import releases as RL
from src.store.db import get_connection

REL = datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc)     # CPI day: reports November
CAL = [{"title": "CPI m/m", "currency": "USD", "time": REL.isoformat(), "impact": "High", "forecast": "0.3%", "previous": "0.2%"},
       {"title": "Non-Farm Employment Change", "currency": "USD", "time": (REL - timedelta(days=5)).isoformat(), "impact": "High"},
       {"title": "CPI m/m", "currency": "EUR", "time": REL.isoformat(), "impact": "High"}]


def _resp(nov=True):
    """Shaped like a BLS v1/v2 timeseries response (values made up for the test)."""
    cpi = [{"year": "2026", "period": "M10", "value": "320.0"}, {"year": "2026", "period": "M09", "value": "319.0"}]
    nfp = [{"year": "2026", "period": "M10", "value": "160000"}, {"year": "2026", "period": "M09", "value": "159800"}]
    if nov:
        cpi.insert(0, {"year": "2026", "period": "M11", "value": "321.3"})
        nfp.insert(0, {"year": "2026", "period": "M11", "value": "160150"})
    return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [
        {"seriesID": "CUSR0000SA0", "data": cpi}, {"seriesID": "CES0000000001", "data": nfp},
        {"seriesID": "LNS14000000", "data": [{"year": "2026", "period": "M11", "value": "4.2"}]},
        {"seriesID": "CUSR0000SA0L1E", "data": [{"year": "2026", "period": "M13", "value": "1"}]}]}}


class Http:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, body):
        self.calls.append((url, body))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_parse_derives_the_calendar_figures():
    rows = {r["series_id"]: r for r in RL.parse(_resp())}
    assert rows["CUSR0000SA0"]["period"] == "2026-11" and rows["CUSR0000SA0"]["figure"] == 0.4      # 321.3 / 320 - 1
    assert rows["CES0000000001"]["figure"] == 150 and rows["CES0000000001"]["unit"] == "K"
    assert rows["LNS14000000"]["figure"] == 4.2
    assert "CUSR0000SA0L1E" not in rows                                  # annual average (M13) ignored
    with pytest.raises(RuntimeError):
        RL.parse({"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold reached"]})


def test_polls_only_after_a_release_and_keeps_the_first_seen_time(tmp_path):
    conn = get_connection(tmp_path / "t.db")
    http = Http([_resp(nov=False), _resp(nov=True)])
    assert RL.poll(conn, CAL, REL - timedelta(minutes=5), http=http)["polled"] is False        # not released yet
    assert RL.poll(conn, CAL, REL + timedelta(hours=4), http=http)["polled"] is False         # window over
    r1 = RL.poll(conn, CAL, REL + timedelta(seconds=30), http=http)                         # BLS still shows October
    assert r1["polled"] and len(http.calls) == 1 and len(http.calls[0][1]["seriesid"]) == len(RL.SERIES)
    assert RL.actual_for(conn, CAL[0]) is None                                              # a leftover month never counts
    assert RL.poll(conn, CAL, REL + timedelta(seconds=60), http=http)["why"].startswith("polled under")
    RL.poll(conn, CAL, REL + timedelta(minutes=3), http=http)
    a = RL.actual_for(conn, CAL[0])
    assert a["text"] == "0.4%" and a["period"] == "2026-11" and a["lag_s"] == 180 and a["source"] == "BLS v1"
    assert RL.poll(conn, CAL, REL + timedelta(minutes=6), http=http)["why"].startswith("already have")
    assert RL.actual_for(conn, CAL[2]) is None                                              # EUR CPI isn't BLS
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE release_actuals SET value = 1")


def test_daily_cap_and_stop_on_the_bls_limit(tmp_path, monkeypatch):
    conn = get_connection(tmp_path / "t.db")
    http = Http([RuntimeError("the daily threshold for total number of requests has been reached")])
    assert "error" in RL.poll(conn, CAL, REL + timedelta(minutes=1), http=http)
    assert RL.poll(conn, CAL, REL + timedelta(minutes=10), http=http)["why"].startswith("stopped for today")
    monkeypatch.setattr(RL, "MAX_DAILY", 1)
    conn2 = get_connection(tmp_path / "u.db")
    RL.poll(conn2, CAL, REL + timedelta(minutes=1), http=Http([_resp(nov=False)]))
    assert "daily cap" in RL.poll(conn2, CAL, REL + timedelta(minutes=10), http=Http([]))["why"]
    monkeypatch.setenv("BLS_API_KEY", "dummy-key")
    h = Http([_resp()])
    RL.poll(get_connection(tmp_path / "v.db"), CAL, REL + timedelta(minutes=1), http=h)
    assert h.calls[0][0] == RL.V2 and h.calls[0][1]["registrationkey"] == "dummy-key"


def test_calendar_page_shows_the_actual(tmp_path, monkeypatch):
    import src.dashboard.app as A
    from src.store.db import kv_set
    conn = get_connection(tmp_path / "t.db")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    ev = {**CAL[0], "time": (now - timedelta(minutes=30)).isoformat()}
    kv_set(conn, "calendar", [ev])
    RL.record(conn, [{"series_id": "CUSR0000SA0", "period": RL.expected_period(ev), "value": 321.3, "figure": 0.4, "unit": "%"}],
              "BLS v1", {}, now=now - timedelta(minutes=28))
    monkeypatch.setattr(A, "_conn", lambda: get_connection(tmp_path / "t.db"))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    html = A.app.test_client().get("/calendar").get_data(as_text=True)
    assert "Actual <b" in html and "0.4%" in html
