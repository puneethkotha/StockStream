# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - 2026-08-18

Rearchitected from a micro-batch ETL into a true-streaming, backtested anomaly terminal.

### Added
- RisingWave single-node as the stream processor and serving store over the Postgres wire.
- Event-time incremental materialized views: VWAP, SMA, rolling realized volatility, per-minute feature grid, and a 5-minute hop VWAP with `WATERMARK` + `EMIT ON WINDOW CLOSE` (`sql/`). Verified equal to a numpy/pandas reference to ~1e-11.
- Drift-adaptive online detector (`detector/`): robust z-score / MAD band, River Half-Space Trees, ADWIN + Page-Hinkley drift with fast re-baselining; live sidecar writing an `anomalies` table with exactly-once coverage (crash/resume leaves no duplicate, no gap).
- Reproducible benchmark suite (`bench/`): deterministic labeled corpus generator, static baseline, MV correctness check, engine-latency probe, and a range-based backtest. Result: adaptive detector fires 10x fewer false alerts than the static baseline at higher recall and near-double precision.
- Client-side replay demo on GitHub Pages (`docs/demo/`) driven by a recorded event log; FastAPI read API (`api/`); live-VM deploy (`deploy/` Compose + Caddy).

### Changed
- Replaced Redpanda for the Kafka broker (no Zookeeper); topic names and the 4-partition layout are unchanged so the producer contract holds.
- Corrected the landing page's unsupported "10K+ events/sec" / "<100ms" claims to measured figures (p50 18 ms / p95 27 ms engine ingest->feature; 10x fewer false alerts).

### Removed
- Apache Spark Structured Streaming consumer (`consumer/consumer.py`), the Spark master/worker/submit services, and the Spark Postgres driver.
- InfluxDB writer and service; the standalone PostgreSQL and Grafana services. Nine containers collapse to four processes.

## [1.0.0] - 2025-03-10

### Added
- Product landing page for GitHub Pages (professional, minimalistic design)
- Centralized logging module (`logs/logger.py`)
- `pyproject.toml` for modern Python packaging
- Version-pinned requirements for reproducible builds
- GitHub Actions workflow for GitHub Pages deployment

### Changed
- Enhanced requirements.txt with version constraints
