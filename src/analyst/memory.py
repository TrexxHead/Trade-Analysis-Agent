"""Kora's memory of what she has learned about *your* trading.

Every trade review you save adds its lessons here. Repeats are counted, so
recurring habits rise to the top; Kora brings them up in later reviews, the
chart chat and the morning brief. With a Claude API key, Claude also distils
new reviews into short, durable lessons. You can delete any lesson.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

KEY = "kora_memory"
MAX = 60


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()


def lessons(conn, limit: int = 12) -> list[dict]:
    mem = kv_get(conn, KEY, []) or []
    return sorted(mem, key=lambda m: (m.get("count", 1), m.get("last", "")), reverse=True)[:limit]


def add(conn, items: list[str], source: str) -> list[dict]:
    mem = kv_get(conn, KEY, []) or []
    now = datetime.now(timezone.utc).isoformat(timespec="minutes")
    for text in items:
        text = (text or "").strip()
        if len(text) < 8:
            continue
        n = _norm(text)
        hit = next((m for m in mem if _norm(m["text"]) == n or (len(n) > 30 and n[:30] == _norm(m["text"])[:30])), None)
        if hit:
            hit["count"] = hit.get("count", 1) + 1
            hit["last"] = now
            hit.setdefault("sources", []).append(source)
            hit["sources"] = hit["sources"][-10:]
        else:
            mem.append({"text": text[:240], "count": 1, "first": now, "last": now, "sources": [source]})
    mem = sorted(mem, key=lambda m: (m.get("count", 1), m["last"]), reverse=True)[:MAX]
    kv_set(conn, KEY, mem)
    return mem


def remove(conn, text: str) -> None:
    n = _norm(text)
    kv_set(conn, KEY, [m for m in (kv_get(conn, KEY, []) or []) if _norm(m["text"]) != n])


def top(conn) -> dict | None:
    mem = sorted(kv_get(conn, KEY, []) or [], key=lambda m: (m.get("count", 1), m["last"]), reverse=True)
    return mem[0] if mem else None
