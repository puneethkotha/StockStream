-- Phase 3: the detector's output sink. One row per (symbol, window) carrying the
-- decision and the drawn adaptive band, so the UI can render the band, the static
-- reference, and the anomaly markers directly from RisingWave over the pg wire.
--
-- Primary key (stock, ts) makes the row idempotent per window: the detector
-- resumes from max(ts) after a restart, so a kill mid-stream leaves no duplicate
-- and no gap across the boundary.
CREATE TABLE IF NOT EXISTS anomalies (
    ts             TIMESTAMPTZ,
    stock          VARCHAR,
    close          DOUBLE PRECISION,
    log_ret        DOUBLE PRECISION,
    z              DOUBLE PRECISION,   -- EW-band z-score
    robust_z       DOUBLE PRECISION,   -- MAD-based robust z (primary)
    hst_score      DOUBLE PRECISION,   -- Half-Space Trees score (corroborating)
    band_lo        DOUBLE PRECISION,
    band_hi        DOUBLE PRECISION,
    rvol_5m        DOUBLE PRECISION,
    static_fired   BOOLEAN,            -- shipped 5%/3% single-bar rules on the same row
    adaptive_fired BOOLEAN,            -- drift-adaptive ensemble decision
    drift_flag     BOOLEAN,
    PRIMARY KEY (stock, ts)
);
