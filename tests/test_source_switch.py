"""Kora switches to MT5 as soon as it's available, and falls back to Deriv when MT5 goes away."""
import asyncio
from datetime import timedelta

from src.store.db import get_connection, kv_get


class Fake:
    def __init__(self, name):
        self.name, self.started, self.closed = name, False, False

    async def start(self):
        self.started = True

    async def close(self):
        self.closed = True


def _svc(tmp_path, monkeypatch, source):
    from src.analyst import service as S
    svc = S.KoraService.__new__(S.KoraService)
    svc.conn, svc.source, svc._mt5_down_since, svc.all_instruments = get_connection(tmp_path / "s.db"), source, None, []
    monkeypatch.setattr(svc, "sync_history", lambda days=30: None, raising=False)
    monkeypatch.delenv("KORA_DATA_SOURCE", raising=False)
    import src.live.sources as L
    monkeypatch.setattr(L, "MT5Source", lambda inst: Fake("mt5"))
    monkeypatch.setattr(L, "DerivSource", lambda inst: Fake("deriv"))
    return svc, S


def test_switches_to_mt5_when_it_opens(tmp_path, monkeypatch):
    from src.ingest import mt5_local
    deriv = Fake("deriv")
    svc, S = _svc(tmp_path, monkeypatch, deriv)
    monkeypatch.setattr(mt5_local, "available", lambda: True)
    monkeypatch.setattr(mt5_local, "health", lambda: {"terminal": False, "broker": False, "error": "MT5 not running"})
    asyncio.run(svc.maybe_switch_source())
    assert svc.source.name == "deriv" and kv_get(svc.conn, "mt5_probe")["error"] == "MT5 not running"
    monkeypatch.setattr(mt5_local, "health", lambda: {"terminal": True, "broker": True})
    asyncio.run(svc.maybe_switch_source())
    assert svc.source.name == "mt5" and svc.source.started and deriv.closed


def test_falls_back_to_deriv_after_two_minutes_down(tmp_path, monkeypatch):
    from src.ingest import mt5_local
    svc, S = _svc(tmp_path, monkeypatch, Fake("mt5"))
    monkeypatch.setattr(mt5_local, "available", lambda: True)
    svc._mt5_down_since = S.now() - timedelta(seconds=30)
    asyncio.run(svc.maybe_switch_source())
    assert svc.source.name == "mt5"                          # a short blip: stay
    svc._mt5_down_since = S.now() - timedelta(minutes=3)
    asyncio.run(svc.maybe_switch_source())
    assert svc.source.name == "deriv"


def test_explicit_source_is_respected(tmp_path, monkeypatch):
    from src.ingest import mt5_local
    svc, S = _svc(tmp_path, monkeypatch, Fake("deriv"))
    monkeypatch.setenv("KORA_DATA_SOURCE", "deriv")
    monkeypatch.setattr(mt5_local, "available", lambda: True)
    monkeypatch.setattr(mt5_local, "health", lambda: {"terminal": True})
    asyncio.run(svc.maybe_switch_source())
    assert svc.source.name == "deriv"


def test_bad_mt5_path_gives_a_clear_message(tmp_path, monkeypatch):
    import sys
    import types
    from src.ingest import mt5_local
    fake = types.ModuleType("MetaTrader5")
    fake.initialize = lambda **k: True
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    monkeypatch.setattr(mt5_local, "_mt5", None)
    real = tmp_path / "Deriv MT5" / "terminal64.exe"
    real.parent.mkdir()
    real.write_text("x")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("MT5_PATH", r'"C:\Program Files\MetaTrader 5\terminal64.exe"')
    try:
        mt5_local.connect()
        assert False, "should have raised"
    except RuntimeError as e:
        msg = str(e)
    assert "doesn't exist" in msg and str(real) in msg
    monkeypatch.setenv("MT5_PATH", f'"{real}"')      # quotes in .env are fine
    assert mt5_local.connect() is fake


def test_env_edit_applies_without_restart(tmp_path, monkeypatch):
    from src.ingest import mt5_local
    env = tmp_path / ".env"
    env.write_text('MT5_PATH="C:\\\\new\\\\terminal64.exe"\n')
    monkeypatch.setattr(mt5_local, "ENV_FILE", str(env))
    monkeypatch.setenv("MT5_PATH", r"C:\old\terminal64.exe")       # stale value from startup / Windows env
    monkeypatch.delenv("KORA_MT5_PATH_LOCKED", raising=False)
    mt5_local.refresh_env()
    import os
    assert os.environ["MT5_PATH"] == r"C:\new\terminal64.exe"
    monkeypatch.setenv("KORA_MT5_PATH_LOCKED", "1")
    monkeypatch.setenv("MT5_PATH", r"C:\demo\terminal64.exe")
    mt5_local.refresh_env()
    assert os.environ["MT5_PATH"] == r"C:\demo\terminal64.exe"    # the demo reader keeps its own path
