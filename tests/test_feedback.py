"""K05: feedback ledger, outbox, Notion / Sheets adapters (mocked), inbound inbox, provisioning, UI and Telegram."""
import json
import socket
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.feedback import adapters as AD
from src.feedback import inbound as IN
from src.feedback import outbox as OB
from src.feedback import provision as PR
from src.feedback import store as S
from src.store.db import get_connection, kv_set

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path):
    return get_connection(tmp_path / "t.db")


def _sync_on(conn, dests=("notion", "sheets")):
    kv_set(conn, "settings", {"feedback_sync": {"enabled": True, "destinations": list(dests)}})


# ------------------------------------------------------------------ ledger
def test_capture_is_idempotent_and_original_immutable(conn):
    a = S.capture(conn, "unclear", "why watch only?", capture_id="fb_000000000001", code="XAUUSD", now=NOW)
    b = S.capture(conn, "unclear", "again", capture_id="fb_000000000001", now=NOW)
    assert a == b and S.counts(conn)["total"] == 1 and a["severity"] == "low"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE fb_items SET note = 'edited' WHERE capture_id = 'fb_000000000001'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM fb_items")
    with pytest.raises(S.FeedbackError):
        S.capture(conn, "nonsense")


def test_revisions_record_every_change_and_keep_the_note(conn):
    it = S.capture(conn, "incorrect", "stop was inside the spread", now=NOW)
    assert it["severity"] == "medium"
    S.revise(conn, it["capture_id"], {"status": "accepted", "experiment_id": "EXP-12"}, "real issue", now=NOW + timedelta(hours=1))
    S.revise(conn, it["capture_id"], {"status": "accepted"}, "no-op")                      # unchanged: no revision
    revs = S.revisions(conn, it["capture_id"])
    assert [(r["field"], r["old"], r["new"]) for r in revs] == [("status", "new", "accepted"), ("experiment_id", None, "EXP-12")]
    assert S.get(conn, it["capture_id"])["note"] == "stop was inside the spread"
    with pytest.raises(S.FeedbackError):
        S.revise(conn, it["capture_id"], {"note": "x"}, "nope")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM fb_revisions")


def test_export_never_includes_account_data(conn):
    it = S.capture(conn, "helpful", "nice", code="V75", signal_id="abc", now=NOW)
    row = S.export_row({**it, "account_id": "123456", "balance": 1.51})
    assert "account_id" not in row and "balance" not in row and row["signal_id"] == "abc"
    assert S.export_row(it, {"signal_ids": False})["signal_id"] is None


# ------------------------------------------------------------------ outbox
def test_nothing_is_queued_while_sync_is_off(conn):
    S.capture(conn, "idea", "x", now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM fb_outbox").fetchone()[0] == 0
    assert OB.health(conn)["enabled"] == []


class _Flaky:
    def __init__(self, fails):
        self.fails, self.calls = list(fails), []

    def upsert(self, row, ver):
        self.calls.append(row["capture_id"])
        if self.fails:
            raise self.fails.pop(0)
        return "remote-1"


def test_outbox_backoff_retry_after_dead_letter_and_replay(conn):
    _sync_on(conn, ["notion"])
    S.capture(conn, "bug", "broken chart", now=NOW)
    ad = _Flaky([OB.RetryLater("429", after=30), RuntimeError("boom")])
    assert OB.run_once(conn, {"notion": ad}, NOW)["retry"] == 1
    nxt = conn.execute("SELECT next_at FROM fb_outbox").fetchone()[0]
    assert nxt == (NOW + timedelta(seconds=30)).isoformat()                                  # Retry-After honoured
    assert OB.run_once(conn, {"notion": ad}, NOW + timedelta(seconds=10))["retry"] == 0      # not due yet
    assert OB.run_once(conn, {"notion": ad}, NOW + timedelta(seconds=31))["retry"] == 1      # boom -> backoff 2 min
    r = OB.run_once(conn, {"notion": ad}, NOW + timedelta(minutes=5))
    assert r["sent"] == 1 and OB.health(conn, NOW)["destinations"]["notion"]["last_success"]
    S.capture(conn, "bug", "second", now=NOW)
    perm = _Flaky([OB.Permanent("HTTP 400 bad property")])
    assert OB.run_once(conn, {"notion": perm}, NOW + timedelta(minutes=6))["dead"] == 1
    h = OB.health(conn, NOW)["destinations"]["notion"]
    assert h["dead"] == 1 and "bad property" in h["last_error"]
    assert OB.replay(conn, now=NOW + timedelta(minutes=7)) == 1 and OB.run_once(conn, {"notion": _Flaky([])}, NOW + timedelta(minutes=7))["sent"] == 1


def test_outbox_gives_up_after_max_attempts(conn):
    _sync_on(conn, ["sheets"])
    S.capture(conn, "idea", "x", now=NOW)
    t = NOW
    ad = _Flaky([RuntimeError("down")] * OB.MAX_ATTEMPTS)
    for _ in range(OB.MAX_ATTEMPTS):
        OB.run_once(conn, {"sheets": ad}, t)
        t += timedelta(hours=7)
    assert tuple(conn.execute("SELECT status, attempts FROM fb_outbox").fetchone()) == ("dead", OB.MAX_ATTEMPTS)


# ------------------------------------------------------------------ adapters (mocked HTTP)
class _Http:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def _row(conn):
    it = S.capture(conn, "unclear", "=HYPERLINK(\"x\")", code="XAUUSD", now=NOW)
    return S.export_row(it), S.sync_version(it)


def test_notion_upsert_creates_then_updates_with_pinned_version(conn):
    row, ver = _row(conn)
    http = _Http([(200, {}, {"results": []}), (200, {}, {"id": "page-1"}),
                  (200, {}, {"results": [{"id": "page-1"}]}), (200, {}, {"id": "page-1"})])
    n = AD.NotionAdapter("secret", "db1", http)
    assert n.upsert(row, ver) == "page-1" and n.upsert(row, ver) == "page-1"
    methods = [c[0] for c in http.calls]
    assert methods == ["POST", "POST", "POST", "PATCH"]
    assert all(c[2]["Notion-Version"] == AD.NOTION_VERSION for c in http.calls)
    assert http.calls[1][3]["properties"]["Capture ID"]["title"][0]["text"]["content"] == row["capture_id"]


def test_notion_rate_limit_timeout_and_permanent(conn):
    row, ver = _row(conn)
    with pytest.raises(OB.RetryLater) as e:
        AD.NotionAdapter("s", "db", _Http([(429, {"Retry-After": "12"}, {})])).upsert(row, ver)
    assert e.value.after == 12
    with pytest.raises(OB.RetryLater):              # uncertain timeout -> retry (the next try looks up first)
        AD.NotionAdapter("s", "db", _Http([(200, {}, {"results": []}), socket.timeout()])).upsert(row, ver)
    with pytest.raises(OB.Permanent):
        AD.NotionAdapter("s", "db", _Http([(401, {}, {"message": "unauthorized"})])).upsert(row, ver)


def test_sheets_batch_raw_and_formula_guard(conn):
    row, ver = _row(conn)
    old = S.capture(conn, "idea", "+1 more", now=NOW)
    http = _Http([(200, {}, {"values": [["capture_id"], [old["capture_id"]]]}), (200, {}, {}), (200, {}, {})])
    sh = AD.SheetsAdapter(lambda: "tok", "sheet1", http=http)
    out = sh.upsert_many([(row, ver), (S.export_row(old), S.sync_version(old))])
    assert out[0].endswith("!new") and out[1] == "Feedback!2"
    upd, app = http.calls[1], http.calls[2]
    assert upd[3]["valueInputOption"] == "RAW" and "valueInputOption=RAW" in app[1]
    note_new = app[3]["values"][0][AD.COLUMNS.index("note")]
    note_old = upd[3]["data"][0]["values"][0][AD.COLUMNS.index("note")]
    assert note_new == "'=HYPERLINK(\"x\")" and note_old == "'+1 more"
    assert AD.safe_cell(-3) == -3 and AD.safe_cell("-3") == "'-3" and AD.safe_cell(None) == ""


# ------------------------------------------------------------------ inbound
def test_inbound_dedupe_echo_apply_conflict_invalid_and_create(conn):
    it = S.capture(conn, "incorrect", "x", now=NOW)
    cid, ver = it["capture_id"], S.sync_version(it)
    acks = IN.apply(conn, "notion", [
        {"remote_key": "r1", "capture_id": cid, "status": "New", "sync_version": ver},                 # echo
        {"remote_key": "r2", "capture_id": cid, "status": "Accepted", "sync_version": ver},            # clean edit
        {"remote_key": "r2", "capture_id": cid, "status": "Done", "sync_version": ver},                # duplicate key
        {"remote_key": "r3", "capture_id": "fb_nope", "status": "Done"},                               # unknown id
        {"remote_key": "r4", "capture_id": cid, "status": "Maybe"},                                    # bad value
        {"remote_key": "r5", "note": "from my phone", "category": "Idea"},                             # new row
    ])
    assert [a["result"] for a in acks] == ["echo", "applied", "duplicate", "invalid", "invalid", "created"]
    assert S.get(conn, cid)["status"] == "accepted"
    rev = S.revisions(conn, cid)[-1]
    assert rev["origin"] == "notion" and rev["actor"] == "notion"
    S.revise(conn, cid, {"status": "testing"}, "local change")
    acks = IN.apply(conn, "notion", [{"remote_key": "r6", "capture_id": cid, "status": "Done", "sync_version": ver}])
    assert acks[0]["result"] == "conflict" and S.get(conn, cid)["status"] == "testing"
    assert IN.conflicts(conn)[0]["capture_id"] == cid


def test_mirror_edits_are_not_echoed_back(conn):
    _sync_on(conn, ["notion"])
    it = S.capture(conn, "unclear", "x", now=NOW)
    before = conn.execute("SELECT COUNT(*) FROM fb_outbox").fetchone()[0]
    IN.apply(conn, "notion", [{"remote_key": "a", "capture_id": it["capture_id"], "status": "Triaged",
                               "sync_version": S.sync_version(it)}])
    assert conn.execute("SELECT COUNT(*) FROM fb_outbox").fetchone()[0] == before


def test_provisioning_dry_run_lists_everything():
    p = PR.plan()
    assert set(AD.COLUMNS) == set(p["sheets"]["columns"]) and "Capture ID" in p["notion"]["properties"]
    t = PR.text()
    assert t.startswith("DRY RUN") and "Protect Feedback!A:A" in t and "Never exported" in t


# ------------------------------------------------------------------ hub and Telegram
def test_api_capture_and_triage(tmp_path, monkeypatch):
    import src.dashboard.app as A
    db = tmp_path / "t.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    c = A.app.test_client()
    assert c.post("/api/feedback", data="category=helpful").status_code == 415
    body = {"capture_id": "fb_0123456789ab", "category": "missed_setup", "note": "gold sweep at 9:30",
            "target_kind": "chart", "target_id": "XAUUSD:M15", "code": "XAUUSD"}
    r = c.post("/api/feedback", json=body).get_json()
    assert r["ok"] and r["capture_id"] == "fb_0123456789ab"
    assert c.post("/api/feedback", json=body).get_json()["capture_id"] == "fb_0123456789ab"     # double tap
    assert c.post("/api/feedback", json={**body, "capture_id": "x;drop"}).status_code == 400
    assert c.post("/api/feedback/fb_0123456789ab", json={"status": "accepted", "why": "worth a test"}).get_json()["ok"]
    page = c.get("/knowledge").get_data(as_text=True)
    assert "gold sweep at 9:30" in page and "worth a test" in page and "Off. Your feedback stays on this PC" in page
    assert 'data-fb="chart"' in c.get("/charts?code=XAUUSD").get_data(as_text=True)


def test_telegram_feedback_command_and_alert_buttons(tmp_path, monkeypatch):
    from src.analyst import telegram_bot as TB
    db = tmp_path / "t.db"
    monkeypatch.setattr(TB, "_conn", lambda: get_connection(db))
    out = TB.cmd_feedback("wrong the XAUUSD stop was too tight")
    conn = get_connection(db)
    it = S.items(conn)[0]
    assert "incorrect" in out and it["category"] == "incorrect" and it["origin"] == "telegram"
    assert it["note"] == "the XAUUSD stop was too tight" and it["code"] == "XAUUSD"
    assert "Tell me what to improve" in TB.cmd_feedback("")
    mk = TB.feedback_markup("a1b2c3d4e5f6a7b8")
    assert all(len(b["callback_data"].encode()) <= 64 for b in mk["inline_keyboard"][0])
    sent = []
    monkeypatch.setattr(TB, "_api", lambda m, p, timeout=15: sent.append((m, p)) or {})
    cq = {"id": "cq1", "data": "k:a1b2c3d4e5f6a7b8:u", "message": {"message_id": 5, "chat": {"id": 1}}}
    TB.handle_callback(cq)
    TB.handle_callback(cq)                                                         # a retried tap
    alerts = [i for i in S.items(conn) if i["target_kind"] == "alert"]
    assert len(alerts) == 1 and alerts[0]["category"] == "unclear" and alerts[0]["signal_id"] == "a1b2c3d4e5f6a7b8"
    assert any(m == "editMessageReplyMarkup" for m, _ in sent)
