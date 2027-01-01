"""Position manager, calmer notifications and the Telegram assistant."""
from datetime import datetime, timedelta, timezone

from src.analyst import notify, position_watch as PW, telegram_bot as TB

POS = {"id": "1", "code": "XAUUSD", "symbol": "XAUUSD", "direction": "buy", "volume": 0.01, "digits": 2,
       "open_price": 2650.0, "current_price": 2650.0, "stop_loss": 2640.0, "take_profit": 2680.0, "profit": 0.0, "swap": 0.0}
REP = {"code": "XAUUSD", "atr": 6.0, "bias": "Bullish", "confidence": 70, "candidates": [], "key_levels": []}


def test_hold_when_nothing_changed():
    assert PW.assess(POS, REP, None, [], {})["action"] == "HOLD"


def test_protect_at_one_r():
    a = PW.assess({**POS, "current_price": 2661.0}, REP, None, [], {})
    assert a["action"] == "PROTECT" and a["r"] > 1


def test_partial_when_level_in_the_way():
    rep = {**REP, "key_levels": [{"price": 2662.5, "kind": "resistance", "tf": "H1", "distance_atr": 0.2}]}
    a = PW.assess({**POS, "current_price": 2661.0}, rep, None, [], {})
    assert a["action"] == "TAKE_PARTIAL" and any("running into" in r for r in a["reasons"])


def test_close_when_market_turns_against_a_loser():
    rep = {**REP, "bias": "Bearish", "confidence": 72,
           "candidates": [{"direction": "short", "confidence": 70, "grade": "A", "setup_name": "Breakdown"}]}
    a = PW.assess({**POS, "current_price": 2643.0}, rep, None, [], {})
    assert a["action"] == "CLOSE" and a["severity"] == 3


def test_giveback_and_news():
    a = PW.assess({**POS, "current_price": 2651.0}, REP, None, [], {"mfe_r": 2.0})
    assert a["action"] == "CLOSE" and "given back" in a["reasons"][0]
    soon = [{"currency": "USD", "title": "CPI", "time": (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()}]
    a = PW.assess({**POS, "current_price": 2655.0}, REP, None, soon, {})
    assert a["action"] == "TIGHTEN" and a["news"]


def test_choch_against_and_no_stop():
    st = {"last_break": {"type": "CHoCH", "dir": -1, "ago": 2, "level": 2648.0}}
    rep = {**REP, "bias": "Bearish", "confidence": 65}
    a = PW.assess({**POS, "current_price": 2645.0}, rep, st, [], {})
    assert a["action"] == "TIGHTEN" and a["against"] >= 2          # -0.5R: tighten first
    a = PW.assess({**POS, "current_price": 2643.0}, rep, st, [], {})
    assert a["action"] == "CLOSE"                                   # -0.7R with two signals against: get out
    a = PW.assess({**POS, "stop_loss": None, "current_price": 2640.0}, REP, None, [], {})
    assert a["action"] == "CLOSE" and "uncapped" in a["reasons"][0]


def test_message_is_readable():
    a = PW.assess({**POS, "current_price": 2661.0}, REP, None, [], {})
    m = PW.message({**POS, "current_price": 2661.0}, a)
    assert "<b>POSITION · XAUUSD BUY 0.01</b>" in m and "breakeven" in m.lower()


def test_quiet_hours_and_priority(tmp_path, monkeypatch):
    n = {"quiet": True, "quiet_start": "22:00", "quiet_end": "07:00"}
    at = datetime(2026, 12, 1, 23, 30).astimezone()
    assert notify.in_quiet_hours(n, at) and not notify.in_quiet_hours(n, at.replace(hour=12))
    assert not notify.in_quiet_hours({**n, "quiet": False}, at)
    from src.store.db import get_connection, kv_set
    conn = get_connection(tmp_path / "q.db")
    kv_set(conn, "notify_mute", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    assert not notify.allowed(conn) and notify.allowed(conn, "critical")


def test_telegram_commands(monkeypatch):
    sent = []
    monkeypatch.setattr(TB, "reply", lambda html, photos=None: sent.append(html))
    TB.handle("/help")
    assert "/positions" in sent[-1]
    TB.handle("/positions")
    assert sent[-1]
    TB.handle("/focus")
    assert "1% better" in sent[-1]
    monkeypatch.setattr("src.analyst.llm.available", lambda: False)
    TB.handle("should I hold my gold?")
    assert sent[-1]


def test_poller_ignores_strangers(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    handled, calls = [], {"n": 0}

    def api(method, params=None, timeout=35):
        if method == "getUpdates":
            calls["n"] += 1
            if calls["n"] > 1:
                raise SystemExit   # stop the loop after one batch
            return {"result": [{"update_id": 1, "message": {"chat": {"id": 999}, "text": "hack"}},
                               {"update_id": 2, "message": {"chat": {"id": 42}, "text": "/help"}}]}
        return {}
    monkeypatch.setattr(TB, "_api", api)
    monkeypatch.setattr(TB, "handle", lambda t: handled.append(t))
    try:
        TB.poll_forever()
    except SystemExit:
        pass
    assert handled == ["/help"]


def _svc(tmp_path, monkeypatch, sent):
    from src.analyst import service as S
    from src.store.db import get_connection
    svc = S.KoraService.__new__(S.KoraService)
    svc.conn = get_connection(tmp_path / "svc.db")
    monkeypatch.setattr(svc, "control", lambda: {"state": "RUNNING"}, raising=False)
    monkeypatch.setattr(notify, "channels", lambda: ["telegram"])
    monkeypatch.setattr(notify, "in_quiet_hours", lambda n, now=None: False)
    monkeypatch.setattr(notify, "send", lambda text, title="", html=None, photo=None: sent.append(html or text) or True)
    return svc


def test_focused_mode_sends_one_setup_per_scan_and_no_repeats(tmp_path, monkeypatch):
    from src.analyst import playbook as PB
    from src.analyst.config import get_settings
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    st = get_settings(svc.conn)
    st["notify"]["snapshots"] = False
    mk = lambda code, conf, rating: ({"code": code, "digits": 2, "bias": "Bullish", "regime": {"primary": "Trending"}, "alignment": "3/4", "atr": 5},   # noqa: E731
                                     {"setup": "pb", "setup_name": "Pullback", "direction": "long", "grade": "A", "confidence": conf, "rating": rating,
                                      "timeframe": "H1", "entry": 100.0, "entry_type": "limit", "stop": 99.0, "tp1": 102.0, "tp2": 103.0, "rr1": 2.0,
                                      "rr2": 3.0, "confluence": ["x"], "against": [], "invalidation": "y", "calibration": {"note": ""}})
    for _ in range(2):   # two scans in a row
        svc._pending_alerts = []
        for code, conf, rating in (("XAUUSD", 75, 8.0), ("XAGUSD", 72, 7.5), ("V75", 80, 7.0)):
            r, c = mk(code, conf, rating)
            r["candidates"] = [c]
            c["decision"] = {"status": "ELIGIBLE_FOR_REVIEW", "actionable": True}   # approved + every gate passed
            svc.maybe_alert(r, c, st)
        svc.flush_setup_alerts(st)
    assert len(sent) == 2                                     # one per scan...
    assert "XAUUSD" in sent[0] and "Also forming" in sent[0]  # ...the best one, others summarised
    assert "XAUUSD" not in sent[1].split("\n")[0]              # second scan: XAUUSD is cooling down, next best goes


def test_playbook_live_without_an_eligible_decision_never_alerts(tmp_path, monkeypatch):
    from src.analyst import playbook as PB
    from src.analyst.config import get_settings
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    st = get_settings(svc.conn)
    st["notify"]["snapshots"] = False
    r = {"code": "XAUUSD", "digits": 2, "bias": "Bullish", "regime": {"primary": "Trending"}, "alignment": "3/4", "atr": 5}
    for dec in (None, {"status": "WATCH", "actionable": False, "reasons": [{"code": "SCOPE_NOT_APPROVED"}]},
                {"status": "NOT_ELIGIBLE", "actionable": False, "reasons": [{"code": "DATA_STALE_QUOTE"}]}):
        c = {"setup": "pb", "setup_name": "Pullback", "direction": "long", "grade": "A", "confidence": 90, "rating": 9,
             "timeframe": "H1", "entry": 100.0, "entry_type": "limit", "stop": 99.0, "tp1": 102.0, "tp2": 103.0, "rr1": 2.0,
             "rr2": 3.0, "confluence": ["x"], "against": [], "invalidation": "y", "calibration": {"note": ""}}
        if dec:
            c["decision"] = dec
        r["candidates"] = [c]
        PB.set_status(svc.conn, "pb", "XAUUSD", "live", by="you")
        svc._pending_alerts = []
        svc.maybe_alert(r, c, st)
        svc.flush_setup_alerts(st)
    assert sent == []


def test_position_watch_messages_on_change_only(tmp_path, monkeypatch):
    from src.store.db import kv_set
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    kv_set(svc.conn, "positions", [{**POS, "current_price": 2661.0}])
    for _ in range(5):          # five minutes, same state
        svc.watch_positions()
    assert len(sent) == 2 and "Watching your" in sent[0] and "breakeven" in sent[1].lower()
    kv_set(svc.conn, "positions", [{**POS, "current_price": 2651.0}])   # gave most of it back
    svc.watch_positions()
    assert len(sent) == 3


def test_claude_status_needs_sdk_and_explains_errors(monkeypatch):
    from src.analyst import llm
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(llm, "sdk_installed", lambda: False)
    assert not llm.available()
    ok, msg = llm.ping()
    assert not ok and "pip install anthropic" in msg
    monkeypatch.setattr(llm, "sdk_installed", lambda: True)
    assert llm.available()
    class AuthenticationError(Exception):
        pass
    assert "rejected" in llm.explain(AuthenticationError("invalid x-api-key"))
    assert "credit" in llm.explain(Exception("Your credit balance is too low"))


def test_training_setups_never_alert(tmp_path, monkeypatch):
    from src.analyst.config import get_settings
    sent = []
    svc = _svc(tmp_path, monkeypatch, sent)
    st = get_settings(svc.conn)
    st["notify"]["snapshots"] = False
    c = {"setup": "breakout_retest", "setup_name": "Breakout & retest", "direction": "long", "grade": "A", "confidence": 80, "rating": 8,
         "timeframe": "H1", "entry": 100.0, "entry_type": "limit", "stop": 99.0, "tp1": 102.0, "tp2": 103.0, "rr1": 2.0, "rr2": 3.0,
         "confluence": ["x"], "against": [], "invalidation": "y", "calibration": {"note": ""}}
    r = {"code": "V75", "digits": 2, "bias": "Bullish", "regime": {"primary": "Trending"}, "alignment": "3/4", "atr": 5, "candidates": [c]}
    svc._pending_alerts = []
    svc.maybe_alert(r, c, st)          # unproven Kora setup -> training by default
    svc.flush_setup_alerts(st)
    assert sent == []
