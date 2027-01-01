"""Builder refinements (late entry, chop, cooldown) and the ATG V75 strategy correction."""
from src.analyst import rules as R
from src.analyst import strategy_fixes as F
from src.store.db import get_connection, kv_get, kv_set

META = {"code": "V75", "digits": 2}


def _candles(closes):
    return [{"time": f"2026-12-01T{i // 12:02d}:{(i % 12) * 5:02d}:00+00:00", "open": c, "high": c + 0.6, "low": c - 0.6, "close": c}
            for i, c in enumerate(closes)]


def test_atg_rules_fire_only_when_both_crosses_line_up():
    closes = [100 - i * 0.05 for i in range(150)] + [92.5 + i * 0.4 for i in range(40)]
    p = R.norm({**F.ATG_PARAMS, "max_ext": None, "chop": None, "cooldown": 0})
    ctx = R.Ctx(_candles(closes))
    sigs = R.signals(ctx, p, META)
    assert sigs and sigs[0]["direction"] == "long"
    i = sigs[0]["i"]
    ema, macd = ctx.val(F.EMA60, i), ctx.val(F.MACD, i)
    assert closes[i] > ema and macd > 0                              # both on the bullish side at the close


def test_late_entry_guard_and_cooldown():
    closes = [100 - i * 0.05 for i in range(150)] + [92.5 + i * 0.4 for i in range(40)]
    base = {**F.ATG_PARAMS, "chop": None, "cooldown": 0}
    n_free = len(R.signals(R.Ctx(_candles(closes)), R.norm({**base, "max_ext": None}), META))
    n_tight = len(R.signals(R.Ctx(_candles(closes)), R.norm({**base, "max_ext": {"ref": F.EMA60, "atr": 0.01}}), META))
    assert n_tight < n_free


def test_chop_filter_blocks_flip_flopping():
    import math
    closes = [100 + math.sin(i / 1.5) * 1.2 for i in range(300)]       # whipsawing around its average
    base = {**F.ATG_PARAMS, "max_ext": None, "cooldown": 0}
    free = R.signals(R.Ctx(_candles(closes)), R.norm({**base, "chop": None}), META)
    filt = R.signals(R.Ctx(_candles(closes)), R.norm({**base, "chop": {"ref": F.EMA60, "bars": 24, "max": 4}}), META)
    assert len(filt) < len(free)


def test_v75_scalp_strategy_corrected_once_with_backup(tmp_path):
    conn = get_connection(tmp_path / "f.db")
    old = {"id": "s1", "name": "Volatility 75 - Intraday (SCALP)", "template": "rules", "instruments": ["V75"],
           "params": {"entry_tf": "M1", "long": [{"a": {"price": "close"}, "op": ">", "b": {"ind": "ema", "params": {"period": 50}}}]}}
    kv_set(conn, "settings", {"strategies": [old]})
    msg = F.apply(conn)
    assert msg and "Updated" in msg
    st = kv_get(conn, "settings")["strategies"][0]
    assert st["params"]["entry_tf"] == "M5" and st["params"]["long"][1]["a"]["params"] == {"fast": 12, "slow": 26, "signal": 2}
    assert st["params"]["tp_r"] == 2.0 and "MACD" in st["notes"]
    assert kv_get(conn, "strategy_backups")[0]["strategy"]["params"]["entry_tf"] == "M1"
    assert F.apply(conn) is None                                        # never twice
