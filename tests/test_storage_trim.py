"""E1: the analyses log stays small (thinned after 3 days) without losing a scan that a plan or decision points at."""
from datetime import datetime, timedelta, timezone

from src.store import db


def test_old_scans_thin_to_one_an_hour_and_linked_scans_stay(tmp_path):
    conn = db.get_connection(tmp_path / "t.db")
    now = datetime.now(timezone.utc).replace(minute=2, second=0, microsecond=0)
    ids = {}
    for days_ago in (0, 1, 5, 10, 40):
        for k in range(4):                                         # four scans an hour (every 15 minutes)
            t = now - timedelta(days=days_ago) + timedelta(minutes=15 * k)
            cur = conn.execute("INSERT INTO analyses (code, created_at, cycle_id, bias, confidence, opportunity, report_json) "
                               "VALUES ('XAUUSD', ?, 'c', 'Neutral', 50, 0, '{}')", (t.isoformat(),))
            ids[(days_ago, k)] = cur.lastrowid
    conn.commit()
    db.add_decision(conn, "SETUP", "b", "x", code="XAUUSD", analysis_id=ids[(5, 3)])
    db.prune_analyses(conn)
    left = {r[0] for r in conn.execute("SELECT id FROM analyses")}
    assert all(ids[(d, k)] in left for d in (0, 1) for k in range(4))          # recent: every scan
    assert {k for k in range(4) if ids[(10, k)] in left} == {0}               # older: the first of the hour
    assert ids[(5, 0)] in left and ids[(5, 3)] in left and ids[(5, 1)] not in left   # ...plus any a decision points at
    assert not any(ids[(40, k)] in left for k in range(4))                     # past 30 days: gone
    conn.close()
