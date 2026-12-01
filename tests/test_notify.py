"""Telegram alerts: bold formatting and chart snapshots."""
from src.analyst import notify, snapshot

REP = {"code": "XAUUSD", "digits": 2, "price": 2650.0, "atr": 5.0, "bias": "Bullish", "day_change_pct": 0.4,
       "regime": {"primary": "Trending"}, "alignment": "3/4", "exec_tf": "H1",
       "key_levels": [{"price": 2640.0, "kind": "support", "tf": "H1", "distance_atr": -2}]}
CAND = {"direction": "long", "grade": "A", "confidence": 78, "setup_name": "Pullback <EMA>", "timeframe": "H1",
        "entry": 2648.0, "entry_type": "limit", "stop": 2641.0, "tp1": 2660.0, "tp2": 2670.0, "rr1": 1.7, "rr2": 3.1,
        "rating": 8.2, "confluence": ["Trend up", "Held support"], "against": [], "invalidation": "Close below 2641",
        "calibration": {"note": "ok"}, "sizing": {"lots": 0.02, "risk_usd": 1.4, "risk_pct": 1.0}}
CANDLES = [{"time": str(i), "open": 2640 + i * 0.2, "high": 2642 + i * 0.2, "low": 2638 + i * 0.2, "close": 2641 + i * 0.2}
           for i in range(60)]


def test_setup_html_bolds_key_numbers_and_escapes():
    h = notify.setup_message_html(REP, CAND)
    assert "<b>XAUUSD BUY</b>" in h and "<b>2,648.00</b>" in h and "<b>2,641.00</b>" in h and "<b>78%</b>" in h
    assert "&lt;EMA&gt;" in h and "<EMA>" not in h


def test_text_to_html_headers_and_levels():
    h = notify.text_to_html("KORA · Morning brief\n\nTODAY'S FOCUS\n1. XAUUSD 2,650 — Bullish\n  Entry 2,648.00 (limit) · SL 2,641.00\nPROVEN EDGES (research)\na < b")
    assert "<b>TODAY'S FOCUS</b>" in h and "1. <b>XAUUSD</b>" in h and "Entry <b>2,648.00</b>" in h
    assert "<b>PROVEN EDGES (research)</b>" in h and "a &lt; b" in h


def test_snapshot_renders_png():
    png = snapshot.render(REP, CAND, CANDLES, "H1")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    assert snapshot.render(REP, None, CANDLES)[:4] == b"\x89PNG"


def test_send_uses_photo_and_html(monkeypatch):
    calls = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    for k in ("KORA_WEBHOOK_URL", "NTFY_TOPIC", "SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(notify, "_tg", lambda m, f, photo=None: calls.append((m, f, photo)))
    assert notify.send("plain", html="<b>bold</b>", photo=lambda: b"PNG")
    assert calls == [("sendPhoto", {"chat_id": "1", "caption": "<b>bold</b>", "parse_mode": "HTML"}, b"PNG")]


def test_long_message_sends_photo_then_text(monkeypatch):
    calls = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(notify, "_tg", lambda m, f, photo=None: calls.append(m))
    notify._telegram("p", "<b>Title</b>\n" + "line\n" * 400, b"PNG")
    assert calls[0] == "sendPhoto" and calls[1:] == ["sendMessage"]


def test_html_failure_falls_back_to_plain(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")

    def tg(m, f, photo=None):
        if "parse_mode" in f:
            raise RuntimeError("Bad Request: can't parse entities")
        sent.append(f["text"])
    monkeypatch.setattr(notify, "_tg", tg)
    assert notify.send("plain text", html="<b>broken")
    assert sent == ["plain text\n"]
