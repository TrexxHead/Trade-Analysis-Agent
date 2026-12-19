"""S8.02 / S8.05: the final boundary checks on the finished revision.

- A database written by the code as it was before this brief (revision 3ecc609, fixture `tests/fixtures/db_3ecc609.sql`,
  synthetic data only) opens, migrates additively, keeps every old row readable and renders the hub's pages.
- Migrations only add: no old column is dropped, renamed or retyped, so rolling back to older code still reads the file.
- No code path can place, modify or close an order (the full scan lives in test_no_order_paths.py and runs here too).
- No new strategy becomes eligible by itself: only a person can approve, and an unapproved scope is never eligible.
- Missing or failing providers (BLS, Notion/Sheets, Claude, OpenAI, the live feed) fail safe: nothing breaks and nothing
  is upgraded.
"""
import importlib
import sqlite3
from pathlib import Path

import pytest

from src.governance import policy as P

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "db_3ecc609.sql"
ENSURE_MODULES = ["src.governance.ledger", "src.agents.ledger", "src.agents.evaluation", "src.feedback.store",
                  "src.governance.authorship", "src.governance.execution", "src.governance.experiments",
                  "src.governance.pause", "src.governance.protect", "src.ingest.releases"]


def _old_db(tmp_path) -> Path:
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.executescript(FIXTURE.read_text())
    c.close()
    return db


def _schema(db) -> dict:
    c = sqlite3.connect(db)
    tabs = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    out = {t: [(r[1], (r[2] or "").upper()) for r in c.execute(f"PRAGMA table_info('{t}')")] for t in tabs}
    c.close()
    return out


def _counts(db, tables) -> dict:
    c = sqlite3.connect(db)
    out = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    c.close()
    return out


def _migrate(db):
    from src.store.db import get_connection
    conn = get_connection(db)
    for name in ENSURE_MODULES:
        importlib.import_module(name).ensure(conn)
    conn.commit()
    return conn


def test_every_module_that_creates_tables_is_in_the_migration_check():
    found = sorted(str(p.relative_to(ROOT)).replace("/", ".")[:-3] for p in (ROOT / "src").rglob("*.py")
                   if "def ensure(conn" in p.read_text() and p.name != "sandbox.py")
    assert found == sorted(ENSURE_MODULES)


def test_old_database_opens_migrates_additively_and_keeps_its_rows(tmp_path):
    db = _old_db(tmp_path)
    before = _schema(db)
    rows_before = _counts(db, before)
    assert rows_before["gov_decisions"] == 2 and rows_before["fb_items"] == 1
    conn = _migrate(db)
    _migrate(db).close()                                   # running the migration twice is harmless
    after = _schema(db)
    for t, cols in before.items():
        assert t in after, f"table {t} disappeared"
        assert after[t][:len(cols)] == cols, f"{t}: an old column was dropped, renamed or retyped"
    assert _counts(db, before) == rows_before              # nothing deleted or duplicated
    # the old rows read through today's code
    dec = [dict(r) for r in conn.execute("SELECT * FROM gov_decisions ORDER BY rowid")]
    assert all(d["status"] in P.STATUSES for d in dec) and all(d["signal_id"] for d in dec)
    from src.feedback import store as FB
    item = dict(conn.execute("SELECT * FROM fb_items").fetchone())
    assert FB.current_note(conn, item) == "old note before links existed"
    assert all(item.get(k) is None for k in ("experiment_id", "resolution"))
    # the append-only ledger still refuses edits after the migration
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE gov_decisions SET status = 'WATCH'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM gov_decisions")
    conn.close()


def test_hub_pages_render_on_the_old_database(tmp_path, monkeypatch):
    db = _old_db(tmp_path)
    monkeypatch.setenv("KORA_DB_PATH", str(db))
    import src.dashboard.app as A
    from src.store.db import get_connection
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    c = A.app.test_client()
    for page in ("/today", "/governance", "/knowledge", "/agents", "/data", "/research", "/positions?tab=costs"):
        r = c.get(page)
        assert r.status_code == 200, page


def test_no_order_capable_path_exists():
    from tests import test_no_order_paths as NO
    for name in dir(NO):
        if name.startswith("test_"):
            fn = getattr(NO, name)
            if fn.__code__.co_argcount == 0:
                fn()


def test_no_new_strategy_becomes_eligible_by_itself(tmp_path):
    from src.governance import gate as G
    from src.governance import lifecycle as LC
    from src.ops import sandbox as SB
    conn = SB.env_db(tmp_path / "t.db", approve=False)
    SB.seed_outcomes(conn, setup="my:fresh_idea", rs=[1.5] * 60, tag="great")     # an excellent forward record
    cand = SB.candidate(setup="my:fresh_idea", setup_name="Fresh idea")
    env = G.Env.load(conn, source="mt5", now=SB.NOW)
    G.evaluate_report(env, SB.report(cand), SB.META, SB.last_bar(SB.NOW))
    d = cand["decision"]
    assert d["status"] != P.ELIGIBLE_FOR_REVIEW and "SCOPE_NOT_APPROVED" in [r["code"] for r in d["reasons"]]
    scope = LC.scope_of("my:fresh_idea", "XAUUSD")
    for actor in ("kora", "atlas", "autopilot", "scheduler", "mirror"):
        with pytest.raises(PermissionError):
            LC.approve(conn, scope, "trying", actor=actor)
    # the only approval call outside the sandbox fixture is the hub's own, behind a person's request
    callers = [str(p.relative_to(ROOT)) for p in (ROOT / "src").rglob("*.py")
               if "LC.approve(" in p.read_text() or "lifecycle.approve(" in p.read_text()]
    assert sorted(callers) == ["src/dashboard/app.py", "src/ops/sandbox.py"]


def test_missing_or_failing_providers_fail_safe(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "p.db")
    # BLS down: the poll reports the error, nothing is recorded, the calendar shows no actual
    from src.ingest import releases as REL
    t = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
    ev = {"title": "CPI m/m", "currency": "USD", "time": (t - timedelta(minutes=30)).isoformat(), "impact": "High"}

    def down(url, body):
        raise OSError("network unreachable")
    res = REL.poll(conn, [ev], now=t, http=down)
    assert res.get("error") and REL.actual_for(conn, ev) is None
    # Notion / Sheets not configured: notes stay queued, nothing is lost or sent
    from src.feedback import outbox as OB
    from src.feedback import store as FB
    FB.capture(conn, "idea", "queued while mirrors are off", now=t)
    out = OB.run_once(conn, {}, now=t + timedelta(days=1))
    assert out["sent"] == 0
    # Claude: no key means a plain message, never an exception or a call
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    from src.analyst import llm
    if not llm.available():
        txt = llm.chat({}, [{"role": "user", "text": "hello"}])
        assert isinstance(txt, str) and txt
    # OpenAI (Atlas) and the live feed: covered by these existing tests, re-run here on the final revision
    from tests import test_agents as TA
    from tests import test_data_integrity as TD
    TA.test_no_key_means_no_call(tmp_path / "a", monkeypatch)
    TD.test_fallback_feed_is_never_more_than_watch()
