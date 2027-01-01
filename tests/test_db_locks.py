"""SQLite has one writer at a time. A long job (Kora's lab, research) that leaves a write transaction open blocks every
other writer: on the PC the service's feed write then failed with "database is locked" for the whole lab run, and
the loop skipped alerts, briefs and Telegram (Dec 2026). These tests keep long jobs from holding the write lock."""
import math
import random
import sqlite3
from datetime import datetime, timedelta, timezone

from src.analyst import autopilot as AP
from src.governance import experiments as EX
from src.store.db import get_connection, kv_get, kv_set

META = {"code": "TEST", "digits": 2, "pip": 0.01}


def _walk(n, seed=1, tf_min=60):
    rnd = random.Random(seed)
    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
    p, out = 100.0, []
    for i in range(n):
        o = hi = lo = p
        for _ in range(8):
            p = p * math.exp(rnd.gauss(0, 0.004 / math.sqrt(8)))
            hi, lo = max(hi, p), min(lo, p)
        out.append({"time": (t0 + timedelta(minutes=tf_min * i)).isoformat(), "open": o, "high": hi, "low": lo,
                    "close": p, "volume": 0})
    return out


def _probe(path):
    """Write from a second connection with almost no patience, as the service's feed write would."""
    c = sqlite3.connect(path, timeout=0.2)
    try:
        c.execute("INSERT INTO kv (key, value, updated_at) VALUES ('probe', '1', 'x') "
                  "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
        c.commit()
        return True
    except sqlite3.OperationalError as e:
        return str(e)
    finally:
        c.close()


def _watch_writes(monkeypatch, path, names=("start_run", "record", "holdout_look")):
    """After every experiment-ledger write, check another connection can still write."""
    blocked = []
    for name in names:
        orig = getattr(EX, name)

        def wrapped(*a, _orig=orig, _name=name, **k):
            out = _orig(*a, **k)
            r = _probe(path)
            if r is not True:
                blocked.append((_name, r))
            return out
        monkeypatch.setattr(EX, name, wrapped)
    return blocked


def test_a_lab_search_never_holds_the_write_lock(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    conn = get_connection(path)
    blocked = _watch_writes(monkeypatch, path)
    res = AP.search("TEST", META, "H1", _walk(2500, seed=3), 0.02, 30, seed=5, n_random=12, conn=conn)
    assert res["tried"] > 0
    assert not blocked, blocked[:3]
    assert not conn.in_transaction
    conn.close()


def test_a_whole_lab_run_never_holds_the_write_lock(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    conn = get_connection(path)
    monkeypatch.setattr(AP, "_claude_ideas", lambda c, codes: [])
    blocked = _watch_writes(monkeypatch, path)
    data = {tf: _walk(2500, seed=i, tf_min=m) for i, (tf, m) in enumerate((("M5", 5), ("M15", 15), ("H1", 60), ("H4", 240)))}
    settings = {"watchlist": ["XAUUSD"], "research_universe": [], "autopilot": {"auto_promote": False}}
    res = AP.run(conn, lambda m, tf, n: data[tf][-n:], lambda c: 0.0, settings, budget_minutes=0.3, seed=1)
    assert res["tried"] > 0
    assert not blocked, blocked[:3]
    assert not conn.in_transaction
    assert _probe(path) is True
    conn.close()


def test_experiment_ledger_writes_are_committed_at_once(tmp_path):
    path = tmp_path / "t.db"
    conn = get_connection(path)
    rid = EX.start_run(conn, "lab", "TEST", "H1", seed=1, bars=10)
    assert not conn.in_transaction
    EX.record(conn, rid, family="x", params={"a": 1}, origin="autopilot", stage="discovery", status="rejected")
    assert not conn.in_transaction
    EX.holdout_look(conn, rid, "TEST", "H1", "x", {"a": 1}, "2024-01-01", "2024-02-01")
    assert not conn.in_transaction
    other = get_connection(path)
    assert other.execute("SELECT COUNT(*) FROM exp_candidates").fetchone()[0] == 1   # visible to other readers
    other.close()
    conn.close()


# ------------------------------------------------------------------ the service loop rides out a busy database
def test_the_service_loop_keeps_going_while_another_program_holds_the_write_lock(tmp_path, monkeypatch, capsys):
    """The PC symptom: write_feed hit "database is locked" every tick and the rest of the loop (alerts, briefs) never
    ran, with a full traceback each time. Now: one plain line, and the loop carries on to its other steps."""
    import asyncio

    from src.analyst import service as S
    monkeypatch.setenv("KORA_DATA_SOURCE", "sim")
    monkeypatch.setattr(S, "FEED_SECONDS", 0)
    svc = S.KoraService()
    svc.sync_history = lambda days=0: None

    async def no_cycle(*a, **k):
        return None
    svc.cycle = no_cycle
    svc.refresh_calendar = no_cycle
    svc.maybe_switch_source = no_cycle
    svc.snapshot_trades = no_cycle
    for name in ("news_alerts", "risk_alerts", "line_alerts", "watch_positions", "send_brief_if_due",
                 "evening_report_if_due"):
        setattr(svc, name, lambda: None)
    feeds, controls = [], []

    def busy_feed():
        feeds.append(1)
        if len(feeds) <= 4:
            raise sqlite3.OperationalError("database is locked")
    svc.write_feed = busy_feed
    real_control = svc.control

    def control():
        controls.append(1)
        if len(controls) >= 6:
            raise asyncio.CancelledError    # end the test loop (not an Exception, so the loop doesn't swallow it)
        return real_control()
    svc.control = control
    try:
        asyncio.run(svc.run())
    except asyncio.CancelledError:
        pass
    err = capsys.readouterr().err
    assert len(controls) == 6                      # the loop reached its other steps on every busy tick
    assert err.count("database busy") == 1         # one line, not one traceback per tick
    assert "Traceback" not in err
    assert "database free again" in err
    svc.conn.close()


def test_a_non_lock_database_error_is_still_shown_in_full():
    from src.analyst import service as S
    svc = S.KoraService.__new__(S.KoraService)
    svc._db_busy_since = svc._db_busy_said = None
    assert svc._db_busy(sqlite3.OperationalError("no such table: kv")) is False
    assert svc._db_busy(sqlite3.OperationalError("database is locked")) is True


# ------------------------------------------------------------------ one Kora service per PC
def test_only_one_kora_service_can_run_at_a_time(monkeypatch):
    from src.ops import instance
    monkeypatch.delenv("KORA_ALLOW_SECOND", raising=False)
    port = 47000 + random.randint(0, 900)
    first = instance.claim(port=port)
    assert first is not None
    assert instance.claim(port=port) is None       # a second window is refused
    first.close()                                  # the first one ends (or crashes): the OS frees the flag
    again = instance.claim(port=port)
    assert again is not None
    again.close()
