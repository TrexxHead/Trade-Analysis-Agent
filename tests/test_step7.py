"""Step 7: improvements made visible on existing pages (Today, Workspace, Research, Portfolio, Knowledge)."""
import json
from datetime import datetime, timedelta, timezone

from src.dashboard import today as TD
from src.governance import ledger as GL
from src.governance import pause as PZ
from src.governance import policy as P
from src.store.db import get_connection, kv_set, save_analysis
from tests.test_today import NOW, _cand, _client, _db, _rep


# ---------------------------------------------------------------- S7.01 Today
def test_today_reads_first_pause_feed_and_first_blocker(tmp_path):
    conn = _db(tmp_path)
    save_analysis(conn, "XAUUSD", "c1", _rep(_cand(P.WATCH, ["SCOPE_NOT_APPROVED"])))
    kv_set(conn, "last_cycle", {"at": NOW.isoformat()})
    t = TD.build(conn, NOW)
    at = t["attention"]
    assert at["pauses"] == [] and at["position"] is None
    assert at["blocker"]["kind"] in ("feed", "gate")           # no fresh quotes in this database: the feed is the blocker
    PZ.pause(conn, PZ.GLOBAL, cause="news week", actor="user", now=NOW)
    at = TD.build(conn, NOW)["attention"]
    assert at["pauses"] and at["blocker"]["kind"] == "pause" and "position warnings still work" in at["blocker"]["text"]


def test_today_first_blocker_is_the_gate_reason_and_a_quiet_day_is_valid():
    h = {"state": "ok", "quotes": {"freshest_s": 20}, "feed": {"source": "mt5", "fallback": False}}
    cards = [{"bucket": "watch", "code": "XAUUSD", "chart": "/charts/mtf?code=XAUUSD",
              "cand": {"setup_name": "Trend pullback"}, "decision": {"reasons": [P.reason("SCOPE_NOT_APPROVED")]}}]
    at = TD.attention(None, h, [], cards, NOW)
    assert at["blocker"]["kind"] == "gate" and at["blocker"]["code"] == "XAUUSD" and "Not approved" in at["blocker"]["text"]
    assert at["feed"]["state"] == "fresh"
    quiet = TD.attention(None, h, [], [], NOW)
    assert quiet["blocker"]["kind"] == "none" and "valid outcome" in quiet["blocker"]["text"]
    assert TD.attention(None, h, [], [{**cards[0], "bucket": "eligible"}], NOW)["blocker"] is None


def test_today_top_position_warning_ranks_close_above_no_stop():
    h = {"state": "ok", "quotes": {"freshest_s": 20}, "feed": {}}
    pos = [{"code": "XAGUSD", "advice": "HOLD", "stop_loss": None, "pnl": -2, "chart": "/c1"},
           {"code": "XAUUSD", "advice": "CLOSE", "stop_loss": 99, "pnl": -1, "advice_why": "structure broke", "chart": "/c2"},
           {"code": "V75", "advice": "HOLD", "stop_loss": 1, "pnl": 3}]
    w = TD.attention(None, h, pos, [], NOW)["position"]
    assert w["code"] == "XAUUSD" and w["action"] == "Close" and w["more"] == 1
    w2 = TD.attention(None, h, pos[:1], [], NOW)["position"]
    assert w2["action"] == "No stop"


def test_today_page_shows_the_strip(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    save_analysis(conn, "XAUUSD", "c1", _rep(_cand(P.WATCH, ["SCOPE_NOT_APPROVED"])))
    html = c.get("/today").get_data(as_text=True)
    for s in ("Top position warning", "Pause", "Feed", "First blocker", "Not paused"):
        assert s in html


# ---------------------------------------------------------------- S7.02 Workspace
def test_workspace_facts_confirmation_expiry_and_distance():
    from src.dashboard.app import workspace_facts
    rep = {"price": 100.6, "atr": 1.0}
    cand = _cand(P.WAIT_FOR_CONFIRMATION, ["CONFIRMATION_INCOMPLETE"], trigger="15m close above 100")
    ws = workspace_facts(rep, cand, NOW)
    assert ws["confirmed"] is False and ws["trigger"] == "15m close above 100"
    assert ws["distance"]["side"] == "above" and ws["distance"]["atr"] == 0.6 and ws["distance"]["risk"] == 0.6
    assert 0 < ws["seconds_left"] <= 3600 and not ws["expired"]
    assert workspace_facts(rep, _cand(P.ELIGIBLE_FOR_REVIEW), NOW)["confirmed"] is True
    assert workspace_facts({}, None) == {}


def _bars(n, tf_min=60, end=None):
    end = end or NOW.replace(minute=0, second=0, microsecond=0)
    t0 = end - timedelta(minutes=tf_min * n)
    return [{"time": (t0 + timedelta(minutes=tf_min * i)).isoformat(), "open": 100 + i, "high": 101 + i, "low": 99 + i,
             "close": 100.5 + i} for i in range(n)]


def test_chart_as_of_shows_only_what_was_known_and_the_decision_then(tmp_path, monkeypatch):
    import src.dashboard.app as A
    c, conn = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(A, "_chart_candles", lambda conn, meta, tf, count: _bars(200))
    sig = GL.upsert_signal(conn, "k-asof", {"scope": "trend_pullback|XAUUSD", "code": "XAUUSD", "direction": "long",
                                            "timeframe": "H1", "entry": 150.0, "stop": 148.0, "tp1": 154.0},
                           3600, NOW - timedelta(hours=60))
    conn.execute("INSERT INTO gov_decisions (decision_id, signal_id, code, scope, status, reasons_json, evaluated_at, expires_at, "
                 "policy_version, engine_version) VALUES ('dec-asof', ?, 'XAUUSD', 'trend_pullback|XAUUSD', ?, ?, ?, ?, 'p1', 'sim-1.0')",
                 (sig["signal_id"], P.WATCH, json.dumps([P.reason("SCOPE_NOT_APPROVED")]),
                  (NOW - timedelta(hours=60)).isoformat(), (NOW - timedelta(hours=59)).isoformat()))
    conn.commit()
    t = (NOW - timedelta(hours=50)).replace(minute=0, second=0, microsecond=0)
    from urllib.parse import quote
    d = c.get(f"/api/chart/XAUUSD?tf=H1&asof={quote(t.isoformat())}").get_json()
    assert d["candles"] and all(datetime.fromisoformat(b["time"]) + timedelta(hours=1) <= t for b in d["candles"])
    assert d["asof"]["decision"]["decision_id"] == "dec-asof" and d["asof"]["decision"]["expired_then"] is True
    assert all(o["dash"] and "then" in o["label"] for o in d["overlays"])          # hypothetical, labelled as of then
    assert d["trades"] == [] and d["plan"] is None                                 # no positions or today's plan in the past
    assert c.get("/api/chart/XAUUSD?tf=H1&asof=yesterday").status_code == 400
    m = c.get("/charts/mtf?code=XAUUSD&m5=1").get_data(as_text=True)
    assert 'data-chart="M5"' in m and "Known at" in m and "Kora plan (hypothetical)" in m and "Your position (actual)" in m


# ---------------------------------------------------------------- S7.03 Research
def test_research_shows_frozen_candidates_with_history_review_and_prior_failures(tmp_path, monkeypatch):
    from src.governance import protect as PR
    from tests.test_research_protect import FIELDS, SPEC
    c, conn = _client(tmp_path, monkeypatch)
    old = {**SPEC, "params": {**SPEC["params"], "tp_r": 2.5}}
    PR.register(conn, old, {**FIELDS, "hypothesis": "an older near copy"}, "user", name="old rsi2")
    PR.record_trial(conn, PR.fingerprint(old), "failed", note="95% lower bound <= 0")
    pre = PR.register(conn, SPEC, FIELDS, "user", name="rsi2 trend",
                      reopen={"kind": "named_change", "detail": "target cut from 2.5R to 2.0R after the cost study"})
    PR.record_trial(conn, pre["fp"], "completed", note="first look",
                    features={"n": 41, "mean": 0.06, "lo": -0.11, "hi": 0.23}, prereg_id=pre["prereg_id"])
    v = {x["name"]: x for x in PR.candidates_view(conn, now=NOW)}
    cur = v["rsi2 trend"]
    assert cur["history"][0]["n"] == 41 and cur["history"][0]["lo"] == -0.11
    assert cur["review_date"] and cur["prior_failures"] and cur["prior_failures"][0]["failed"]
    assert v["old rsi2"]["state"] == "failed" and v["old rsi2"]["failed_checks"]
    kv_set(conn, "research", {"instruments": {"XAUUSD": {"cost": 0.2, "bars": {}, "families": {}, "rows": [
        {"name": "MACD trend", "family": "trend", "preset": "macd", "status": "tested", "tf": "H1", "confidence": 70.0,
         "oos_stats": {"n": 30, "expectancy": 0.1, "pf": 1.2}, "is_stats": {"n": 50, "expectancy": 0.2},
         "oos_days": 20, "oos_n_eff": 18.0, "oos_lo": -0.05, "oos_hi": 0.25}]}}})
    html = c.get("/research").get_data(as_text=True)
    assert "30 trades" in html and "20 days" in html and "95% range -0.05 to +0.25R" in html and "chance it's luck 30%" in html
    assert "Frozen candidates" in html and "rsi2 trend" in html and "-0.11" in html and "Similar strategies that failed" in html
    assert "Sample and uncertainty" in html and "Confidence avg" not in html


# ---------------------------------------------------------------- S7.04 Portfolio
def test_costs_tab_keeps_actual_demo_paper_and_shadow_apart(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    kv_set(conn, "accounts_registry", {"111": {"type": "REAL"}, "222": {"type": "DEMO"}})
    from src.store import accounts as AC
    kv_set(conn, AC.REG, {"111": {"type": "REAL"}, "222": {"type": "DEMO"}})
    for i, (acct, pnl) in enumerate([("111", 5.0), ("111", -2.0), ("222", 40.0), ("333", 9.0)]):
        conn.execute("INSERT INTO trades (id, source, account_id, symbol, direction, volume, open_price, close_price, open_time, "
                     "close_time, pnl) VALUES (?, 'mt5', ?, 'XAUUSD', 'buy', 0.01, 1, 1, ?, ?, ?)",
                     (f"t{i}", acct, (NOW - timedelta(days=1)).isoformat(), (NOW - timedelta(hours=20)).isoformat(), pnl))
    conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, created_at, status, resolved_at, net_r) "
                 "VALUES ('p1', 'XAUUSD', 'trend_pullback', 'long', ?, 'resolved', ?, -1.0)", (NOW.isoformat(), NOW.isoformat()))
    conn.commit()
    from src.dashboard import portfolio as PF
    from src.store.db import get_trades
    rc = PF.records(conn, get_trades(conn), now=NOW)["rows"]
    assert rc["actual"]["n"] == 2 and rc["actual"]["total"] == 3.0
    assert rc["demo"]["n"] == 1 and rc["demo"]["total"] == 40.0
    assert rc["shadow"]["n"] == 1 and rc["shadow"]["unit"] == "R" and rc["paper"]["n"] == 0
    ex = PF.exposure([{"code": "XAUUSD", "direction": "buy"}, {"code": "XAGUSD", "direction": "buy"},
                      {"code": "XAUUSD", "direction": "buy", "acct_kind": "demo"}])
    live = [g for g in ex if g["account"] == "live"]
    assert live[0]["linked"] and live[0]["positions"] == 2 and any(g["account"] == "demo" for g in ex)
    html = c.get("/positions?tab=costs").get_data(as_text=True)
    for s in ("Your record, kept apart", "never traded", "practice fills", "Expected vs observed costs", "Exposure groups",
              "Your process", "left out of both rows"):
        assert s in html, s


# ---------------------------------------------------------------- S7.05 Knowledge
def test_knowledge_links_a_note_to_decision_critique_experiment_and_resolution(tmp_path, monkeypatch):
    from src.feedback import store as FS
    from tests.test_agents import Env, SETTINGS, _bars as abars, _fake, _rep as arep
    from src.agents import orchestrator as OR
    c, conn = _client(tmp_path, monkeypatch)
    rep, cand = arep(sid="sig-kn")
    OR.review_candidate(conn, SETTINGS, Env(), rep, {}, cand, {"H1": abars()}, provider=_fake("oppose"), now=NOW)
    it = FS.capture(conn, "disagree", "should have been a buy", signal_id="sig-kn", code="XAUUSD",
                    links={"experiment_id": "EXP-7", "hypothesis": "retests hold in London", "resolution": "experiment"})
    FS.correct(conn, it["capture_id"], "should have been a buy on the retest", "made it specific")
    html = c.get("/knowledge").get_data(as_text=True)
    for s in ("Independent critique", "Atlas: oppose", "EXP-7", "retests hold in London", "experiment", "corrected, v1",
              "should have been a buy on the retest"):
        assert s in html, s


# ---------------------------------------------------------------- S7.09 review cadences
def test_reviews_run_when_due_record_owner_and_raise_incidents(tmp_path, monkeypatch):
    from src.ops import reviews as RVW
    from src.governance import registry as RG
    monkeypatch.setattr("src.ops.backup.status", lambda *a, **k: {"age_h": None})
    monkeypatch.setattr("src.ops.backup.last_drill", lambda *a, **k: None)
    conn = _db(tmp_path)
    ran = RVW.run_due(conn, NOW)
    assert ran == ["daily", "weekly", "monthly", "quarterly"]
    assert RVW.run_due(conn, NOW + timedelta(hours=1)) == []                       # nothing due again yet
    assert RVW.run_due(conn, NOW + timedelta(days=1, minutes=1)) == ["daily"]
    st = {r["cadence"]: r for r in RVW.summary(conn, NOW + timedelta(days=1, minutes=2))}
    d = {x["check"]: x for x in st["daily"]["results"]}
    assert d["scan_lag"]["ok"] is False and d["backup_age"]["ok"] is False and "backup_kora.py" in d["backup_age"]["action"]
    assert d["overdue_sync"]["ok"] is None                                          # mirrors off: not judged, not passed
    assert st["daily"]["owner"].startswith("Kora") and st["weekly"]["owner"].startswith("you")
    assert st["daily"]["next_due"] and st["daily"]["ok"] is False and st["daily"]["last_ok"] is None
    keys = {i["key"] for i in RG.incidents(conn, open_only=True) if i["kind"] == "review"}
    assert "daily:scan_lag" in keys and "daily:backup_age" in keys and "monthly:restore_drill" in keys
    assert not any(k.startswith("weekly:") for k in keys)                          # human checks never raise incidents
    kv_set(conn, "last_cycle", {"at": (NOW + timedelta(days=2)).isoformat()})
    RVW.run(conn, "daily", NOW + timedelta(days=2))
    keys = {i["key"] for i in RG.incidents(conn, open_only=True) if i["kind"] == "review"}
    assert "daily:scan_lag" not in keys                                             # resolved once the check passes


def test_reviews_panel_on_data_health(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    from src.ops import reviews as RVW
    monkeypatch.setattr("src.ops.backup.last_drill", lambda *a, **k: None)
    RVW.run(conn, "weekly", NOW)
    html = c.get("/data").get_data(as_text=True)
    assert 'id="reviews"' in html and "Quarterly" in html and "not run yet" in html and "Not automated" in html


def test_workspace_hides_the_current_decision_while_showing_a_past_time(tmp_path, monkeypatch):
    """S7.02: in "Known at" mode the panel must not mix today's decision into the past view."""
    c, conn = _client(tmp_path, monkeypatch)
    html = c.get("/charts/mtf?code=XAUUSD").get_data(as_text=True)
    assert 'id="mtf-now"' in html and 'id="mtf-then" hidden' in html
    assert "now.hidden = true" in html          # the script hides the current decision when asof is set
    assert "Kora plan (hypothetical)" in html and "Your position (actual)" in html


def test_offline_note_and_focus_rings_are_in_the_shared_assets():
    """S7.06 / X4: a dropped connection is said out loud, and keyboard focus is always visible."""
    from pathlib import Path
    js = Path("src/dashboard/static/kora.js").read_text()
    css = Path("src/dashboard/static/kora.css").read_text()
    assert "addEventListener('offline'" in js and "offline-note" in js and "K.setOffline(true)" in js
    assert ".offline-note{" in css and "[hidden]{display:none!important}" in css
    assert "input.field:focus" in css and "canvas.kc-canvas:focus-visible" in css
    assert "canvas.style.outline = 'none'" not in Path("src/dashboard/static/chart.js").read_text()


def test_ui_audit_record_passes_every_check():
    """S7.06: the committed audit (node scripts/ui_audit.js) covers 1280, 390 and 320 px and every check passed."""
    from pathlib import Path
    d = json.loads(Path("docs/implementation/ui_audit.json").read_text())
    assert {p["width"] for p in d["pages"]} == {1280, 390, 320}
    assert all(d["summary"][k] for k in ("keyboard_ok", "axes_ok", "offline_ok", "reach_ok"))
    assert d["summary"]["pages_with_problems"] == 0
    reach = {(r["width"], r["task"]): r["actions"] for r in d["reach"]}
    assert all(reach[(w, "chart from Today")] == 1 and reach[(w, "feedback on a decision")] == 2 for w in (1280, 390, 320))


def test_cost_register_lists_every_service_with_first_year_cost_and_no_secrets():
    """S7.08: every paid-or-free service has a row; nothing is priced from memory without a date."""
    from pathlib import Path
    doc = Path("docs/KORA-IMPLEMENTATION.md").read_text()
    sec = doc.split("## Cost register", 1)[1].split("\n## ", 1)[0]
    assert "Pricing date:" in sec and "First-year incremental" in sec
    for item in ("Claude", "OpenAI (Atlas)", "Market data", "Release figures", "Notion / Google Sheets", "Hosting",
                 "Windows VPS", "Remote access", "Backups and storage", "Monitoring", "Maintenance"):
        assert item in sec, item
    assert "sk-" not in sec and "@" not in sec
    cad = doc.split("## Review cadences", 1)[1].split("\n## ", 1)[0]
    for c in ("Daily", "Weekly", "Monthly", "Quarterly"):
        assert f"| {c} |" in cad
