"""Test-wide guard (K00): tests never reach the network.

MT5, Deriv, Claude, Telegram, Notion and Sheets are all stood in for with fakes or monkeypatches. This fixture makes
that a rule rather than a habit: any socket connection to a non-loopback address fails the test that tried it, so a
live key or a real API call can't sneak into the suite.
"""
import socket

import pytest

_real_connect = socket.socket.connect
_LOCAL = ("127.0.0.1", "::1", "localhost")


def _guarded(self, address, *a, **k):
    host = address[0] if isinstance(address, tuple) else address
    if self.family == getattr(socket, "AF_UNIX", None) or host in _LOCAL:
        return _real_connect(self, address, *a, **k)
    raise RuntimeError(f"tests must not reach the network (tried {host}); use a fake adapter")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded)
    yield
