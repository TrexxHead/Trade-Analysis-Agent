"""K12-b: Claude calls are logged and capped per day and month; over a cap Kora falls back, never errors."""
from types import SimpleNamespace

import pytest

from src.analyst import llm
from src.store.db import get_connection, kv_set


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    monkeypatch.setattr("src.store.db.kora_connection", lambda *a, **k: get_connection(p))
    conn = get_connection(p)
    return conn


def _fake_client(calls):
    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model=kw["model"], usage=SimpleNamespace(input_tokens=900, output_tokens=100),
                               content=[SimpleNamespace(type="text", text="ok")])
    return SimpleNamespace(messages=SimpleNamespace(create=create))


def test_usage_is_logged_and_the_cap_falls_back(db, monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "_client", lambda: _fake_client(calls))
    kv_set(db, "settings", {"llm_budget": {"daily_tokens": 2500, "monthly_tokens": 10 ** 6, "daily_calls": 100}})
    for _ in range(3):
        assert llm._create(model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": "hi"}]) == "ok"
    u = llm.usage(db)
    assert u["today"]["calls"] == 3 and u["today"]["tokens"] == 3000
    with pytest.raises(llm.BudgetExceeded):
        llm._create(model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": "hi"}])
    assert len(calls) == 3                                     # the 4th never reached the API
    assert llm.usage(db)["today"]["refused"] == 1
    # every caller degrades instead of failing
    assert llm._ask("s", "q") is None
    msg = llm.chat({}, [{"role": "user", "text": "hello"}])
    assert "allowance" in msg and "rule-based" in msg
    st = llm.status()["usage"]
    assert st["budget"]["daily_tokens"] == 2500 and st["today"]["tokens"] == 3000
