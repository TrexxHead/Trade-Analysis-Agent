# Feed speed, data use and all Deriv markets (Dec 31, 2026)

The user reported that Kora's prices lagged and the feed chip's "ms" figure was very high. Everything below was
measured in the build container against **Deriv's live public feed** (no MT5 exists there). Nothing here was measured
on the user's PC.

## What the "ms" was

The chip showed `latency_ms`. On Deriv it was the round trip of the last candle request; on MT5 it was how long the last
read of the terminal took. It was never the age of the prices, which is what lag means. The chip now says how old the
prices are ("live" within 6 s, else "updated N s/min ago"). Settings still shows the read time.

## Causes found

| Cause | Effect | Fix |
|---|---|---|
| `mt5_local.tick()` slept up to 3 s (10 × 0.3 s) for **every** market with no price (closed, or not on this account), on every 2 s feed tick | With a few closed markets the 2 s feed took 10–30 s a round: the main cause on the PC (MT5) | No sleep: it asks MT5 to add the symbol at most once a minute and moves on (`tests/test_feed_speed.py`) |
| The feed read or streamed **every** catalogue market, watched or not | Wasted reads and data | Only the *live set*: the scan list, open positions, open paper trades, active line alerts and charts viewed in the last 15 min |
| MT5 candle reads ran inside the async loop | The feed froze while a scan read history | Moved to a worker thread |
| Each scan re-downloaded the full history of every timeframe | 0.8 MB a scan on Deriv | Incremental candles (`src/ingest/history.py`): the store first, then only the bars since |
| A long scan held up feed writes | Prices froze during scans | The scan writes the feed between markets when one is due |
| Charts re-downloaded history on every open | Slow charts | Same incremental store |

## Measured on Deriv's feed (5-market watchlist)

| | Before | After |
|---|---|---|
| Candle data per scan | 815 kB, 25 requests (9,400 bars asked) | first scan with an empty store: the same; every later scan: **12 kB**, 25 requests (75 bars) |
| Candle data per day (96 scans) | ≈ 79 MB | ≈ 1.2 MB |
| Live price streams | all 24 catalogue markets: 0.7 MB per 150 s (≈ 400 MB a day) | the 5 in use: 0.2 MB per 165 s (≈ 105 MB a day) |
| Longest gap between feed writes during a scan | 3.5 s | 3.0 s (none over 5 s; target 2 s) |
| Scan duration | 2.1 s | 1.3 s (incremental) |

Sizes are of the decoded messages. Deriv's socket uses compression (`permessage-deflate`), so the network carries less
than these figures, before and after alike.

## All Deriv markets

- `config/deriv_markets.json`: the 95 markets Deriv's public API listed on Dec 31, 2026 (forex 25, metals 4, stock indices
  12, crypto 2, synthetics 52). The service re-reads the list daily (kv `deriv_catalog`). `config/instruments.yaml` keeps
  its 24 hand-checked markets; the other 71 are generated (`src/ingest/catalog.py`).
- History for all of them: H1 (400 bars), H4 (300) and D1 (220), refreshed hourly, 6 requests a minute on a separate
  connection (`src/ingest/allmarkets.py`). Measured: first fill **6.9 MB in 139 s, 0 errors**; one refresh of all 285
  series **345 kB**; ≈ 3 MB a day after that.
- Live prices still stream only for the live set, so adding markets to the catalogue costs nothing until one is used.

## Dashboard

| Page (3,000 trades, sandbox) | HTML before | gzip after |
|---|---|---|
| Today | 59 kB | 10 kB |
| Dashboard | 131 kB | 37 kB |
| Charts | 78 kB | 19 kB |
| Journal | 1,259 kB | 39 kB |
| Chart candles (`/api/chart`, H1) | 527 kB | 63 kB |
| `chart.js` / `kora.css` | 53 / 55 kB | 15 / 11 kB |

`/api/live` (every 2 s per open tab) no longer re-reads every trade when none was added: 18 ms → about 5 ms with
3,000 trades.

## Storage

`analyses` (≈ 15 kB per market per scan) kept every scan for 30 days: ≈ 225 MB for 5 markets. Now every scan for
3 days, then the first of each hour per market, and any scan a plan or decision points at (`tests/test_storage_trim.py`).
The candle store grows with the history kept for all markets (≈ 12 MB after the first fill).

## Not measured / still to check on the PC

- The MT5 fix is tested against a stand-in terminal only. After the update, the chip should read "live" while MT5 is open.
- Data per day on the PC depends on which source runs (MT5 reads the local terminal; Deriv is only the fallback and the
  all-markets history).
