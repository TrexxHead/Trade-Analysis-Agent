"""Kora is analysis-only. These checks fail the build if any order-capable
call appears anywhere in the code Kora ships (Python, templates, JS, the MT5 EA)."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN = ["src", "scripts", "mql5", "deploy"]
EXTS = {".py", ".html", ".js", ".mq5", ".mqh", ".sh", ".bat"}

# MT5 python + MQL5 trade API, MetaApi trading calls, Deriv buy/sell contract requests.
FORBIDDEN = [
    r"order_send", r"\bOrderSend\b", r"order_check", r"\bCTrade\b", r"PositionClose", r"PositionModify",
    r"OrderModify", r"OrderDelete", r"TRADE_ACTION_", r"positions_close",
    r"create_market_(buy|sell)_order", r"create_(limit|stop)_(buy|sell)_order", r"close_position",
    r"modify_position", r"cancel_order", r"\"buy\"\s*:\s*1", r"\"sell\"\s*:\s*\w", r"place_trade", r"place_\w+_trade",
]


def _files():
    for d in SCAN:
        for p in (ROOT / d).rglob("*"):
            if p.suffix in EXTS and "__pycache__" not in p.parts:
                yield p


def test_no_order_placement_calls_anywhere():
    hits = []
    pat = re.compile("|".join(FORBIDDEN))
    for p in _files():
        for n, line in enumerate(p.read_text(errors="ignore").splitlines(), 1):
            if pat.search(line):
                hits.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
    assert not hits, "order-capable code found:\n" + "\n".join(hits)


def test_executor_refuses():
    from src.strategy import execution
    with pytest.raises(RuntimeError, match="analysis-only"):
        execution.execute_proposal(None, 1)


def test_no_dashboard_route_can_trade():
    from src.dashboard.app import app
    bad = [r.rule for r in app.url_map.iter_rules()
           if re.search(r"order|execute|place|close_pos|modify", r.rule, re.I)]
    assert not bad, bad
