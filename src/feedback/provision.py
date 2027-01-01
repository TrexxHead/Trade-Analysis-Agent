"""The exact Notion database and Google Sheets tab Kora's feedback mirror expects (K05-i).

Dry run only: `plan()` describes what would be created; nothing here talks to Notion or Google. Creating them in a
real workspace needs your approval of the account, workspace and data scope first.
"""
from __future__ import annotations

from src.feedback import store as S
from src.feedback.adapters import COLUMNS, NOTION_VERSION


def plan() -> dict:
    sel = lambda opts: {"type": "select", "options": list(opts)}   # noqa: E731
    notion = {
        "api_version": NOTION_VERSION,
        "database": "Kora feedback",
        "properties": {
            "Capture ID": {"type": "title", "note": "stable ID from Kora; never edit"},
            "Note": {"type": "rich_text", "note": "your original note (read-only in spirit: edits are not synced back)"},
            "Category": sel(S.CATEGORIES.values()), "Status": sel(S.STATUSES.values()), "Severity": sel(S.SEVERITIES),
            "Rating": {"type": "number"}, "Market": {"type": "rich_text"}, "Target": {"type": "rich_text"},
            "Signal": {"type": "rich_text"}, "Experiment": {"type": "rich_text"}, "Origin": {"type": "rich_text"},
            "Created": {"type": "date"}, "Updated": {"type": "date"},
            "Kora sync version": {"type": "rich_text", "note": "used to spot echoes and conflicts; never edit"},
            "Candidate": {"type": "rich_text"}, "Rule version": {"type": "rich_text"}, "Decision": {"type": "rich_text"},
            "Incident": {"type": "rich_text"}, "Reviewer": {"type": "rich_text"}, "Hypothesis": {"type": "rich_text"},
            "Resolution": {"type": "rich_text"}, "Note version": {"type": "number"},
        },
        "synced_back": ["Status", "Severity", "Experiment", "Category"],
        "integration_permissions": ["Read content", "Update content", "Insert content"],
    }
    sheets = {
        "tab": "Feedback",
        "columns": COLUMNS,
        "header_row": 1,
        "protected_ranges": [{"range": "Feedback!1:1", "why": "header row"},
                             {"range": "Feedback!A:A", "why": "capture IDs - editing them breaks sync"},
                             {"range": "Feedback!N:N", "why": "sync version"}],
        "write_mode": "RAW (values are never run as formulas; cells starting with = + - @ are stored as text)",
        "synced_back": ["status", "severity", "experiment_id", "category"],
        "scopes": ["https://www.googleapis.com/auth/spreadsheets (this one sheet only, shared with a service account)"],
    }
    return {"notion": notion, "sheets": sheets,
            "privacy": "Exported: capture ID, times, category, severity, rating, status, market, target, signal ID, "
                       "experiment ID, your note (latest correction), and links (candidate, rule version, decision, incident, "
                       "reviewer, hypothesis, resolution). Never exported: account numbers, balances, P/L, positions, "
                       "API keys or tokens, broker ticket/deal numbers, or results from a reserved (held-out) window - "
                       "these are scrubbed from notes too. Mirror edits can only change triage fields; they open a "
                       "review or an experiment and never change a decision, a strategy or a risk setting."}


def text() -> str:
    p = plan()
    out = ["DRY RUN - nothing is created. This is what the feedback mirror needs.", "",
           f"Notion (API version {p['notion']['api_version']}): database \"{p['notion']['database']}\""]
    for name, spec in p["notion"]["properties"].items():
        extra = f" [{', '.join(spec['options'])}]" if spec.get("options") else ""
        note = f"  - {spec['note']}" if spec.get("note") else ""
        out.append(f"  {name:<18} {spec['type']}{extra}{note}")
    out += [f"  Synced back to Kora: {', '.join(p['notion']['synced_back'])}",
            f"  Integration permissions: {', '.join(p['notion']['integration_permissions'])}", "",
            f"Google Sheets: tab \"{p['sheets']['tab']}\", header in row 1",
            "  Columns: " + ", ".join(f"{chr(65 + i)}={c}" for i, c in enumerate(p["sheets"]["columns"]))]
    out += [f"  Protect {r['range']} ({r['why']})" for r in p["sheets"]["protected_ranges"]]
    out += [f"  Writes: {p['sheets']['write_mode']}", f"  Scope: {p['sheets']['scopes'][0]}", "", p["privacy"]]
    return "\n".join(out)
