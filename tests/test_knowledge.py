"""Kora can draw on the whole platform, and reads lower timeframes on request."""
from src.analyst import knowledge, ltf


def test_codes_and_ltf_intent():
    assert knowledge.mentioned_codes("what's gold doing on the M5?") == ["XAUUSD"]
    assert knowledge.mentioned_codes("V75 and XAGUSD") == ["XAGUSD", "V75"] or set(knowledge.mentioned_codes("V75 and XAGUSD")) == {"XAGUSD", "V75"}
    assert knowledge.wants_ltf("check the lower timeframes") and knowledge.wants_ltf("what does M1 say") and not knowledge.wants_ltf("brief please")


def test_ltf_read_and_text(monkeypatch):
    import math
    c = [{"time": f"2026-12-04T{(i // 60) % 24:02d}:{i % 60:02d}:00+00:00", "open": 100 + math.sin(i / 9) * 2 + i * 0.02,
          "high": 101 + math.sin(i / 9) * 2 + i * 0.02, "low": 99 + math.sin(i / 9) * 2 + i * 0.02, "close": 100.3 + math.sin(i / 9) * 2 + i * 0.02}
         for i in range(300)]
    monkeypatch.setattr(ltf, "_candles", lambda code, tf, n=300: c)
    r = ltf.read("XAUUSD")
    assert [x["tf"] for x in r["reads"]] == ["M15", "M5", "M1"] and r["verdict"]
    t = ltf.text("XAUUSD")
    assert "M5:" in t and "RSI" in t


def test_platform_context_covers_everything(tmp_path, monkeypatch):
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "k.db")
    monkeypatch.setattr(ltf, "read", lambda code: {"code": code, "reads": [], "verdict": "x"})
    ctx = knowledge.platform(conn, "how's gold on the 5 min?")
    for k in ("settings", "playbook", "your_strategies_now", "journal_recent", "lower_timeframes"):
        assert k in ctx, k
    assert "XAUUSD" in ctx["lower_timeframes"]
