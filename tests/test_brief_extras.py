"""Spread at entry time, 'if price does X by Y', where today's moves came from, and one-tap follow-through."""
from datetime import datetime, timedelta, timezone

from src.analyst import briefing, follow as FW, spreads as SP
from src.store.db import kora_connection, kv_get, kv_set, save_analysis, upsert_quotes


def _conn(tmp_path):
    conn = kora_connection(tmp_path / "t.db")
    kv_set(conn, "settings", {"watchlist": ["XAUUSD", "BOOM1000"], "brief": {"times": ["07:00", "13:00"]},
                              "evening": {"enabled": True, "time": "20:00"}})
    return conn


# ---- spread at entry time
def test_spread_now_vs_usual_at_the_hour_and_warning(tmp_path):
    conn = _conn(tmp_path)
    for k in range(5):
        SP.record(conn, {"XAUUSD": {"bid": 2000.0, "ask": 2000.2}}, datetime(2026, 12, 16, 14, tzinfo=timezone.utc), force=True)
    upsert_quotes(conn, {"XAUUSD": {"bid": 2000.0, "ask": 2000.6, "price": 2000.3}})
    c = {"entry": 2000.0, "stop": 1995.0, "direction": "long"}
    s = SP.line(conn, "XAUUSD", c, 14, 2)
    assert "0.60 now" in s and "usually 0.20 at 14:00 UTC" in s and "12% of the stop" in s and s.startswith("⚠")
    ok = SP.line(conn, "XAUUSD", {**c, "stop": 1980.0}, 14, 2)
    assert not ok.startswith("⚠") and "3% of the stop" in ok
    assert SP.typical(conn, "XAUUSD", 14) == 0.2 or abs(SP.typical(conn, "XAUUSD", 14) - 0.2) < 1e-9


# ---- if price does X by Y
def _rep(bias="Bullish", cands=None):
    return {"code": "XAUUSD", "digits": 2, "price": 2003.0, "bias": bias, "exec_tf": "H1", "candidates": cands or [],
            "key_levels": [{"price": 2010.0, "kind": "resistance", "tf": "H4", "distance_atr": 0.7},
                           {"price": 1995.0, "kind": "support", "tf": "H4", "distance_atr": -0.8},
                           {"price": 1985.0, "kind": "support", "tf": "D1", "distance_atr": -1.8}]}


def test_if_then_lines():
    up = briefing.if_then(_rep("Bullish"), "13:00")
    assert "dips into 1,995.00 (H4 support, 0.8 ATR)" in up and "by 13:00 → pullback BUY toward 2,010.00" in up
    assert "flips the idea to a sell toward 1,985.00" in up
    dn = briefing.if_then(_rep("Bearish"), "13:00")
    assert "rallies into 2,010.00" in dn and "rally SELL" in dn
    rng = briefing.if_then(_rep("Neutral"), "13:00")
    assert "range 1,995.00–2,010.00" in rng
    forming = briefing.if_then(_rep("Bullish", [{"confidence": 50, "entry": 1996.0, "stop": 1990.0, "setup_name": "Trend pullback",
                                                 "direction": "long", "trigger": "An H1 bullish close"}]), "13:00")
    assert "reaches 1,996.00 and an H1 bullish close by 13:00" in forming and "kills it" in forming


def test_next_brief_skips_rest_day(tmp_path):
    conn = _conn(tmp_path)
    wed = datetime(2026, 12, 16, 8, 0).astimezone()
    assert briefing.next_brief_at(conn, wed).hour == 13
    sat_night = datetime(2026, 12, 19, 21, 0).astimezone()
    nxt = briefing.next_brief_at(conn, sat_night)
    assert nxt.weekday() == 0 and nxt.hour == 7                      # Sunday off -> Monday morning
    assert briefing._by_label(nxt, sat_night) == "Mon 07:00"


# ---- where today's moves came from
def test_moves_lines(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    kv_set(conn, "heartbeat", {"source": "deriv"})
    day = datetime(2026, 12, 16, tzinfo=timezone.utc)

    def bars(code, closes, big_at=None):
        out, prev = [], closes[0]
        for h, c in enumerate(closes):
            t = day + timedelta(hours=h)
            rng = 30 if h == big_at else 2
            out.append({"time": t.isoformat(), "open": prev, "high": max(prev, c) + rng / 2, "low": min(prev, c) - rng / 2, "close": c})
            prev = c
        return out
    gold = [2000.0] * 13 + [2010.0, 2020.0, 2025.0] + [2025.0] * 4      # the move comes in New York
    data = {"XAUUSD": bars("XAUUSD", gold, big_at=13), "USDIDX": bars("USDIDX", [100.0] * 13 + [99.6] * 7),
            "BOOM1000": bars("BOOM1000", [9000.0 + h for h in range(20)], big_at=5)}
    from src.store import candles as CS
    monkeypatch.setattr(CS, "load", lambda src, code, tf, n=None, path=None: data.get(code, []))
    kv_set(conn, "calendar", [{"time": (day + timedelta(hours=13, minutes=30)).isoformat(), "currency": "USD",
                               "title": "CPI m/m", "impact": "High"}])
    lines = briefing.moves_lines(conn, ["XAUUSD", "BOOM1000"], datetime(2026, 12, 16, 20, tzinfo=timezone.utc))
    g = next(x for x in lines if "XAUUSD" in x)
    assert "+1.25%" in g and "New York did the work (+1.25%)" in g and "USD CPI m/m" in g and "dollar basket -0.40%" in g
    b = next(x for x in lines if "BOOM1000" in x)
    assert "spike hour" in b and "no news drivers" in b


# ---- one-tap follow-through
def test_follow_record_respond_automatch_resolve_and_stats(tmp_path):
    conn = _conn(tmp_path)
    at = datetime(2026, 12, 16, 7, 0, tzinfo=timezone.utc)
    rows = FW.record(conn, "morning", [
        {"code": "XAUUSD", "direction": "long", "entry": 2000.0, "stop": 1990.0, "tp1": 2020.0, "entry_type": "limit", "account": "live"},
        {"code": "BOOM1000", "direction": "long", "entry": 9000.0, "stop": 8990.0, "tp1": 9020.0, "entry_type": "limit", "account": "demo"},
        {"code": "XAUUSD", "direction": "short", "entry": 2050.0, "stop": 2060.0, "tp1": 2030.0, "entry_type": "limit", "account": "live"},
    ], at)
    assert len({r["id"] for r in rows}) == 3
    kb = FW.keyboard(rows)
    assert len(kb["inline_keyboard"]) == 3 and all(len(b["callback_data"]) <= 64 for row in kb["inline_keyboard"] for b in row)
    assert FW.respond(conn, rows[2]["id"], "s")["response"] == "skip"
    trades = [{"symbol": "XAUUSD", "direction": "buy", "open_time": (at + timedelta(hours=2)).isoformat(), "open_price": 2001.0,
               "account_id": "1", "close_time": (at + timedelta(hours=5)).isoformat(), "pnl": 10.0, "id": "t1"}]
    assert FW.auto_match(conn, trades, []) == 1
    got = FW.by_id(conn, rows[0]["id"])
    assert got["response"] == "live" and got["auto"]

    def h1(prices):
        return [{"time": (at + timedelta(hours=h + 1)).isoformat(), "open": p, "high": p + 1, "low": p - 1, "close": p}
                for h, p in enumerate(prices)]
    FW.resolve(conn, {"XAUUSD": {"H1": h1([2003, 2000, 2010, 2025])}, "BOOM1000": {"H1": h1([9001, 9000, 8985])}})
    st = FW.stats(conn)
    assert st["took_live"] == 1 and st["skipped"] == 1 and st["unanswered"] == 1
    assert FW.by_id(conn, rows[0]["id"])["status"] == "won" and FW.by_id(conn, rows[1]["id"])["status"] == "lost"
    assert "you took 1 on live" in FW.summary(st)
    marked = FW.mark_keyboard(kb, rows[0]["id"], "live")
    assert "took it on live" in marked["inline_keyboard"][0][0]["text"] and len(marked["inline_keyboard"][1]) == 3


def test_telegram_button_tap_logs_it(tmp_path, monkeypatch):
    from src.analyst import telegram_bot as TB
    conn = _conn(tmp_path)
    rows = FW.record(conn, "morning", [{"code": "XAUUSD", "direction": "long", "entry": 2000.0, "stop": 1990.0, "tp1": 2020.0}])
    monkeypatch.setattr(TB, "_conn", lambda: conn)
    calls = []
    monkeypatch.setattr(TB, "_api", lambda m, p=None, timeout=35: calls.append((m, p)) or {})
    TB.handle_callback({"id": "q1", "data": f"f:{rows[0]['id']}:d",
                        "message": {"message_id": 5, "chat": {"id": 1}, "reply_markup": FW.keyboard(rows)}})
    assert FW.by_id(conn, rows[0]["id"])["response"] == "demo"
    assert [m for m, _ in calls] == ["editMessageReplyMarkup", "answerCallbackQuery"]
    assert "took it on demo" in calls[1][1]["text"]


def test_send_records_suggestions_and_attaches_buttons(tmp_path, monkeypatch):
    from src.analyst import notify, playbook as PB
    conn = _conn(tmp_path)
    PB.set_status(conn, "trend_pullback", "XAUUSD", "live")
    cand = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "confidence": 72, "grade": "A", "rating": 7.2,
            "entry_type": "limit", "entry": 2000.0, "stop": 1990.0, "tp1": 2020.0, "tp2": 2030.0, "rr1": 2.0, "rr2": 3.0,
            "timeframe": "H1", "confluence": ["a", "b"], "against": [], "fit": "full",
            "sizing": {"lots": 0.01, "risk_usd": 10.0, "risk_pct": 1.0, "reward_usd": 20.0, "tradable": True},
            "decision": {"status": "ELIGIBLE_FOR_REVIEW", "actionable": True, "reasons": [], "blockers": []}}
    save_analysis(conn, "XAUUSD", "c", {**_rep("Bullish", [cand]), "confidence": 70, "opportunity": 60,
                                        "regime": {"primary": "Trending"}, "fundamentals": {}})
    sent, buttons = [], []
    monkeypatch.setattr(notify, "channels", lambda: ["telegram"])
    monkeypatch.setattr(notify, "send", lambda text, **k: sent.append(text) or True)
    monkeypatch.setattr(notify, "send_buttons", lambda text, kb: buttons.append(kb) or True)
    ok, text = briefing.send(conn, "morning", datetime(2026, 12, 16, 7, 5).astimezone())
    assert ok and "Tap live / demo / skip" in text and "Spread" in text
    assert len(kv_get(conn, FW.KEY)) == 1 and buttons and "XAUUSD BUY" in buttons[0]["inline_keyboard"][0][0]["text"]


def test_review_separates_decision_process_and_outcome():
    from src.analyst import coach
    t = {"symbol": "XAUUSD", "direction": "buy", "pnl": -1.0, "risk_amount": 1.0, "stop_loss": 99, "take_profit": 102,
         "open_time": "2026-12-15T14:00:00+00:00", "close_time": "2026-12-15T15:00:00+00:00",
         "notes": "H1 trend pullback into demand zone after a retest, stop under the swing, target 2R at the prior high"}
    rv = coach.review(t, None, None, [], align="aligned")
    ax = coach.separate(rv, t)
    assert ax["decision"]["verdict"] == "sound" and ax["outcome"]["result"] == "loss"
    assert ax["process"]["followed"] == ax["process"]["of"] == 4
    assert "not a mistake" in ax["note"]
    lucky = dict(t, pnl=2.0, notes="fomo, just went for it")
    ax2 = coach.separate(coach.review(lucky, None, None, [], align="against"), lucky)
    assert ax2["decision"]["verdict"] == "questionable" and "dangerous" in ax2["note"]
    assert any(c["label"].startswith("No impulse") and c["ok"] is False for c in ax2["process"]["checks"])


def test_weekly_adherence_is_factual_and_never_pushes_recovery(tmp_path):
    from src.analyst import coach
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "w.db")
    ts = [{"symbol": "XAUUSD", "direction": "buy", "pnl": -1, "notes": "", "open_time": "2026-12-15T14:00:00+00:00"},
          {"symbol": "XAUUSD", "direction": "sell", "pnl": 1, "stop_loss": 1, "notes": "trend break retest, stop above, target 2R",
           "open_time": "2026-12-16T14:00:00+00:00"}]
    out = " ".join(coach.weekly_adherence(conn, ts, "2026-12-14"))
    assert "Process followed" in out and "Most common gap" in out and "Nothing to make back" in out
    assert "recover" not in out.lower() and "size up" not in out.lower()
