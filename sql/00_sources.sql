-- Phase 1: ingest the Kafka stream into RisingWave with event-time semantics.
--
-- Event time is the bar's own timestamp (`date`), not arrival time, so replaying
-- a recorded log produces identical windows to a live feed. The WATERMARK bounds
-- lateness: a window closes 2 minutes after its logical end; bars later than that
-- are dropped (and countable), never merged into a closed window.
--
-- We use CREATE TABLE (not CREATE SOURCE) with the Kafka connector: a table
-- persists ingested rows in RisingWave's durable state, which (a) makes
-- `SELECT count(*)` exact for the ingestion check, (b) lets the detector/UI
-- query raw bars, and (c) is what provides exactly-once state across restarts.

CREATE TABLE IF NOT EXISTS raw_bars (
    stock   VARCHAR,
    date    TIMESTAMPTZ,
    open    DOUBLE PRECISION,
    high    DOUBLE PRECISION,
    low     DOUBLE PRECISION,
    close   DOUBLE PRECISION,
    volume  DOUBLE PRECISION,
    WATERMARK FOR date AS date - INTERVAL '2' MINUTE
)
APPEND ONLY
WITH (
    connector = 'kafka',
    topic = 'real-time-stock-prices',
    properties.bootstrap.server = 'redpanda:9092',
    scan.startup.mode = 'earliest'
) FORMAT PLAIN ENCODE JSON;

-- Static stock metadata folded into RisingWave (replaces the standalone
-- PostgreSQL service). Populated out-of-band; kept here so the schema travels
-- with the pipeline.
CREATE TABLE IF NOT EXISTS stock_info (
    entry_date        DATE,
    symbol            VARCHAR,
    short_name        VARCHAR,
    long_name         VARCHAR,
    industry          VARCHAR,
    sector            VARCHAR,
    market_cap        DOUBLE PRECISION,
    forward_pe        DOUBLE PRECISION,
    trailing_pe       DOUBLE PRECISION,
    currency          VARCHAR,
    fifty_two_wk_high DOUBLE PRECISION,
    fifty_two_wk_low  DOUBLE PRECISION,
    fifty_day_avg     DOUBLE PRECISION,
    exchange          VARCHAR,
    short_ratio       DOUBLE PRECISION,
    PRIMARY KEY (symbol, entry_date)
);
