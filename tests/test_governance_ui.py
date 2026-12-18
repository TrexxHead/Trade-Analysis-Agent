"""The Approvals page and its API: only you can approve, only a QUALIFIED setup, always with a reason."""
from datetime import datetime, timedelta, timezone

from src.governance import ledger as GL
from src.governance import lifecycle as LC
from src.sim.engine import ENGINE_VERSION
from src.store.db import get_connection

SCOPE = "trend_pullback|XAUUSD"


def _client(tmp_path, monkeypatch):
    import src.dashboard.app as A
    db = tmp_path / "t.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    conn = get_connection(db)
    GL.ensure(conn)
    return A.app.test_client(), conn


def _seed(conn, rs):
    t0 = datetime.now(timezone.utc) - timedelta(days=40)
    for i, r in enumerate(rs):
        t = (t0 + timedelta(hours=13 * i)).isoformat()      # spread over weeks: same-day trades count as one cluster
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, entry_type, entry, stop, tp1, created_at, status, "
                     "result_r, engine_version, net_r, net_r_severe, cost_known, exit_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"ui{i}", "XAUUSD", "trend_pullback", "long", "market", 100, 99, 102, t, "won" if r > 0 else "lost", r,
                      ENGINE_VERSION, r, r - 0.1, 1, t))
    conn.commit()


def _post(c, **body):
    return c.post("/api/governance", json=body)


def test_page_renders_empty_and_with_records(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    page = c.get("/governance")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "never approve" in html and "Approved" in html
    _seed(conn, [1.8, 1.8, -1.05] * 14)
    LC.qualify(conn, SCOPE)
    html = c.get("/governance").get_data(as_text=True)
    assert "Qualified · awaiting you" in html and 'data-a="approve"' in html


def test_approve_needs_a_reason_json_and_a_qualified_scope(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    _seed(conn, [1.8, -1.05] * 5)                      # 10 outcomes: not enough to qualify
    r = _post(c, scope=SCOPE, action="approve", reason="looks good")
    assert r.status_code == 409 and "QUALIFIED" in r.get_json()["message"]
    assert LC.state(conn, SCOPE)["state"] == "SHADOW"
    # a form post (no JSON) is refused outright
    assert c.post("/api/governance", data={"scope": SCOPE, "action": "approve", "reason": "x" * 10}).status_code == 415
    _seed_more = [1.8, 1.8, -1.05] * 14
    conn.execute("DELETE FROM kora_plans")
    conn.commit()
    _seed(conn, _seed_more)
    LC.qualify(conn, SCOPE)
    assert _post(c, scope=SCOPE, action="approve", reason="").status_code == 400      # reason required
    r = _post(c, scope=SCOPE, action="approve", reason="reviewed the forward record")
    assert r.get_json() == {"ok": True, "state": "APPROVED"}
    ev = GL.events(conn, SCOPE)[0]
    assert ev["actor"] == "user" and ev["reason"] == "reviewed the forward record"


def test_exception_quarantine_and_reinstate(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    assert _post(c, scope=SCOPE, action="exception", reason="want to watch it").get_json()["ok"]
    assert LC.state(conn, SCOPE)["exception"]
    assert _post(c, scope=SCOPE, action="quarantine", reason="spread too wide lately").get_json()["state"] == "QUARANTINED"
    assert _post(c, scope=SCOPE, action="exception", reason="again please").status_code == 409
    assert _post(c, scope=SCOPE, action="reinstate", reason="spreads are normal").get_json()["state"] == "SHADOW"
    assert _post(c, scope=SCOPE, action="launch", reason="nope nope").status_code == 400


def test_decisions_and_healthz(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    assert c.get("/api/decisions").get_json() == {"decisions": []}
    h = c.get("/healthz")
    assert h.status_code == 503 and h.get_json()["state"] == "down"
    assert "account" not in h.get_json()                  # no account data on the health endpoint


def test_verdict_follows_the_gate_not_the_engine():
    from src.governance import gate as G
    rep = {"verdict": "Setup: ...", "candidates": [
        {"setup_name": "Trend pullback", "direction": "long", "grade": "A", "confidence": 74, "rr1": 2.0,
         "decision": {"status": "NOT_ELIGIBLE", "label": "Not eligible", "tone": "r", "actionable": False,
                      "reasons": [{"code": "SCOPE_NOT_APPROVED", "message": "Not approved by you"}]}}]}
    G._rewrite_verdict(rep)
    assert rep["verdict"].startswith("Not eligible: Trend pullback long") and "Not approved" in rep["verdict"]
    assert rep["verdict_tone"] == "r"
    rep["candidates"][0]["decision"] = {"status": "ELIGIBLE_FOR_REVIEW", "label": "Eligible for review", "actionable": True}
    G._rewrite_verdict(rep)
    assert rep["verdict"].startswith("Eligible for your review") and rep["verdict_tone"] == "g"


def test_telegram_status_is_read_only_and_setups_show_decisions(tmp_path, monkeypatch):
    from src.analyst import telegram_bot as TB
    from src.store.db import save_analysis
    db = tmp_path / "tg.db"
    monkeypatch.setattr(TB, "_conn", lambda: get_connection(db))
    sent = []
    monkeypatch.setattr(TB, "reply", lambda html, photos=None: sent.append(html))
    TB.handle("/status")
    assert "Approved setups: none yet" in sent[-1] and "never from chat" in sent[-1]
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "timeframe": "H1", "grade": "A",
            "confidence": 72, "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0, "tp2": 2690.0, "rr1": 2.0, "rr2": 4.0, "rating": 5,
            "decision": {"status": "NOT_ELIGIBLE", "label": "Not eligible", "actionable": False,
                         "reasons": [{"code": "SCOPE_NOT_APPROVED", "message": "Not approved by you"}]}}
    save_analysis(get_connection(db), "XAUUSD", "c1", {"code": "XAUUSD", "digits": 2, "candidates": [cand]})
    TB.handle("/setups")
    assert "⛔ <b>Not eligible</b> - Not approved by you" in sent[-1]


def test_kill_switch_and_loss_cooldown_are_logged_with_a_reason(tmp_path, monkeypatch):
    from src.analyst.config import get_settings
    c, conn = _client(tmp_path, monkeypatch)
    assert _post(c, action="policy", kill_switch=True, reason="").status_code == 400
    r = _post(c, action="policy", kill_switch=True, reason="stepping away for the week")
    assert r.get_json()["kill_switch"] is True and get_settings(conn)["governance"]["kill_switch"] is True
    r = _post(c, action="policy", loss_cooldown_h=500, reason="cool off after losses")
    assert r.get_json()["loss_cooldown_h"] == 72                       # clamped
    ev = [e for e in GL.events(conn) if e["scope"] == "policy|*"]
    assert len(ev) == 2 and all(e["actor"] == "user" for e in ev)
    html = c.get("/governance").get_data(as_text=True)
    assert "Kill switch" in html and 'id="gov-kill"' in html and "Your limits" in html


def test_banner_shows_kill_switch_and_backup_failures(tmp_path, monkeypatch):
    from src.store.db import kv_set
    c, conn = _client(tmp_path, monkeypatch)
    monkeypatch.delenv("KORA_BACKUP_KEY", raising=False)
    assert "Kill switch is ON" not in c.get("/governance").get_data(as_text=True)
    _post(c, action="policy", kill_switch=True, reason="testing the banner")
    kv_set(conn, "backup_state", {"error": "not enough free disk for a backup"})
    html = c.get("/").get_data(as_text=True)
    assert "Kill switch is ON" in html and "The last backup failed: not enough free disk" in html


def test_chat_gets_the_decision_and_the_rules(monkeypatch):
    import src.dashboard.app as A
    from src.analyst import llm
    assert A._decision_packet(None)["status"] == "NOT_CHECKED"
    pk = A._decision_packet({"status": "WATCH", "label": "Watch only", "actionable": False,
                             "reasons": [{"message": "Not approved for this market"}]})
    assert pk["eligible_for_live_review"] is False and pk["reasons"] == ["Not approved for this market"]
    seen = {}
    monkeypatch.setattr(llm, "_create", lambda **kw: seen.update(kw) or "ok")
    llm.chat({"x": 1}, [{"role": "user", "text": "should I take gold?"}])
    assert "DECISION RULES" in seen["system"] and "never an instruction to enter" in seen["system"]
