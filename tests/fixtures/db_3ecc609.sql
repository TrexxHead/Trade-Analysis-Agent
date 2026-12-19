BEGIN TRANSACTION;
CREATE TABLE agent_assessments (
    assessment_id TEXT PRIMARY KEY, at TEXT NOT NULL, run_id TEXT, job TEXT NOT NULL, agent TEXT NOT NULL, phase TEXT NOT NULL,
    code TEXT, signal_id TEXT, decision_id TEXT, verdict TEXT, direction TEXT, payload_json TEXT NOT NULL
);
CREATE TABLE agent_notes (
    note_id TEXT PRIMARY KEY, at TEXT NOT NULL, job TEXT NOT NULL, subject TEXT, period TEXT, run_id TEXT,
    payload_json TEXT NOT NULL
);
CREATE TABLE agent_reviews (
    review_id TEXT PRIMARY KEY, at TEXT NOT NULL, code TEXT NOT NULL, signal_id TEXT UNIQUE, decision_id TEXT,
    decision_status TEXT, setup TEXT, direction TEXT, mode TEXT NOT NULL, atlas_available INTEGER NOT NULL,
    kora_id TEXT, atlas_blind_id TEXT, atlas_review_id TEXT, agreement_json TEXT, consolidated_json TEXT,
    would_veto INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE agent_runs (
    run_id TEXT PRIMARY KEY, at TEXT NOT NULL, job TEXT NOT NULL, agent TEXT NOT NULL, provider TEXT, model TEXT,
    status TEXT NOT NULL, error_kind TEXT, error TEXT, input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
    cost_usd REAL, prompt_hash TEXT
);
CREATE TABLE alerts_sent (
    dedupe_key TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
CREATE TABLE analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    created_at TEXT NOT NULL,
    cycle_id TEXT NOT NULL,
    bias TEXT, confidence REAL, opportunity REAL,
    report_json TEXT NOT NULL
);
CREATE TABLE decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    code TEXT,
    action TEXT NOT NULL,
    tone TEXT NOT NULL,          -- g (setup) / a (watch) / r (skip) / b (system)
    confidence REAL,
    explanation TEXT NOT NULL,
    analysis_id INTEGER
);
CREATE TABLE exp_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, at TEXT NOT NULL, family TEXT, param_hash TEXT NOT NULL,
    origin TEXT, stage TEXT NOT NULL, status TEXT NOT NULL, reasons_json TEXT, results_json TEXT, params_json TEXT
);
CREATE TABLE exp_holdout_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, run_id TEXT, code TEXT NOT NULL, tf TEXT NOT NULL,
    family TEXT NOT NULL, param_hash TEXT, window_from TEXT NOT NULL, window_to TEXT NOT NULL, prior_looks INTEGER NOT NULL
);
CREATE TABLE exp_runs (
    run_id TEXT PRIMARY KEY, kind TEXT NOT NULL, code TEXT, tf TEXT, started_at TEXT NOT NULL, seed INTEGER,
    bars INTEGER, dataset TEXT, engine_version TEXT, costs_json TEXT, windows_json TEXT, trials INTEGER, summary_json TEXT
);
CREATE TABLE exp_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT, added_at TEXT NOT NULL, url TEXT NOT NULL, author TEXT, published TEXT,
    title TEXT, market TEXT, hypothesis TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', experiment_id TEXT,
    status_note TEXT, updated_at TEXT
);
CREATE TABLE fb_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, remote_key TEXT NOT NULL, capture_id TEXT,
    payload_json TEXT NOT NULL, received_at TEXT NOT NULL, result TEXT NOT NULL, note TEXT,
    UNIQUE (source, remote_key)
);
CREATE TABLE fb_items (
    capture_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, origin TEXT NOT NULL, category TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'low', rating INTEGER, note TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT 'general', target_id TEXT, code TEXT, signal_id TEXT, page TEXT,
    status TEXT NOT NULL DEFAULT 'new', experiment_id TEXT, updated_at TEXT NOT NULL
);
INSERT INTO "fb_items" VALUES('fb_c960855e1859','2026-12-16T14:00:00+00:00','hub','helpful','low',NULL,'old note before links existed','decision','172a77ccd9774c088bb093cf333832ac','XAUUSD','ec4696f615070056',NULL,'new',NULL,'2026-12-16T14:00:00+00:00');
CREATE TABLE fb_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL, destination TEXT NOT NULL, capture_id TEXT,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', last_error TEXT, sent_at TEXT, remote_id TEXT,
    UNIQUE (event_key, destination)
);
CREATE TABLE fb_revisions (
    rev_id INTEGER PRIMARY KEY AUTOINCREMENT, capture_id TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL,
    origin TEXT NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT, why TEXT
);
CREATE TABLE gov_decisions (
    decision_id TEXT PRIMARY KEY,
    signal_id TEXT REFERENCES gov_signals(signal_id),
    code TEXT NOT NULL, scope TEXT,
    status TEXT NOT NULL, reasons_json TEXT NOT NULL,
    evaluated_at TEXT NOT NULL, expires_at TEXT,
    account_mode TEXT, data_asof TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL,
    supersedes_id TEXT, alerted INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "gov_decisions" VALUES('172a77ccd9774c088bb093cf333832ac','ec4696f615070056','XAUUSD','trend_pullback|XAUUSD','ELIGIBLE_FOR_REVIEW','[]','2026-12-16T14:00:00+00:00','2026-12-16T15:00:00+00:00','live','2026-12-16T14:00:00+00:00','P1-2026.12','sim-1.0',NULL,0);
INSERT INTO "gov_decisions" VALUES('989396c234d7435c9f049deb0e3d8e0c','f0953bb777c5511d','XAUUSD','trend_pullback|XAUUSD','ELIGIBLE_FOR_REVIEW','[]','2026-12-16T14:00:00+00:00','2026-12-16T15:00:00+00:00','live','2026-12-16T14:00:00+00:00','P1-2026.12','sim-1.0',NULL,0);
CREATE TABLE gov_incidents (
    incident_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, severity TEXT NOT NULL,
    started_at TEXT NOT NULL, detected_at TEXT NOT NULL, resolved_at TEXT, detail TEXT, resolution TEXT
);
CREATE TABLE gov_instruments (
    code TEXT PRIMARY KEY, symbol TEXT, aliases_json TEXT, asset_class TEXT, session_tz TEXT, hours TEXT,
    feeds_json TEXT, digits INTEGER, updated_at TEXT NOT NULL
);
CREATE TABLE gov_lifecycle_events (
    event_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,                 -- '<setup key>|<instrument code>'
    version_id TEXT,
    kind TEXT NOT NULL,                  -- transition | exception | exception_revoked | migration
    from_state TEXT, to_state TEXT,
    actor TEXT NOT NULL,                 -- 'user' (a person, via the hub) or 'kora' (automatic, suppress-only)
    reason TEXT NOT NULL,
    evidence_json TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL,
    created_at TEXT NOT NULL, expires_at TEXT
);
INSERT INTO "gov_lifecycle_events" VALUES('9b3abf7f2ece42a28e571da1a3240d5e','trend_pullback|XAUUSD','trend_pullback@730ef1528d','transition','SHADOW','QUALIFIED','kora','evidence passed every qualification gate; awaiting your review','{"n": 42, "mean_net_r": 0.8500000000000001, "ci95_lo": 0.43036020091558325, "ci95_hi": 1.269639799084417, "mean_severe_r": 0.7499999999999999, "max_drawdown_r": 1.05, "worst_r": -1.05, "loss_streak": 1, "first_half_mean": 0.8500000000000001, "second_half_mean": 0.8500000000000001, "legacy_incompatible": 0, "engine_version": "sim-1.0", "policy_version": "P1-2026.12", "failed": []}','P1-2026.12','sim-1.0','2026-12-16T14:00:00+00:00',NULL);
INSERT INTO "gov_lifecycle_events" VALUES('a155b8ab3bbf4661a7ea1652d4fd146d','trend_pullback|XAUUSD','trend_pullback@730ef1528d','transition','QUALIFIED','APPROVED','user','reviewed the forward record','{"n": 42, "mean_net_r": 0.8500000000000001, "ci95_lo": 0.43036020091558325, "ci95_hi": 1.269639799084417, "mean_severe_r": 0.7499999999999999, "max_drawdown_r": 1.05, "worst_r": -1.05, "loss_streak": 1, "first_half_mean": 0.8500000000000001, "second_half_mean": 0.8500000000000001, "legacy_incompatible": 0, "engine_version": "sim-1.0", "policy_version": "P1-2026.12", "failed": []}','P1-2026.12','sim-1.0','2026-12-16T14:00:00+00:00','2027-03-16T14:00:00+00:00');
CREATE TABLE gov_scan_stats (
    cycle_id TEXT PRIMARY KEY, at TEXT NOT NULL, counts_json TEXT NOT NULL, seconds REAL
);
CREATE TABLE gov_signals (
    signal_id TEXT PRIMARY KEY,
    signal_key TEXT NOT NULL,
    scope TEXT NOT NULL, version_id TEXT,
    code TEXT NOT NULL, timeframe TEXT, direction TEXT NOT NULL, entry_type TEXT,
    entry REAL, stop REAL, tp1 REAL, tp2 REAL, planned_r REAL,
    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, valid_until TEXT,
    data_asof TEXT, quote_asof TEXT, source TEXT, account_mode TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL, feature_schema_version TEXT NOT NULL,
    context_json TEXT
);
INSERT INTO "gov_signals" VALUES('ec4696f615070056','trend_pullback|XAUUSD|H1|long|market|1325|1320','trend_pullback|XAUUSD','trend_pullback@730ef1528d','XAUUSD','H1','long','market',2650.0,2640.0,2670.0,2680.0,2.0,'2026-12-16T14:00:00+00:00','2026-12-16T14:00:00+00:00','2026-12-16T15:00:00+00:00','2026-12-16T14:00:00+00:00','2026-12-16T13:59:40+00:00','mt5','live','P1-2026.12','sim-1.0','ctx-1','{"feature_schema_version": "ctx-1", "features": {}, "bias": null, "alignment": null, "regime": null, "adx": null, "volatility": null, "atr_pct": null, "rule_score": null, "confidence_score": 72, "grade": null, "fit": null, "price": null, "bar_closed": null, "forming_excluded": null, "feed": {"source": "mt5", "fallback": false, "account_mode": "live"}, "sizing": {"tradable": true, "reason": null, "lots": null, "risk_usd": null}, "missing": ["adx", "adx", "asia", "atr_pct", "bias", "htf_agree", "limit_entry", "london", "new_york", "price", "regime", "rr1", "rsi_side", "rule_score", "rule_score", "squeeze", "stop_atr", "stretch", "trend_agree", "volatility", "volatility"]}');
INSERT INTO "gov_signals" VALUES('f0953bb777c5511d','trend_pullback|XAUUSD|H1|short|market|1325|1330','trend_pullback|XAUUSD','trend_pullback@730ef1528d','XAUUSD','H1','short','market',2650.0,2660.0,2630.0,2620.0,2.0,'2026-12-16T14:00:00+00:00','2026-12-16T14:00:00+00:00','2026-12-16T15:00:00+00:00','2026-12-16T14:00:00+00:00','2026-12-16T13:59:40+00:00','deriv','live','P1-2026.12','sim-1.0','ctx-1','{"feature_schema_version": "ctx-1", "features": {}, "bias": null, "alignment": null, "regime": null, "adx": null, "volatility": null, "atr_pct": null, "rule_score": null, "confidence_score": 72, "grade": null, "fit": null, "price": null, "bar_closed": null, "forming_excluded": null, "feed": {"source": "deriv", "fallback": false, "account_mode": "live"}, "sizing": {"tradable": true, "reason": null, "lots": null, "risk_usd": null}, "missing": ["adx", "adx", "asia", "atr_pct", "bias", "htf_agree", "limit_entry", "london", "new_york", "price", "regime", "rr1", "rsi_side", "rule_score", "rule_score", "squeeze", "stop_atr", "stretch", "trend_agree", "volatility", "volatility"]}');
CREATE TABLE gov_spread_obs (
    code TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL, bid REAL, ask REAL, spread REAL NOT NULL,
    PRIMARY KEY (code, at, source)
) WITHOUT ROWID;
CREATE TABLE gov_strategy_versions (
    version_id TEXT PRIMARY KEY, setup TEXT NOT NULL, rules_json TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
);
INSERT INTO "gov_strategy_versions" VALUES('trend_pullback@730ef1528d','trend_pullback','{"detector": "trend_pullback", "module": "src/analyst/setups.py", "source_hash": "730ef1528d"}','2026-12-16T14:00:00+00:00','2026-12-16T14:00:00+00:00');
CREATE TABLE gov_trade_links (
    trade_id TEXT PRIMARY KEY, signal_id TEXT NOT NULL, account_kind TEXT, method TEXT NOT NULL, matched_at TEXT NOT NULL,
    entry_diff_r REAL, minutes_after REAL
);
CREATE TABLE kora_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT UNIQUE NOT NULL,
    code TEXT NOT NULL, setup TEXT NOT NULL, setup_name TEXT, direction TEXT NOT NULL,
    grade TEXT, confidence REAL, entry_type TEXT, entry REAL, stop REAL, tp1 REAL, tp2 REAL, rr1 REAL,
    digits INTEGER, created_at TEXT NOT NULL, analysis_id INTEGER,
    status TEXT NOT NULL DEFAULT 'open', resolved_at TEXT, result_r REAL
, signal_id TEXT, engine_version TEXT, known_at TEXT, spread_at_signal REAL, atr_at_signal REAL, fill_time TEXT, fill_price REAL, exit_time TEXT, exit_reason TEXT, gross_r REAL, net_r REAL, cost_r REAL, net_r_observed REAL, net_r_severe REAL, mfe_r REAL, mae_r REAL, ambiguous INTEGER, cost_known INTEGER, outcome_json TEXT);
INSERT INTO "kora_plans" VALUES(1,'ktrend_pullback0sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T14:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T14:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(2,'ktrend_pullback1sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T15:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T15:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(3,'ktrend_pullback2sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T16:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T16:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(4,'ktrend_pullback3sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T17:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T17:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(5,'ktrend_pullback4sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T18:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T18:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(6,'ktrend_pullback5sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T19:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T19:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(7,'ktrend_pullback6sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T20:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T20:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(8,'ktrend_pullback7sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T21:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T21:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(9,'ktrend_pullback8sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T22:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T22:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(10,'ktrend_pullback9sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-17T23:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-17T23:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(11,'ktrend_pullback10sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T00:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T00:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(12,'ktrend_pullback11sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T01:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T01:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(13,'ktrend_pullback12sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T02:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T02:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(14,'ktrend_pullback13sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T03:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T03:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(15,'ktrend_pullback14sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T04:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T04:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(16,'ktrend_pullback15sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T05:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T05:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(17,'ktrend_pullback16sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T06:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T06:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(18,'ktrend_pullback17sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T07:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T07:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(19,'ktrend_pullback18sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T08:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T08:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(20,'ktrend_pullback19sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T09:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T09:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(21,'ktrend_pullback20sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T10:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T10:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(22,'ktrend_pullback21sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T11:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T11:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(23,'ktrend_pullback22sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T12:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T12:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(24,'ktrend_pullback23sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T13:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T13:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(25,'ktrend_pullback24sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T14:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T14:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(26,'ktrend_pullback25sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T15:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T15:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(27,'ktrend_pullback26sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T16:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T16:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(28,'ktrend_pullback27sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T17:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T17:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(29,'ktrend_pullback28sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T18:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T18:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(30,'ktrend_pullback29sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T19:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T19:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(31,'ktrend_pullback30sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T20:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T20:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(32,'ktrend_pullback31sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T21:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T21:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(33,'ktrend_pullback32sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T22:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T22:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(34,'ktrend_pullback33sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-18T23:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-18T23:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(35,'ktrend_pullback34sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T00:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T00:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(36,'ktrend_pullback35sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T01:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T01:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(37,'ktrend_pullback36sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T02:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T02:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(38,'ktrend_pullback37sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T03:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T03:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(39,'ktrend_pullback38sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T04:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T04:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(40,'ktrend_pullback39sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T05:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T05:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(41,'ktrend_pullback40sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T06:00:00+00:00',NULL,'won',NULL,1.8,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T06:00:00+00:00',NULL,NULL,1.8,NULL,NULL,1.7,NULL,NULL,NULL,1,NULL);
INSERT INTO "kora_plans" VALUES(42,'ktrend_pullback41sim-1.0','XAUUSD','trend_pullback',NULL,'long',NULL,NULL,'market',100.0,99.0,102.0,NULL,NULL,NULL,'2026-10-19T07:00:00+00:00',NULL,'lost',NULL,-1.05,NULL,'sim-1.0',NULL,NULL,NULL,NULL,NULL,'2026-10-19T07:00:00+00:00',NULL,NULL,-1.05,NULL,NULL,-1.1500000000000001,NULL,NULL,NULL,1,NULL);
CREATE TABLE kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO "kv" VALUES('account','{"login": 1, "type": "REAL", "equity": 1000}','2026-12-19T05:00:37.544063+00:00');
INSERT INTO "kv" VALUES('account_seen','{"at": "2026-12-16T13:59:30+00:00"}','2026-12-19T05:00:37.544517+00:00');
INSERT INTO "kv" VALUES('trained_at','"2026-12-14T14:00:00+00:00"','2026-12-19T05:00:37.544699+00:00');
INSERT INTO "kv" VALUES('calendar','[]','2026-12-16T13:00:00+00:00');
CREATE TABLE quotes (
    code TEXT PRIMARY KEY,
    bid REAL, ask REAL, price REAL,
    day_open REAL,
    updated_at TEXT NOT NULL
);
INSERT INTO "quotes" VALUES('XAUUSD',2650.0,2650.4,2650.2,NULL,'2026-12-16T13:59:40+00:00');
CREATE TABLE scan_status (
    symbol TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    direction TEXT,
    rationale TEXT,
    error TEXT
);
CREATE TABLE setup_stats (
    code TEXT NOT NULL,
    setup TEXT NOT NULL,
    direction TEXT NOT NULL,
    n INTEGER NOT NULL, wins INTEGER NOT NULL,
    avg_r REAL NOT NULL, expectancy REAL NOT NULL,
    timeframe TEXT, days INTEGER,
    trained_at TEXT NOT NULL,
    PRIMARY KEY (code, setup, direction)
);
CREATE TABLE trade_annotations (
    trade_id TEXT PRIMARY KEY REFERENCES trades(id),
    setup TEXT,
    emotion TEXT,
    notes TEXT,
    risk_amount REAL
, kora_review TEXT, details TEXT);
CREATE TABLE trade_charts (
    trade_id TEXT PRIMARY KEY,
    timeframe TEXT NOT NULL,
    candles_json TEXT NOT NULL
);
CREATE TABLE trade_flags (
    trade_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    detail TEXT,
    PRIMARY KEY (trade_id, rule_id),
    FOREIGN KEY (trade_id) REFERENCES trades(id)
);
CREATE TABLE trade_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    platform TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    order_spec_json TEXT NOT NULL,
    rationale TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_at TEXT,
    decision_note TEXT,
    executed_order_id TEXT
);
CREATE TABLE trades (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    volume REAL,
    open_time TEXT NOT NULL,
    close_time TEXT NOT NULL,
    open_price REAL,
    close_price REAL,
    pnl REAL NOT NULL,
    balance_after REAL,
    raw_json TEXT
);
CREATE INDEX idx_trades_close_time ON trades(close_time);
CREATE INDEX idx_proposals_status ON trade_proposals(status);
CREATE INDEX idx_analyses_code ON analyses(code, created_at);
CREATE INDEX idx_decisions_created ON decisions(created_at);
CREATE INDEX idx_gov_life_scope ON gov_lifecycle_events(scope, created_at);
CREATE TRIGGER gov_life_no_update BEFORE UPDATE ON gov_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'gov_lifecycle_events is append-only'); END;
CREATE TRIGGER gov_life_no_delete BEFORE DELETE ON gov_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'gov_lifecycle_events is append-only'); END;
CREATE INDEX idx_gov_sig_key ON gov_signals(signal_key, last_seen_at);
CREATE INDEX idx_gov_sig_scope ON gov_signals(scope, first_seen_at);
CREATE TRIGGER gov_sig_immutable BEFORE UPDATE ON gov_signals
WHEN NEW.signal_id IS NOT OLD.signal_id OR NEW.entry IS NOT OLD.entry OR NEW.stop IS NOT OLD.stop
  OR NEW.tp1 IS NOT OLD.tp1 OR NEW.direction IS NOT OLD.direction OR NEW.first_seen_at IS NOT OLD.first_seen_at
  OR NEW.scope IS NOT OLD.scope OR NEW.context_json IS NOT OLD.context_json OR NEW.valid_until IS NOT OLD.valid_until
BEGIN SELECT RAISE(ABORT, 'gov_signals rows are immutable (only last_seen_at may change)'); END;
CREATE TRIGGER gov_sig_no_delete BEFORE DELETE ON gov_signals
BEGIN SELECT RAISE(ABORT, 'gov_signals is append-only'); END;
CREATE INDEX idx_gov_dec_sig ON gov_decisions(signal_id, evaluated_at);
CREATE INDEX idx_gov_dec_code ON gov_decisions(code, evaluated_at);
CREATE INDEX idx_gov_dec_status ON gov_decisions(status, evaluated_at);
CREATE TRIGGER gov_dec_no_delete BEFORE DELETE ON gov_decisions
BEGIN SELECT RAISE(ABORT, 'gov_decisions is append-only'); END;
CREATE TRIGGER gov_dec_immutable BEFORE UPDATE ON gov_decisions
WHEN NEW.status IS NOT OLD.status OR NEW.reasons_json IS NOT OLD.reasons_json OR NEW.evaluated_at IS NOT OLD.evaluated_at
BEGIN SELECT RAISE(ABORT, 'gov_decisions rows are immutable (only the alerted flag may be set)'); END;
CREATE TRIGGER gov_ver_immutable BEFORE UPDATE ON gov_strategy_versions
WHEN NEW.version_id IS NOT OLD.version_id OR NEW.rules_json IS NOT OLD.rules_json OR NEW.first_seen_at IS NOT OLD.first_seen_at
BEGIN SELECT RAISE(ABORT, 'gov_strategy_versions rows are immutable (only last_seen_at may change)'); END;
CREATE TRIGGER gov_ver_no_delete BEFORE DELETE ON gov_strategy_versions
BEGIN SELECT RAISE(ABORT, 'gov_strategy_versions is append-only'); END;
CREATE INDEX idx_gov_inc_open ON gov_incidents(kind, key, resolved_at);
CREATE TRIGGER gov_inc_immutable BEFORE UPDATE ON gov_incidents
WHEN NEW.kind IS NOT OLD.kind OR NEW.key IS NOT OLD.key OR NEW.started_at IS NOT OLD.started_at
  OR NEW.detected_at IS NOT OLD.detected_at OR NEW.detail IS NOT OLD.detail OR OLD.resolved_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'gov_incidents: only an open incident may be resolved'); END;
CREATE TRIGGER gov_inc_no_delete BEFORE DELETE ON gov_incidents
BEGIN SELECT RAISE(ABORT, 'gov_incidents is append-only'); END;
CREATE TRIGGER gov_spr_immutable BEFORE UPDATE ON gov_spread_obs
BEGIN SELECT RAISE(ABORT, 'gov_spread_obs is append-only'); END;
CREATE TRIGGER gov_link_immutable BEFORE UPDATE ON gov_trade_links
BEGIN SELECT RAISE(ABORT, 'gov_trade_links is append-only'); END;
CREATE INDEX idx_plans_status ON kora_plans(status);
CREATE INDEX idx_fb_status ON fb_items(status, created_at);
CREATE TRIGGER fb_items_original BEFORE UPDATE ON fb_items
WHEN NEW.capture_id IS NOT OLD.capture_id OR NEW.created_at IS NOT OLD.created_at OR NEW.origin IS NOT OLD.origin
  OR NEW.note IS NOT OLD.note OR NEW.target_kind IS NOT OLD.target_kind OR NEW.target_id IS NOT OLD.target_id
  OR NEW.signal_id IS NOT OLD.signal_id OR NEW.rating IS NOT OLD.rating
BEGIN SELECT RAISE(ABORT, 'fb_items: the original capture is immutable - change it through a revision'); END;
CREATE TRIGGER fb_items_no_delete BEFORE DELETE ON fb_items
BEGIN SELECT RAISE(ABORT, 'fb_items is append-only'); END;
CREATE INDEX idx_fb_rev ON fb_revisions(capture_id, rev_id);
CREATE TRIGGER fb_rev_immutable BEFORE UPDATE ON fb_revisions
BEGIN SELECT RAISE(ABORT, 'fb_revisions is append-only'); END;
CREATE TRIGGER fb_rev_no_delete BEFORE DELETE ON fb_revisions
BEGIN SELECT RAISE(ABORT, 'fb_revisions is append-only'); END;
CREATE INDEX idx_fb_out ON fb_outbox(status, next_at);
CREATE TRIGGER fb_inbox_no_delete BEFORE DELETE ON fb_inbox
BEGIN SELECT RAISE(ABORT, 'fb_inbox is append-only'); END;
CREATE TRIGGER agent_runs_ro BEFORE UPDATE ON agent_runs BEGIN SELECT RAISE(ABORT, 'agent_runs is append-only'); END;
CREATE TRIGGER agent_runs_nd BEFORE DELETE ON agent_runs BEGIN SELECT RAISE(ABORT, 'agent_runs is append-only'); END;
CREATE INDEX agent_assess_sig ON agent_assessments (signal_id);
CREATE TRIGGER agent_assess_ro BEFORE UPDATE ON agent_assessments BEGIN SELECT RAISE(ABORT, 'agent_assessments is append-only'); END;
CREATE TRIGGER agent_assess_nd BEFORE DELETE ON agent_assessments BEGIN SELECT RAISE(ABORT, 'agent_assessments is append-only'); END;
CREATE TRIGGER agent_reviews_ro BEFORE UPDATE ON agent_reviews BEGIN SELECT RAISE(ABORT, 'agent_reviews is append-only'); END;
CREATE TRIGGER agent_reviews_nd BEFORE DELETE ON agent_reviews BEGIN SELECT RAISE(ABORT, 'agent_reviews is append-only'); END;
CREATE TRIGGER agent_notes_ro BEFORE UPDATE ON agent_notes BEGIN SELECT RAISE(ABORT, 'agent_notes is append-only'); END;
CREATE TRIGGER agent_notes_nd BEFORE DELETE ON agent_notes BEGIN SELECT RAISE(ABORT, 'agent_notes is append-only'); END;
CREATE INDEX idx_exp_c_run ON exp_candidates(run_id);
CREATE INDEX idx_exp_c_fam ON exp_candidates(family, at);
CREATE TRIGGER exp_c_immutable BEFORE UPDATE ON exp_candidates
BEGIN SELECT RAISE(ABORT, 'exp_candidates is append-only'); END;
CREATE INDEX idx_exp_h ON exp_holdout_log(code, tf, family);
CREATE TRIGGER exp_h_immutable BEFORE UPDATE ON exp_holdout_log
BEGIN SELECT RAISE(ABORT, 'exp_holdout_log is append-only'); END;
CREATE TRIGGER exp_h_no_delete BEFORE DELETE ON exp_holdout_log
BEGIN SELECT RAISE(ABORT, 'exp_holdout_log is append-only'); END;
CREATE TRIGGER exp_src_claim_fixed BEFORE UPDATE OF url, author, published, title, market, hypothesis, added_at
ON exp_sources BEGIN SELECT RAISE(ABORT, 'a source''s original claim is never edited'); END;
CREATE TRIGGER exp_src_no_delete BEFORE DELETE ON exp_sources
BEGIN SELECT RAISE(ABORT, 'exp_sources keeps every source'); END;
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('kora_plans',42);
COMMIT;
