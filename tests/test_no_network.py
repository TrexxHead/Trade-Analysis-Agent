"""K00: the conftest guard really blocks outside connections, so every adapter in the suite must be a fake."""
import socket

import pytest


def test_outside_connections_are_refused_in_tests():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="must not reach the network"):
            s.connect(("192.0.2.1", 443))          # TEST-NET-1: never routable anyway
    finally:
        s.close()
