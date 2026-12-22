# Kora: master working checklist

This list is built from the *Master Implementation Prompt* and the *Independent Audit & Roadmap* (17 Dec 2026), and
covers every deliverable in both. Tick an item only when it is merged **and** tested. Each item's ID matches the
backlog (K00–K14).

**Legend:**
- `[x]` done and tested.
- `[ ]` to do.
- 🔒 needs your approval or accounts (real Notion/Sheets connection, paid service, VPS, public exposure).
- ⏳ needs real time to pass: forward evidence can't be coded faster.

**Last updated:** see the git log for this file.

---

## Non-negotiables (checked on every change)
- [x] No order send, modify, cancel or close anywhere. Static test `tests/test_no_order_paths.py` (ADR-001).
- [x] No auto-promotion into actionable alerts. Kora qualifies, quarantines and demotes only (ADR-002).
- [x] No "deposit to unlock" or size-up advice. If the minimum lot exceeds the cap, the status is NOT ELIGIBLE.
- [x] No LLM-made numbers in decisions. The decision is deterministic, and the chat explains a supplied decision packet. *(K01-g)*
- [x] Additive migrations only, with a backup before migrating, and no data deletion.
- [x] No secrets, account numbers or emails in the repo, docs, PRs or mirrors.
- [x] No automatic merges or deploys without your say-so.

---

## K00: Repository and runtime audit (P0)
- [x] Read both reports and CLAUDE.md, then trace the code end to end: scan → candidate → plan → outcome; promotion; alerts.
- [x] Verify reported facts: 134 tests (not 112), 57 routes (not 56), 24 catalog instruments.
- [x] Findings and severity table, sanitized source inventory, risk register (`k00_audit.md`).
- [x] ADRs 001–005 (`adr.md`).
- [x] Test matrix and backlog (`README.md`).
- [x] Runtime measurement script `scripts/kora_audit.py`, run on your PC: DB size, scan time, coverage, duplicates.
- [x] Architecture diagram in the repo docs (`architecture.md`).
- [x] Data dictionary for every table Kora writes (`data_dictionary.md`).
- [x] What happens on PC sleep, restart and outage, traced and written down (`architecture.md` § Outages).
- [x] Mocked adapters for tests (MT5, Deriv, Claude, Notion, Sheets): no live keys in tests. `tests/conftest.py` now refuses any outside network connection during tests.

## K01: Fail-closed policy, human approval, kill switch (P0)
- [x] Lifecycle DISCOVERED → HISTORICAL_VALIDATION → SHADOW → QUALIFIED → APPROVED, plus QUARANTINED and RETIRED.
- [x] Approval by a person only, with a reason, bound to the rule version and simulator version, expiring after 90 days at most.
- [x] Automatic quarantine of an approved scope when its record turns.
- [x] Experimental exceptions are WATCH only and last 30 days at most.
- [x] One deterministic `decide()` with the full status vocabulary and reason codes.
- [x] Hard gates before ranking: freshness, account mode, approval, expiry, geometry, cost, size and margin, exposure,
  correlation, calendar, late entry.
- [x] Settings clamped to hard floors, so they can only tighten.
- [x] Same decision in the UI, Telegram (`/setups`, `/status`) and briefs. The engine verdict follows the gate.
- [x] Durable signal identity: dedupe, supersession, and no revived expired signal after a restart.
- [x] Legacy playbook "live" migrated to SHADOW with a backup.
- [x] **Daily limit and cooldown gate:** your max alerts per day and cooldown per market are part of the decision. *(K01-a)*
- [x] **Model and engine staleness gate:** stale calibration blocks actionability. *(K01-b)*
- [x] **Contract spec gate:** an unknown tick value, lot step or minimum lot fails closed with `CONTRACT_UNKNOWN`. *(K01-c)*
- [x] **Kill switch in the UI:** one toggle on Approvals that blocks every live-account review. *(K01-d)*
- [x] **Readiness checklist, opt in:** planned invalidation, confirmation, not late, exposure, no revenge cooldown. *(K01-e, see K11)*
- [x] **Health degraded banner:** the hub says plainly when decisions are failing closed. *(K01-f)*
- [x] **Chat grounded on the decision packet:** Ask Kora and Telegram chat receive the decision and can't contradict it. *(K01-g)*

## K02: One shared simulator and versioned results (P0)
- [x] `sim-1.0`: next-bar fills, bid/ask from spread, gaps, limit touch, same-bar ambiguity, timeouts, initial-risk R,
  MFE and MAE, three cost scenarios.
- [x] Null battery: random walk, 12 seeds, gross ≈ 0, net < 0.
- [x] New forward plans and strategy signals are resolved by the engine. Legacy results never count.
- [x] **Repoint the research and builder engine (`rules.simulate`) to sim-1.0.** *(K02-a)* The old model stays as `simulate_legacy` for comparison only.
- [x] **Repoint Model A–D (`smc.simulate`).** *(K02-b)*
- [x] **Repoint calibration replay.** *(K02-c)*
- [x] **Repoint the lab (autopilot) through `rules`.** *(K02-d)*
- [x] **Paper trades carry an engine version, and legacy paper is labelled.** *(K02-e)*
- [x] **Per-engine equivalence test:** the same intent and candles give an identical fill in every consumer. *(K02-f)* `tests/test_sim_consumers.py`.
- [x] **Commission and lot-step cost fields** (commission per side in R; swap marked "not modelled"). *(K02-g)* Commission is charged in R; the lot step is applied in sizing; swaps are stated as not modelled.
- [x] **Results carry engine version, cost scenario and dataset hash.** *(K02-h)*
- [x] **Legacy results labelled "legacy / not comparable"** on Research, Lab and Setups replay. *(K02-i)*
- [ ] ⏳ Rerun Model A–D, library and lab on sim-1.0 and publish a before/after comparison without claiming an edge.
  The code is ready (`scripts/rerun_sim.py`); it needs your PC's history.

## K03: Point-in-time ledger (P0)
- [x] Append-only lifecycle events, signals and decisions (SQLite triggers).
- [x] Every candidate is decided and recorded, including suppressed ones. No-setup scans are aggregated into `gov_scan_stats`.
- [x] Engine-versioned outcome columns on `kora_plans`.
- [x] **Context snapshot on every signal:** causal features, feature schema version and missing flags. *(K03-a)*
- [x] **Strategy version registry table:** every version hash seen, its rules and first and last seen. *(K03-b)*
- [x] **Instrument registry:** aliases, asset class, session time zone and feed capability. *(K03-c)*
- [x] **Actual trades linked to signals:** auto-match writes `signal_id`, and a read-only plan vs actual comparison. *(K03-d)*
- [x] **Incident table:** backup failures, feed outages and stale scans, with start, detect and resolve times. *(K03-e)*

## K04: Backup, restore, heartbeat (P0)
- [x] Online snapshots, manifest with hashes, daily restore test, retention, isolated restore.
- [x] Compression, a disk-full guard and clear key errors. Encryption is optional; offsite copies are made only when encrypted.
- [x] Health state, `/healthz` and an optional outbound heartbeat.
- [x] Failures are visible in health, `/status` and the decision feed.
- [x] **RPO/RTO written down,** and a restore drill command that times itself (`--drill`). *(K04-a)*
- [x] **Outage reconciliation:** after a gap the service records an incident, and no stale alert goes out. *(K04-b)*
- [x] **Remote-access security guide:** Tailscale grants and device approval, no public port, no RDP (`remote_access.md`). *(K04-c)*
- [ ] 🔒 Offsite folder: you choose it and set `KORA_BACKUP_OFFSITE_DIR`.
- [ ] 🔒 Heartbeat: you create the free check and set `KORA_HEARTBEAT_URL`.

## K05: Feedback and Notion / Sheets sync (P1)
- [x] **Feedback ledger:** capture ID, category, severity, rating, original note, status, and append-only revisions. *(K05-a)*
- [x] **Feedback buttons** (Helpful / Unclear / Incorrect / Missed setup / Disagree) on decisions, charts, positions
  and the journal: two clicks at most. *(K05-b)*
- [x] **Knowledge page:** feedback inbox with filters, triage statuses and links to signals and experiments. *(K05-c)*
- [x] **Telegram `/feedback`** and buttons on alerts. *(K05-d)*
- [x] **Outbox:** one row per event per destination, a background worker that never runs on the scan loop, backoff,
  dead letters and replay. *(K05-e)*
- [x] **Notion adapter:** pinned API version, upsert by stable ID, Retry-After, reconcile on an uncertain timeout.
  Mock-tested only. *(K05-f)*
- [x] **Sheets adapter:** batch, RAW writes, formula-injection guard, protected ranges. Mock-tested only. *(K05-g)*
- [x] **Inbound offline inbox:** capture-ID dedupe, validation, conflict queue, echo protection, acknowledgements. *(K05-h)*
- [x] **Provisioning CLI dry run:** prints the exact Notion databases and Sheets tabs and columns it would create. *(K05-i)*
- [x] **Sync health:** pending count, oldest queued item, last success and failures, on Knowledge and `/healthz`. *(K05-j)*
- [x] **Privacy:** pseudonymised account, no balances or IDs exported unless you opt in. *(K05-k)*
- [x] **Onboarding doc:** setup, permissions checklist, disable, retry and restore (`feedback_sync.md`). *(K05-l)*
- [ ] 🔒 Connect your real Notion workspace and Google Sheet. Needs your approval of the account, workspace and data scope.

## K06: Data reliability (P1)
- [x] **Finished bars only for confirmed signals:** the forming bar is separate (fixes the K00 finding F6). *(K06-a)*
- [x] **Candle quality checks:** gaps, duplicates, non-monotone timestamps, outliers; reported per symbol and timeframe. *(K06-b)*
- [x] **Coverage report in the hub,** per symbol, timeframe and feed, with depth and gaps. *(K06-c)*
- [x] **Feed labelling:** MT5 live, MT5 demo or Deriv fallback recorded on every signal; fallback marked degraded. *(K06-d)*
  An automatic fallback to Deriv makes every decision watch-only (`DATA_FALLBACK_FEED`), marks health degraded and
  opens an incident until MT5 is back. The Data health page (`/data`, next to Settings) shows the feed, coverage,
  quality, incidents, spreads, rule versions and plan vs actual.
- [x] **Spread and cost observations stored** for later tail simulation (`spread_log` exists, now in the ledger). *(K06-e)*
- [ ] ⏳ Backfill deeper Boom/Crash history from MT5 on your PC (`scripts/backfill.py`, low priority, time-boxed).
- [ ] ⏳ Tick bid/ask archiving around signals (MT5 `copy_ticks_range`): built, but only runs on your PC.

## K07: Research science (P1)
- [x] **Experiment registry:** every lab and research candidate, including rejects, with family, parameter hash,
  windows, trials, costs, result and gate reasons. *(K07-a)*
- [x] **Holdout access log:** a holdout seen once is never called unseen again. *(K07-b)* A reused window counts as an extra trial in the haircut.
- [x] **Block bootstrap and effective sample size** in evidence reports (clusters by day). *(K07-c)* The qualification gate uses the worse of the plain and the day-clustered lower bound.
- [x] **Walk-forward with purge and embargo** helper used by research. *(K07-d)* Research and the lab purge `max_hold` bars at every split; the multi-fold helper is in `src/governance/robust.py`.
- [x] **Whole-pipeline null battery:** the lab funnel run on random walks should birth (almost) nothing. *(K07-e)* 1,200 noise ideas: 2 births at the old 80% bar, 1 with a per-search haircut at 90%, 0 with the run-wide haircut now used.

## K08: Today board (P1)
- [x] **Today page:** eligible, watch and blocked counts; positions to review; data health; live/demo; focus market
  stance; what to wait for; calendar; next refresh; sync status. *(K08-a)*
- [x] **Decision card:** status, data as of, account, approved version and evidence, trigger and expiry, blockers,
  confidence definitions, chart link and feedback. *(K08-b)*
- [x] **One click from Today to the chart** for any market. *(K08-c)* Decision cards open the 4H/1H/15M workspace; market rows open the full chart.

## K09: Chart workspace (P1)
- [x] **Read-only position lines** distinct from Kora's hypothetical plan lines, with R and money where known. *(K09-a)*
- [x] **4H / 1H / 15M preset** with linked time. *(K09-b)* `/charts/mtf`: shared crosshair time, and scrolling one chart lines the others up.
- [x] **Mobile:** one chart at a time and a bottom sheet for the decision; checked at 320, 390 and 430 px. *(K09-c)*

## K10: Context and confidence (P2)
- [x] **Confidence split into five labelled parts:** observation quality, historical evidence, predictive probability
  (null until calibrated), suitability and the overall decision. No unlabelled percentages. *(K10-a)* The old 0–100 number is now called the "setup score" everywhere, never a percentage.
- [x] **Regime report:** pooled and shrunk context table per instrument and setup, with minimum support. *(K10-b)*
- [x] **Calibration report** for the context model: Brier score vs base rate and a reliability table with counts.
  Stays in shadow. *(K10-c)*
- [ ] ⏳ Gradient-boosted challenger. Only once there's enough forward data; the code stays shadow until then.

## K11: Coaching and the feedback loop (P2)
- [x] **Post-trade review separates** decision quality, process adherence and market outcome. *(K11-a)*
- [x] **Weekly adherence summary:** adherence %, most common deviation, planned vs actual R. No shame, no recovery push. *(K11-b)*
- [x] **Feedback → experiment link:** a triaged feedback item can open an experiment ID; closure is logged. *(K11-c)*

## K12: External research intake (P2)
- [x] **Source registry:** URL, author, date and a testable hypothesis. Treated as untrusted; it can never auto-promote. *(K12-a)*
- [x] **LLM budget caps** per day and month, with a usage log and a deterministic fallback. *(K12-b)*

## K13: Replay, line alerts, compare (P3)
- [x] **Replay mode** hides future candles; practice outcomes are labelled separately. *(K13-a)*
- [x] **Line alerts** (touch or close) with expiry and dedupe, informational only. *(K13-b)*
- [ ] Compare a second symbol on a separate scale (deferred: lowest value per the roadmap).

## K14: Hosting decision (P3)
- [x] **Uptime and incident baseline** from the incident table, to decide on PC vs VPS with data. *(K14-a)*
- [ ] 🔒 VPS: only if you decide after two weeks of uptime data. Needs your approval and budget.

## D1: "Data unavailable" for markets that were simply closed (Dec 2026)
- [x] **Learned trading hours** per market from its own H1 candles (`src/ingest/sessions.py`), refreshed daily.
- [x] **A closed market reads "Market closed (reopens …)"**, not "Data unavailable". Indices close nightly on Deriv,
  metals pause 22:00–23:00 UTC, FX and the USD basket shut at weekends.
- [x] **A real feed fault says what the feed said** (for example a symbol your broker doesn't list).
- [x] **Candle quality** no longer counts a learned closure as a gap. Data health shows "Markets right now".

## A: Atlas, the independent reviewer (OpenAI API), Dec 2026 (`docs/agents.md`)
- [x] **A1 Foundations:** OpenAI Responses adapter (standard library), USD caps checked before every call, append-only
  agent ledger, label-only assessment format, timestamped context packets with no account details.
- [x] **A2 Independent review:** Kora's view from her engine (free), Atlas's blind first read, then its review of the
  plan; field-by-field comparison and consolidated reasons. Agreement never upgrades anything.
- [x] **A3 Orchestrator:** every eligible setup, plus up to 6 watchlist A/B plans a day; daily review (21:30), weekly
  council (Saturday 19:30, feeds the recap), critiques of new lab births; pause after key or credit errors.
- [x] **A4 UI:** Agents page (status, spend, scorecard, side by side, notes, experiments, settings, Test), veto-mode
  second opinion on Today's cards, weekly recap section, `doctor.py` check.
- [x] **A5 Measurement:** scorecard against resolved outcomes (by verdict, veto counterfactual, blind-direction
  agreement) with a "not enough data yet" floor (20 resolved, 8 opposed).
- [ ] 🔒 Put `OPENAI_API_KEY` in your `.env`, restart Kora, run `doctor.py` (section 4).
- [ ] ⏳ Leave Atlas in shadow until the scorecard has enough resolved reviews; then decide on veto (your switch, with a reason).
- [ ] 🔒 Shared memory in Notion / Sheets for both agents: waits on your approval of the workspace and data scope (K05).

---

## Policy decisions waiting for you
- [ ] Confirm the qualification gates: 30+ outcomes, 95% lower bound > 0, profit under severe costs, both halves
  positive, drawdown ≤ 10R, worst ≤ −3R, streak < 8.
- [ ] Confirm the approval expiry (90 days) and the exception limit (30 days).
- [ ] Confirm your daily alert cap and cooldown (defaults: 4 a day, 6 h per market and direction).
- [ ] Choose the Notion workspace and Sheet, and what may be mirrored (default: no balances or account IDs).
- [ ] Confirm the RPO/RTO targets (proposed: 1 h local, 24 h offsite once set; restore within 2 h). Run `scripts/backup_kora.py --drill` once to time a real restore.
