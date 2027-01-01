# Feedback, and the optional Notion / Google Sheets mirror

## What you get without setting anything up

- **Feedback buttons.** Next to decisions (Approvals, the Kora report), open positions, journal entries and the chart
  toolbar. One click opens the choices (Helpful, Unclear, Incorrect, Missed setup, Disagree) and a second click saves.
  You can type a note first if you like.
- **Telegram.** Use `/feedback your note`, or start with a kind: `/feedback unclear why gold was watch-only`.
  Live-account review alerts get four buttons underneath: Helpful, Unclear, Wrong and Disagree.
- **The Feedback page** (`/knowledge`, the tab next to Settings and Data health) is your inbox:
  - filter by status and kind;
  - triage: status, severity and a linked experiment ID, with a reason;
  - see the full history of each item.

Everything is stored in `data/trades.db`, on your PC:
- **`fb_items`:** your original words, which can never be edited.
- **`fb_revisions`:** every change, with who, when and why.

Both are append-only, and they are backed up with the rest of the database.

## The mirror is off until you approve it

Kora can copy feedback to a Notion database and/or a Google Sheet so you can read and triage it elsewhere. It is
**off by default**. Nothing is sent anywhere until you:
1. choose the workspace or sheet;
2. approve what is shared;
3. switch it on.

**What is shared:**
- capture ID, times, kind, severity, rating and status;
- the market, what the feedback was about, and the signal ID;
- the linked experiment ID and your note.

**Never shared:** account numbers, balances, P/L or positions.

### 1. See exactly what it would create (dry run)

```bash
py -3.13 scripts/feedback_sync.py --plan
```

This prints the Notion database properties and the Sheets columns and protected ranges. It creates nothing.

### 2. Notion

**Set up the integration:**
1. Create an internal integration at notion.so/my-integrations with **Read**, **Update** and **Insert** content.
2. Create a database with the properties from `--plan`, and share **only that database** with the integration.

**Add these to `.env`** (never paste them into chat or commit them):
- `NOTION_TOKEN`: the integration's secret.
- `KORA_NOTION_DB`: the database ID from its URL.

**How it behaves:**
- The adapter pins Notion API version `2022-06-28`.
- It upserts by Capture ID, so retries never duplicate a row.
- It honours `Retry-After` when rate-limited.
- After an uncertain timeout, it looks the row up before writing again.

### 3. Google Sheets

**Set up the sheet:**
1. Make a sheet with a tab called `Feedback` and the header row from `--plan`.
2. Protect row 1 and columns A and N.

**Add these to `.env`:**
- `KORA_SHEET_ID`: the sheet ID.
- `GOOGLE_SHEETS_TOKEN`: an access token for an account that can edit **only that sheet**. A service account is best.

**How it behaves:**
- Values are written RAW, so nothing is evaluated as a formula.
- A cell that starts with `=`, `+`, `-` or `@` is stored as text.

### 4. Switch it on

In `data/trades.db` settings (or ask Claude to add a switch to the Settings page), set:

```
"feedback_sync": {"enabled": true, "destinations": ["notion", "sheets"]}
```

The Kora service sends the queue every ~5 minutes in a background thread. That thread never runs on the scan loop,
so a slow or broken mirror can't delay prices, decisions or alerts.

## Checking on it

- **The Feedback page:** each destination shows queued items, the oldest queued item, the last success and the last error.
- **`/healthz`:** includes `feedback_sync`. A failing mirror is reported there but never marks Kora as degraded and
  never trips the outside heartbeat.
- **Queue status from the command line:**

```bash
py -3.13 scripts/feedback_sync.py --status
```

## Retrying, editing in the mirror, and conflicts

- **Failures:**
  - Failed sends back off (1 min, 2 min, 4 min … up to 6 h).
  - After 8 tries an item is parked as *dead*.
  - A permanent error, such as a bad schema or a revoked token, is parked straight away.
  - After you fix the cause, put the parked items back in the queue:

```bash
py -3.13 scripts/feedback_sync.py --replay
```

- **Edits made in the mirror** (status, severity, experiment, kind) come back through the inbox when a sync run pulls
  them:
  - **Duplicates** are skipped.
  - **Your own writes coming back** (echoes) are ignored.
  - **Unknown IDs or values** are rejected.
  - **Edited in both places since the last sync:** the item waits on the Feedback page under **Conflicts**. You pick
    which version to keep.
  - **New notes typed straight into the mirror** get a capture ID. The mirror is told the result of every record.

## Turning it off

Set `"enabled": false`. Anything queued stays queued, and is not sent, until you switch it back on. Your feedback in
Kora is not affected.

## Restoring

Feedback lives in `trades.db`, so the normal restore (`docs/governance/runbook_backup_restore.md`) brings it back.
The mirrors are copies. Never restore *from* them: the local ledger is the source of truth.
