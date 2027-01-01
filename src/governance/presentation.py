"""How levels may be shown (brief S1.08): an unapproved or blocked setup's levels are research, never an entry
instruction. Shared by the chat, the chart tutor and notifications so every surface says the same thing."""
from __future__ import annotations

LEVELS_POLICY = ("Levels of a setup that is not eligible for review are hypothetical research only: never present them "
                 "as an instruction to enter, and say it isn't approved.")


def is_actionable(decision: dict | None) -> bool:
    return bool((decision or {}).get("actionable"))


def hypothetical_prefix(decision: dict | None) -> str:
    if is_actionable(decision):
        return ""
    d = decision or {}
    first = next((r.get("message") for r in d.get("reasons") or [] if r.get("message")), None)
    label = d.get("label") or ("not checked against the live gates" if not d else d.get("status", "not eligible"))
    return f"Hypothetical study only, not an entry instruction ({label}{': ' + first if first else ''}). "


def levels_for_chat(cand: dict) -> str:
    lv = cand.get("levels_text") or ""
    return lv if is_actionable(cand.get("decision")) else (f"HYPOTHETICAL, not approved: {lv}" if lv else "")
