"""Notion and Google Sheets mirrors for feedback (K05-f, K05-g). Optional, off by default.

Both adapters upsert by the stable capture ID, so a retry - including one after an uncertain timeout, where we don't
know whether the first write landed - looks the row up first and updates it instead of creating a duplicate.
HTTP goes through an injectable `http(method, url, headers, body, timeout) -> (status, headers, json)` so the
adapters are tested against mocks; no network call is made unless you configure a destination yourself.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from src.feedback.outbox import Permanent, RetryLater

NOTION_VERSION = "2022-06-28"          # pinned: Notion changes behaviour by version header
NOTION_API = "https://api.notion.com/v1"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"

COLUMNS = ["capture_id", "created_at", "updated_at", "origin", "category", "severity", "rating", "status", "market",
           "target", "signal_id", "experiment_id", "note", "sync_version",
           # S6.07 links (appended, so an existing sheet keeps its first columns)
           "candidate_id", "rule_version", "decision_id", "incident_id", "reviewer", "hypothesis", "resolution",
           "note_version"]


def urllib_http(method: str, url: str, headers: dict, body: dict | None, timeout: float = 20):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:          # noqa: S310 - fixed https API hosts
            raw = r.read()
            return r.status, dict(r.headers), (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            js = json.loads(raw) if raw else {}
        except ValueError:
            js = {"raw": raw[:300].decode(errors="replace")}
        return e.code, dict(e.headers or {}), js


def _classify(status: int, headers: dict, body: dict, what: str):
    """Turn an HTTP answer into success / retry / permanent."""
    if 200 <= status < 300:
        return
    msg = f"{what}: HTTP {status} {(body or {}).get('message') or (body or {}).get('error') or ''}".strip()
    if status == 429 or status >= 500:
        ra = {k.lower(): v for k, v in (headers or {}).items()}.get("retry-after")
        try:
            after = float(ra) if ra is not None else None
        except ValueError:
            after = None
        raise RetryLater(msg, after)
    if status == 409:                       # conflict (concurrent edit) - try again shortly
        raise RetryLater(msg, 5)
    raise Permanent(msg)


def _call(http, method, url, headers, body, what):
    try:
        status, h, js = http(method, url, headers, body, 20)
    except (socket.timeout, TimeoutError, urllib.error.URLError, ConnectionError) as e:
        # Uncertain: the write may or may not have landed. Retrying is safe because every upsert looks up first.
        raise RetryLater(f"{what}: {type(e).__name__} (uncertain, will reconcile)", None) from e
    _classify(status, h, js, what)
    return js


# ------------------------------------------------------------------ Notion
class NotionAdapter:
    def __init__(self, token: str, database_id: str, http=urllib_http):
        if not token or not database_id:
            raise ValueError("Notion needs a token and a database id")
        self.db, self.http = database_id, http
        self.h = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}

    @staticmethod
    def properties(row: dict, sync_version: str | None) -> dict:
        def rt(v):
            return {"rich_text": [{"text": {"content": str(v)[:1900]}}] if v not in (None, "") else []}
        props = {
            "Capture ID": {"title": [{"text": {"content": row["capture_id"]}}]},
            "Note": rt(row.get("note")), "Category": {"select": {"name": row["category"]}},
            "Status": {"select": {"name": row["status"]}}, "Severity": {"select": {"name": row["severity"]}},
            "Market": rt(row.get("market")), "Target": rt(row.get("target")), "Signal": rt(row.get("signal_id")),
            "Experiment": rt(row.get("experiment_id")), "Origin": rt(row.get("origin")),
            "Created": {"date": {"start": row["created_at"]}}, "Updated": {"date": {"start": row["updated_at"]}},
            "Kora sync version": rt(sync_version),
            "Candidate": rt(row.get("candidate_id")), "Rule version": rt(row.get("rule_version")),
            "Decision": rt(row.get("decision_id")), "Incident": rt(row.get("incident_id")),
            "Reviewer": rt(row.get("reviewer")), "Hypothesis": rt(row.get("hypothesis")),
            "Resolution": rt(row.get("resolution")), "Note version": {"number": int(row.get("note_version") or 0)},
        }
        if row.get("rating") is not None:
            props["Rating"] = {"number": row["rating"]}
        return props

    def find(self, capture_id: str) -> str | None:
        js = _call(self.http, "POST", f"{NOTION_API}/databases/{self.db}/query", self.h,
                   {"filter": {"property": "Capture ID", "title": {"equals": capture_id}}, "page_size": 2}, "notion query")
        res = js.get("results") or []
        return res[0]["id"] if res else None

    def upsert(self, row: dict, sync_version: str | None = None) -> str:
        pid = self.find(row["capture_id"])
        props = self.properties(row, sync_version)
        if pid:
            _call(self.http, "PATCH", f"{NOTION_API}/pages/{pid}", self.h, {"properties": props}, "notion update")
            return pid
        js = _call(self.http, "POST", f"{NOTION_API}/pages", self.h, {"parent": {"database_id": self.db}, "properties": props},
                   "notion create")
        return js.get("id")


# ------------------------------------------------------------------ Google Sheets
_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v):
    """Formula-injection guard: a cell that starts like a formula is stored as text (prefixed with ')."""
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    s = str(v)
    return "'" + s if s.startswith(_DANGEROUS) else s


class SheetsAdapter:
    def __init__(self, token_fn, spreadsheet_id: str, tab: str = "Feedback", http=urllib_http):
        if not spreadsheet_id:
            raise ValueError("Sheets needs a spreadsheet id")
        self.token_fn, self.sid, self.tab, self.http = token_fn, spreadsheet_id, tab, http

    def _h(self):
        return {"Authorization": f"Bearer {self.token_fn()}"}

    def _url(self, rng: str, suffix: str = "") -> str:
        return f"{SHEETS_API}/{self.sid}/values/{urllib.parse.quote(rng, safe='')}{suffix}"

    def row_values(self, row: dict, sync_version: str | None) -> list:
        return [safe_cell({**row, "sync_version": sync_version}.get(c)) for c in COLUMNS]

    def find_rows(self) -> dict:
        js = _call(self.http, "GET", self._url(f"{self.tab}!A:A"), self._h(), None, "sheets read ids")
        out = {}
        for i, r in enumerate(js.get("values") or [], start=1):
            if r and r[0]:
                out[str(r[0]).lstrip("'")] = i
        return out

    def upsert(self, row: dict, sync_version: str | None = None) -> str:
        return self.upsert_many([(row, sync_version)])[0]

    def upsert_many(self, rows: list[tuple[dict, str | None]]) -> list[str]:
        """Batch: one read of the ID column, one batchUpdate for existing rows, one append for new rows. RAW only -
        values are never interpreted as formulas."""
        idx = self.find_rows()
        updates, new, out = [], [], []
        last_col = chr(ord("A") + len(COLUMNS) - 1)
        for row, ver in rows:
            vals = self.row_values(row, ver)
            if row["capture_id"] in idx:
                n = idx[row["capture_id"]]
                updates.append({"range": f"{self.tab}!A{n}:{last_col}{n}", "values": [vals]})
                out.append(f"{self.tab}!{n}")
            else:
                new.append(vals)
                out.append(f"{self.tab}!new")
        if updates:
            _call(self.http, "POST", f"{SHEETS_API}/{self.sid}/values:batchUpdate", self._h(),
                  {"valueInputOption": "RAW", "data": updates}, "sheets update")
        if new:
            _call(self.http, "POST", self._url(f"{self.tab}!A1", ":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"),
                  self._h(), {"values": new}, "sheets append")
        return out


def from_settings(conn, http=urllib_http) -> dict:
    """Adapters for the destinations you switched on, built from environment variables you set yourself
    (NOTION_TOKEN, KORA_NOTION_DB, KORA_SHEET_ID, GOOGLE_SHEETS_TOKEN). Missing settings -> that destination is skipped."""
    import os
    from src.feedback.outbox import enabled_destinations
    out = {}
    en = enabled_destinations(conn)
    if "notion" in en and os.environ.get("NOTION_TOKEN") and os.environ.get("KORA_NOTION_DB"):
        out["notion"] = NotionAdapter(os.environ["NOTION_TOKEN"], os.environ["KORA_NOTION_DB"], http)
    if "sheets" in en and os.environ.get("KORA_SHEET_ID") and os.environ.get("GOOGLE_SHEETS_TOKEN"):
        out["sheets"] = SheetsAdapter(lambda: os.environ["GOOGLE_SHEETS_TOKEN"], os.environ["KORA_SHEET_ID"], http=http)
    return out
