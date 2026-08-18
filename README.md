# StockStream

[![Deploy](https://github.com/puneethkotha/StockStream/actions/workflows/pages.yml/badge.svg)](https://github.com/puneethkotha/StockStream/actions/workflows/pages.yml)
[Product site](https://puneethkotha.github.io/StockStream/) &middot; [Live replay demo](https://puneethkotha.github.io/StockStream/demo/)

A true-streaming market anomaly terminal: event-time incremental materialized
views (RisingWave) feeding a drift-adaptive online anomaly detector (River),
backtested against a static-threshold baseline on labeled market events.

## What it does

- Ingests OHLCV bars over the Kafka API (Redpanda) into RisingWave.
- Computes **VWAP, moving averages, and rolling realized volatility** as
  incremental materialized views keyed on the bar's own event time, with a
  watermark and `EMIT ON WINDOW CLOSE`.
- Replaces four static single-bar thresholds with a **per-symbol drift-adaptive
  detector**: a robust z-score / MAD band (primary), Half-Space Trees
  (corroborating), and ADWIN + Page-Hinkley drift detection that re-baselines
  after a regime change.
- Ships a **reproducible backtest** and a **client-side replay demo** (GitHub
  Pages, no backend).

RisingWave is both the stream processor and the serving store over the Postgres
wire, so the previous nine-container stack (a broker + coordinator, a
master/worker/submit micro-batch trio, a separate time-series database, a
relational database, and Grafana) collapses to four long-lived processes:
Redpanda, RisingWave, the detector, and the UI/API.

## Architecture

```
 yfinance / recorded      Redpanda          RisingWave (single node)           Python detector          terminal UI
   event log (replay)  ->  Kafka API  ->  raw_bars  ->  features MV      ->    robust z / MAD       ->  live: features +
                                          WATERMARK      VWAP / SMA / rvol       + Half-Space Trees        anomalies over pg-wire
                                          (event time)   EMIT ON WINDOW CLOSE    ADWIN / Page-Hinkley
                                                              |                         |
                                                              +----- anomalies table <--+  ->  GitHub Pages replay (client-side)
```

Event time is the bar timestamp, so replaying a recorded log produces identical
windows to a live feed. The detector is a thin sidecar: RisingWave owns the
deterministic incremental features, River owns the adaptive statistics.

## Evidence (real runs)

Every number below is reproducible from the committed corpus with one command.

**Materialized-view correctness** (`bench/verify_mv.py`, vs a numpy/pandas
reference, `np.isclose` rtol 1e-6 / atol 1e-9):

| view | worst error |
|---|---|
| SMA 5m / 20m | rel ~2e-15 |
| VWAP 5m | rel ~5e-15 |
| rolling volatility 5m | abs 7.7e-11 (rel 1.1e-12) |
| volume mean/std 20 | exact |
| hop VWAP (EMIT ON WINDOW CLOSE) | rel 4.9e-16 over 11,741 windows |

42 hop windows were correctly held back by the 2-minute watermark.

**Backtest, adaptive vs static** (`bench/backtest.py`, range-based
precision/recall on 17 labeled events across 6 symbols / 5 trading days):

```
                     recall  precision  false alerts/day    F1
static (5%/3%)         0.53       0.45          6.0         0.49
adaptive               0.76       0.88          0.6         0.82
```

The adaptive detector fires **10x fewer false alerts** than the static baseline,
at **higher recall** and near-double precision — it dominates the baseline on
every axis. The static rules also miss overnight gaps entirely (their single-bar
open/close comparison cannot see a cross-bar move). AUC-PR over the primary
robust-z sweep is 0.15, pulled down by deliberately near-noise-floor events.

**Engine latency** (`bench/measure_latency.py`, ingest -> feature visible over
120 bars): p50 17.7 ms, p95 27.1 ms (produce -> `raw_bars` p50 8.1 ms). This is
engine latency; the live yfinance producer's 3-second poll of 15-minute bars is a
separate source property.

**Exactly-once coverage** (`bench/restart_test.sh`): after deleting 4,680 tail
rows to simulate a crash, the detector resumes from its last `(ts, stock)` and
refills — final 11,700 rows, 11,700 distinct keys (no duplicate), 0 gap.

## Quick start

```bash
# 1. Start the streaming stack (Redpanda + RisingWave)
docker compose up -d redpanda risingwave
docker compose run --rm redpanda-init          # create topics (4 partitions)

# 2. Build the bench/detector image
docker compose build producer                  # image: ss_bench

# 3. Create sources, feature MVs, and the anomalies table
for f in 00_sources 10_features 20_anomalies; do
  docker run --rm --network stockstream_ss -v "$PWD/sql:/sql" ss_bench \
    psql -h risingwave -p 4566 -U root -d dev -f /sql/$f.sql
done

# 4. Feed the recorded corpus (or run the live producer via the "live" profile)
docker run --rm --network stockstream_ss -v "$PWD/bench:/work" \
  -e KAFKA_BOOTSTRAP=redpanda:9092 ss_bench python /work/feed_kafka.py

# 5. Run the detector sidecar (writes the anomalies table)
docker run --rm --network stockstream_ss -v "$PWD:/repo" -w /repo \
  -e PYTHONPATH=/repo -e REPO=/repo -e RW_HOST=risingwave ss_bench \
  python detector/service.py
```

Reproduce the evidence:

```bash
docker run --rm --network stockstream_ss -v "$PWD/bench:/work" -e RW_HOST=risingwave ss_bench python /work/verify_mv.py
docker run --rm -v "$PWD:/repo" -w /repo -e PYTHONPATH=/repo ss_bench python bench/backtest.py
NET=stockstream_ss bash bench/restart_test.sh
```

Open the replay demo (no backend): `python -m http.server 8000 --directory docs`
then visit `http://localhost:8000/demo/`.

## Live deployment

`deploy/docker-compose.yml` + `deploy/Caddyfile` run the full pipeline behind
Caddy (TLS) on one small always-on VM. Streaming pipelines do not scale-to-zero
cleanly, so a fixed ~$5/month VM (e.g. Hetzner CX22) is the honest cost floor for
"always live". The zero-infra alternative is the GitHub Pages replay, which needs
no server.

```bash
DOMAIN=stream.example.com docker compose -f deploy/docker-compose.yml up -d --build
```

The read API (`api/main.py`, FastAPI over the RisingWave pg-wire) serves
`/features/{symbol}`, `/anomalies/{symbol}`, `/backtest`, and a
`/ws/anomalies/{symbol}` WebSocket.

## Why RisingWave over Flink

The analytics here are windowed incremental aggregations plus a served result set
— exactly RisingWave's shape. It is Postgres-wire compatible and unifies stream
processing with low-latency serving, removing both the micro-batch engine and the
separate time-series store; event time is handled with a `WATERMARK` clause and
`EMIT ON WINDOW CLOSE`. Flink remains the right tool for complex event processing
(`MATCH_RECOGNIZE`) and custom JVM operators — neither of which this workload
needs.

## Repo layout

```
sql/          00_sources.sql, 10_features.sql, 20_anomalies.sql
detector/     drift-adaptive detector (River) + live sidecar service
bench/        corpus generator, baseline, MV verification, backtest, demo builder
api/          FastAPI read layer over the RisingWave pg-wire
deploy/       Compose + Caddy for a live VM
docs/         landing page + client-side replay demo (GitHub Pages)
producer/     yfinance producer (unchanged data contract)
```

## Data note

The corpus (`bench/replay_corpus.jsonl`, regenerate with
`bench/generate_corpus.py`) is deterministic and synthetic: yfinance only serves
a short trailing window of intraday history, so a labeled corpus of specific past
earnings gaps, drawdowns, and halts cannot be pulled on demand. The bars are
generated with realistic per-symbol volatility heterogeneity and injected labeled
events; every metric above is a real measurement over that corpus.
