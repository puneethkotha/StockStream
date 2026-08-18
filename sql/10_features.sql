-- Phase 2: incremental feature materialized views (the analytics the pipeline
-- never had). Everything below is maintained incrementally by RisingWave as new
-- bars arrive; nothing is recomputed per batch.
--
-- Two representations, both event-time (ordered by the bar timestamp `date`):
--   * returns_1m + features : per-minute grid via bounded OVER windows. This is
--     what the detector, the UI, and the backtest consume (1-minute resolution,
--     5-/20-bar rolling stats).
--   * vwap_5m_hop           : a 5-minute hopping window with WATERMARK-driven
--     EMIT ON WINDOW CLOSE - the event-time windowing showcase. A window's row
--     appears only once the watermark (date - 2 min) passes window_end, so late
--     bars cannot mutate a closed window.

-- Per-bar log return, event-time ordered per symbol. Halt bars (frozen price)
-- yield log_ret = 0; the resume bar yields the jump. OHLCV carried through so the
-- static rules can run on the identical feature rows the detector sees.
CREATE MATERIALIZED VIEW returns_1m AS
SELECT
    stock,
    date AS ts,
    open, high, low, close, volume,
    ln(close / nullif(lag(close) OVER (PARTITION BY stock ORDER BY date), 0)) AS log_ret
FROM raw_bars
WHERE close IS NOT NULL AND close > 0;

-- Per-minute feature grid. VWAP, SMA, rolling realized volatility, and rolling
-- volume moments are all pure incremental aggregates over bounded row frames.
-- Realized volatility is the sample std of 1-minute log returns over the trailing
-- 5 bars, computed from running sums (var = (Sxx - Sx^2/n)/(n-1)) so it matches a
-- numpy reference exactly.
CREATE MATERIALIZED VIEW features AS
SELECT
    stock, ts, open, high, low, close, volume, log_ret,
    avg(close) OVER w5  AS sma_5m,
    avg(close) OVER w20 AS sma_20m,
    (sum(close * volume) OVER w5) / nullif(sum(volume) OVER w5, 0) AS vwap_5m,
    sqrt(greatest(
        ((sum(log_ret * log_ret) OVER w5)
         - power(sum(log_ret) OVER w5, 2) / nullif(count(log_ret) OVER w5, 0))
        / nullif(count(log_ret) OVER w5 - 1, 0), 0.0)) AS rvol_5m,
    avg(volume) OVER w20 AS vol_mean_20,
    sqrt(greatest(
        ((sum(volume * volume) OVER w20)
         - power(sum(volume) OVER w20, 2) / nullif(count(volume) OVER w20, 0))
        / nullif(count(volume) OVER w20 - 1, 0), 0.0)) AS vol_std_20
FROM returns_1m
WINDOW
    w5  AS (PARTITION BY stock ORDER BY ts ROWS BETWEEN 4  PRECEDING AND CURRENT ROW),
    w20 AS (PARTITION BY stock ORDER BY ts ROWS BETWEEN 19 PRECEDING AND CURRENT ROW);

-- Event-time 5-minute hop (1-minute step). EMIT ON WINDOW CLOSE + the source
-- watermark mean each row is final when it appears: late bars past the watermark
-- are dropped, never merged into a closed window. This is the capability the
-- previous micro-batch consumer lacked entirely.
CREATE MATERIALIZED VIEW vwap_5m_hop AS
SELECT
    stock, window_start, window_end,
    sum(close * volume) / nullif(sum(volume), 0) AS vwap,
    avg(close) AS sma,
    sum(volume) AS vol,
    count(*)   AS n_bars
FROM HOP(raw_bars, date, INTERVAL '1' MINUTE, INTERVAL '5' MINUTE)
GROUP BY stock, window_start, window_end
EMIT ON WINDOW CLOSE;
