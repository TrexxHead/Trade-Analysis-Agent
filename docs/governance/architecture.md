# Kora architecture (K00)

Kora is **analysis only**. Nothing in this diagram can send, change or close an order (ADR-001,
`tests/test_no_order_paths.py`). MT5 is read for prices, positions, balance and history, and that's all.

## The pieces and how data moves

```mermaid
flowchart LR
  subgraph PC["Your Windows PC"]
    MT5L["MT5 live terminal<br/>(read-only)"]
    MT5D["MT5 demo terminal<br/>(read-only)"]
    SVC["Kora service<br/>scripts/run_kora.py<br/>(asyncio loop)"]
    DASH["Dashboard<br/>scripts/run_dashboard.py<br/>(Flask + waitress, 127.0.0.1:5000)"]
    SYNC["Demo reader<br/>scripts/sync_agent.py --demo"]
    TDB[("data/trades.db<br/>SQLite WAL")]
    CDB[("data/candles.db<br/>candle store")]
    BK[("backups/<br/>encrypted snapshots")]
  end
  DERIV["Deriv public WebSocket<br/>(prices and candles only)"]
  CLAUDE["Claude API<br/>(chat and explanations,<br/>budget-capped)"]
  TG["Telegram bot<br/>(briefs, alerts, /status)"]
  PHONE["Your phone<br/>(Tailscale serve, private)"]
  NS["Notion / Sheets mirrors<br/>(built, OFF until you approve)"]
  OAI["OpenAI API: Atlas<br/>(independent reviews,<br/>USD-capped, no account data)"]

  MT5L -->|quotes, candles, positions, history| SVC
  DERIV -->|fallback feed after 2 min without MT5| SVC
  MT5D --> SYNC --> TDB
  SVC <--> TDB
  SVC <--> CDB
  SVC -->|hourly snapshot| BK
  SVC -->|actionable decisions only| TG
  TG -->|follow-through buttons, /feedback| SVC
  SVC <-->|grounded questions| CLAUDE
  SVC <-->|blind read + plan review,<br/>daily/weekly notes| OAI
  DASH <--> TDB
  DASH --> CDB
  PHONE -->|tailnet only| DASH
  SVC -.->|outbox, when enabled| NS
```

## One scan, step by step (every `interval_minutes`, default 15)

```mermaid
flowchart TD
  A["Pull finished candles and quotes<br/>(src/live/sources.py, src/ingest/quality.py)"] --> B["Candle quality check<br/>(gaps, duplicates, stale bars)"]
  B --> C["analyse_instrument<br/>(engine.py: bias, structure, 5 setup detectors)"]
  C --> D["Calibrate on history<br/>(sim-1.0 fills, costs charged)"]
  D --> E["Context judge<br/>(shadow mode: no effect until it proves lift)"]
  E --> F["Size for display only<br/>(small_account.py, sizing.py)"]
  F --> G["Governance gate<br/>(governance/gate.py → decide())"]
  G --> H{"Decision status"}
  H -->|ACTIONABLE| I["Alert + brief live section"]
  H -->|WATCH / NOT ELIGIBLE / BLOCKED| J["Shown on Today and the market report,<br/>never alerted as a trade"]
  G --> K["Ledger: gov_signals, gov_decisions<br/>(append-only)"]
  C --> L["kora_plans: A/B plans recorded,<br/>resolved later on real candles"]
```

`decide()` (`src/governance/decision.py`) is deterministic and fails closed. Any missing or stale input (data, contract
spec, approval, calibration) gives a non-actionable status with a reason code. Kora's lifecycle can **qualify,
quarantine and demote**. Only you can approve a scope, in the hub (Strategy Lab → Approvals), with a reason. An
approval expires after 90 days at most.

## Where the main things live

| Area | Code | Page |
|---|---|---|
| Analysis loop | `src/analyst/service.py` | Today, Kora Agent |
| Setups and plans | `src/analyst/engine.py`, `setups.py`, `smc.py` | Charts, market report |
| Shared simulator | `src/sim/engine.py` (sim-1.0) | Backtests, Research, Lab |
| Policy and decisions | `src/governance/` | Today, Approvals |
| Research and the lab | `src/analyst/research.py`, `autopilot.py`, `src/governance/robust.py`, `experiments.py` | Research, Lab |
| Feedback | `src/feedback/` | Feedback, Telegram `/feedback` |
| Agent council (Atlas) | `src/agents/` (see `docs/agents.md`) | Agents |
| Trading hours | `src/ingest/sessions.py` | Data health |
| Ops | `src/ops/backup.py`, `health.py`, `uptime.py` | Data health, Settings |
| Storage | `src/store/db.py`, `candles.py`, `accounts.py` | see `data_dictionary.md` |

## Outages

What happens when the PC sleeps, Kora restarts or a feed drops. Every case is traced in the code named here.

| Situation | What Kora does | Where |
|---|---|---|
| **PC asleep or Kora stopped, then back** | On the first scan after a gap longer than 3 scan intervals, Kora records a `scan_gap` incident with its start and end. It drops any alerts queued before the gap and adds a "GAP" line to her decision log. Alerts restart from that scan's fresh decisions only. | `service.reconcile_gap`, `gov_incidents` |
| **Signals from before the gap** | A signal past its `valid_until` gets `SIGNAL_EXPIRED` and is never revived. A signal key already in the ledger keeps its identity, so it can't be re-sent as new. | `governance/decision.py`, `gov_signals` |
| **Missed brief** | A brief goes out only within 30 minutes of its slot. If the PC was asleep through the slot, that brief is skipped rather than sent late with old prices. | `briefing.due` |
| **Plans open during the gap** | When Kora is back, `resolve_plans` checks each open plan against the candles that formed during the gap (as far back as the loaded history reaches, about 400 H1 bars), with the stop checked first. Outcomes are still scored on what really happened. | `service.resolve_plans` |
| **Market closed** (weekend, nightly index close, metals' daily pause) | Each market's hours are learned from its own candles. While closed it reads "Market closed (reopens …)", never "Data unavailable", and old prices aren't treated as a fault. | `src/ingest/sessions.py`, `decision.data_reasons` |
| **OpenAI down, over the cap, or no key** | Atlas skips the review and records why; Kora's decision stands. After a key or credit error Atlas pauses 6 hours. | `src/agents/atlas.py` |
| **MT5 closed or disconnected** | After 2 minutes Kora switches to the Deriv public feed and opens a `feed_fallback` incident. Decisions become watch-only (`DATA_FALLBACK_FEED`), because Deriv has no account data. When MT5 answers again she switches back and closes the incident. | `service.maybe_switch_source`, `gov_incidents` |
| **Deriv feed fails too** | The heartbeat keeps updating with the error. Every page shows the red "prices aren't live" banner with the reason, and decisions fail closed on stale data. | `service` heartbeat, `base.html` banner |
| **Crash inside a scan** | The error is printed and the loop carries on at the next tick. SQLite WAL keeps the database consistent. | `service.run` |
| **Backups during an outage** | A missed hourly snapshot is taken on the next due check after restart. Backup failures open a `backup` incident until a snapshot succeeds. | `service._backup_bg`, `src/ops/backup.py` |
| **Windows restart** | `install_autostart.bat` starts both MT5 terminals, then the Kora service (after 60 s), the dashboard and the demo reader at log-in. `keepawake.py` stops the PC sleeping while Kora runs. | `install_autostart.bat`, `keepawake.py` |

The **Data health** page (`/data`) shows the incidents and an uptime baseline (`src/ops/uptime.py`). After two weeks it
tells you, with your own numbers, how much scanning the PC misses. That's the evidence for the PC-vs-VPS decision (K14).

Recovery targets and the restore drill are in `runbook_backup_restore.md`.
