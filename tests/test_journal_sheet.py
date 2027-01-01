"""Journal sheet: auto-filled execution + what the trader fills in."""
import io
import json

from src.analyst import journal as JR
from src.store.db import get_connection, kv_get, upsert_trades

TRADE = {"id": "mt:555", "source": "mt5", "account_id": "62168356", "symbol": "XAUUSD", "direction": "buy", "volume": 0.02,
         "open_time": "2026-12-01T13:05:00+00:00", "close_time": "2026-12-01T14:20:00+00:00",
         "open_price": 2650.0, "close_price": 2670.0, "pnl": 40.0, "balance_after": 1040.0}


def test_stops_and_targets_are_remembered_and_used(tmp_path):
    conn = get_connection(tmp_path / "j.db")
    pos = {"id": "555", "open_price": 2650.0, "volume": 0.02, "stop_loss": 2640.0, "take_profit": 2680.0, "risk_amount": 20.0}
    JR.record_open_positions(conn, [pos], 1000.0)
    JR.record_open_positions(conn, [{**pos, "stop_loss": 2650.0}], 1000.0)     # trailed to breakeven
    plans = kv_get(conn, JR.PLANS_KEY)
    assert plans["555"]["sl0"] == 2640.0 and plans["555"]["sl"] == 2650.0 and plans["555"]["sl_moves"] == 1
    x = JR.execution(TRADE, plans)
    assert x["sl"] == 2640.0 and x["tp"] == 2680.0 and abs(x["rr"] - 3.0) < 1e-9
    assert abs(x["r"] - 2.0) < 1e-9 and abs(x["risk_pct"] - 2.0) < 1e-9 and abs(x["pnl_pct"] - 4.0) < 1e-9
    assert x["session"] == "NY open" and x["result"] == "Win" and x["direction"] == "BUY" and x["sl_moves"] == 1


def test_clean_validates_inputs():
    d = JR.clean({"confidence": "14", "setup_valid": "yes", "followed_rules": "no", "impulses": ["fear", "boredom"],
                  "bias": "sideways", "timeframe": "M15", "lesson": "  wait for the close  ", "hack": "x"})
    assert d == {"confidence": 10, "setup_valid": True, "followed_rules": False, "impulses": ["fear"], "bias": None,
                 "timeframe": "M15", "lesson": "wait for the close"}


def _client(tmp_path, monkeypatch):
    from src.dashboard import app as A
    db = tmp_path / "a.db"
    monkeypatch.setattr(A, "_conn", lambda: get_connection(db))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    monkeypatch.setattr(A, "SHOTS", tmp_path / "shots")
    upsert_trades(get_connection(db), [TRADE])
    return A.app.test_client(), db


def test_save_sheet_and_lesson_goes_to_memory(tmp_path, monkeypatch):
    c, db = _client(tmp_path, monkeypatch)
    r = c.post("/api/annotate", json={"trade_id": "mt:555", "setup": "Trend pullback", "emotion": "calm", "notes": "clean",
                                      "details": {"bias": "bullish", "confidence": 8, "setup_valid": "yes", "followed_rules": "yes",
                                                  "impulses": [], "lesson": "Patience at the level pays", "mistake": "", "improvement": "Scale out at 2R"}})
    assert r.get_json()["ok"]
    conn = get_connection(db)
    from src.store.db import get_trade
    t = get_trade(conn, "mt:555")
    d = json.loads(t["details"])
    assert d["confidence"] == 8 and d["followed_rules"] is True and t["setup"] == "Trend pullback"
    assert JR.completeness(t) == 1.0
    assert any("Patience" in m["text"] for m in kv_get(conn, "kora_memory"))
    page = c.get("/journal").get_data(as_text=True)
    assert "Confidence 8/10" in page and "Rules followed" in page and "Scale out at 2R" in page and "Trade psychology" in page


def test_screenshot_upload(tmp_path, monkeypatch):
    c, db = _client(tmp_path, monkeypatch)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    r = c.post("/api/journal/shot", data={"trade_id": "mt:555", "file": (io.BytesIO(png), "s.png")}, content_type="multipart/form-data")
    j = r.get_json()
    assert j["ok"] and j["url"].endswith(".png")
    assert c.get(j["url"]).data == png
    bad = c.post("/api/journal/shot", data={"trade_id": "mt:555", "file": (io.BytesIO(b"<script>"), "x.png")}, content_type="multipart/form-data")
    assert bad.status_code == 400
    assert c.get("/journal/shot/..%2Fetc%2Fpasswd").status_code == 404


def test_card_shows_stop_moves_and_kora_at_entry(tmp_path, monkeypatch):
    c, db = _client(tmp_path, monkeypatch)
    conn = get_connection(db)
    from src.store.db import kv_set, save_analysis
    kv_set(conn, JR.PLANS_KEY, {"555": {"sl0": 2640.0, "tp0": 2680.0, "risk0": 20.0, "sl": 2650.0, "sl_moves": 2}})
    rep = {"code": "XAUUSD", "bias": "Bearish", "confidence": 66, "exec_tf": "H1", "regime": {"primary": "Trending"},
           "candidates": [{"direction": "long", "setup_name": "Trend pullback", "timeframe": "M15", "confidence": 71, "levels_text": "x"}]}
    save_analysis(conn, "XAUUSD", "c1", rep)
    conn.execute("UPDATE analyses SET created_at = ?", ("2026-12-01T12:00:00+00:00",))
    conn.commit()
    c.post("/api/annotate", json={"trade_id": "mt:555", "details": {"bias": "bullish"}})
    page = c.get("/journal").get_data(as_text=True)
    assert "Stop moved" in page and "2×" in page
    assert "Kora at entry" in page and "≠ your bullish" in page
    assert "Trend pullback long · M15 · score 71" in page
