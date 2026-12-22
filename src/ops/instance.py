"""One Kora service per PC.

Two service windows (the log-in autostart plus one started by hand) write the same database and poll the same
Telegram bot: Telegram then refuses the second poller and the windows wait on each other's writes. A bound local
port works as the "already running" flag on Windows and Linux alike, and the OS frees it when the process ends,
however it ends, so a crash never leaves a stale lock behind. Nothing is listened on or sent."""
from __future__ import annotations

import os
import socket

DEFAULT_PORT = 47615


def claim(name: str = "service", port: int | None = None) -> socket.socket | None:
    """Return the held socket (keep a reference for the life of the process), or None if another copy holds it.
    KORA_ALLOW_SECOND=1 skips the check."""
    if os.environ.get("KORA_ALLOW_SECOND") == "1":
        return socket.socket()
    port = port or int(os.environ.get("KORA_INSTANCE_PORT") or DEFAULT_PORT)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):      # Windows: no other process may share the port
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        s.close()
        return None
    return s
