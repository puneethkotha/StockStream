#!/usr/bin/env python3
"""
Live detector sidecar. Polls the RisingWave `features` MV over the Postgres wire,
runs the drift-adaptive ensemble per symbol, evaluates the shipped static rules on
the identical row, and writes one decision row per (symbol, window) to `anomalies`.

Idempotent per (symbol, window): on startup it resumes from max(ts) already in
`anomalies` for each symbol, so a kill mid-stream leaves no duplicate and no gap
across the restart boundary (see bench/restart_test.py).

Env: RW_HOST (risingwave), RW_PORT (4566), POLL_S (0.5), CONFIG (detector/config.yaml)
"""
import os
import sys
import time

import psycopg2
from psycopg2.extras import execute_values

sys.path.insert(0, os.environ.get("REPO", "/repo"))

from consumer.alert_rules import AlertEngine  # noqa: E402
from detector import DetectorConfig, EnsembleDetector  # noqa: E402

RW_HOST = os.environ.get("RW_HOST", "risingwave")
RW_PORT = int(os.environ.get("RW_PORT", "4566"))
POLL_S = float(os.environ.get("POLL_S", "0.5"))
CONFIG = os.environ.get("CONFIG", os.path.join(os.path.dirname(__file__), "config.yaml"))

# Composite (ts, stock) cursor so rows that share a timestamp across symbols are
# never skipped at a batch boundary - exact continuation and exact restart-resume.
FEATURE_SQL = """
    SELECT stock, ts, open, high, low, close, volume, log_ret,
           rvol_5m, vol_mean_20, vol_std_20
    FROM features
    WHERE ts > %s OR (ts = %s AND stock > %s)
    ORDER BY ts, stock
    LIMIT 5000
"""


def static_fired(engine, row):
    alerts = engine.process_stock_data({
        "stock": row["stock"], "open": row["open"], "high": row["high"],
        "low": row["low"], "close": row["close"], "volume": row["volume"],
    })
    rules = {a["rule"] for a in alerts}
    return bool(rules & {"PriceDropAlert", "PriceSpikeAlert", "VolatilityAlert"})


def main():
    cfg = DetectorConfig.from_yaml(CONFIG) if os.path.exists(CONFIG) else DetectorConfig()
    ens = EnsembleDetector(cfg)
    engine = AlertEngine()

    conn = psycopg2.connect(host=RW_HOST, port=RW_PORT, user="root", dbname="dev")
    conn.autocommit = True
    cur = conn.cursor()

    # resume from the last (ts, stock) already scored
    cur.execute("SELECT ts, stock FROM anomalies ORDER BY ts DESC, stock DESC LIMIT 1")
    last = cur.fetchone()
    if last:
        cursor_ts, cursor_stock = last
    else:
        cur.execute("SELECT '1970-01-01 00:00:00+00'::timestamptz")
        cursor_ts, cursor_stock = cur.fetchone()[0], ""
    print(f"detector: resuming after ({cursor_ts}, {cursor_stock!r})", flush=True)

    cols = ["ts", "stock", "close", "log_ret", "z", "robust_z", "hst_score",
            "band_lo", "band_hi", "rvol_5m", "static_fired", "adaptive_fired", "drift_flag"]
    total = 0
    while True:
        cur.execute(FEATURE_SQL, (cursor_ts, cursor_ts, cursor_stock))
        rows = cur.fetchall()
        if not rows:
            time.sleep(POLL_S)
            continue
        colnames = [d[0] for d in cur.description]
        batch = []
        for tup in rows:
            row = dict(zip(colnames, tup))
            d = ens.update(row)
            sf = static_fired(engine, row)
            batch.append((row["ts"], row["stock"], row["close"], row["log_ret"],
                          d["z"], d["robust_z"], d["hst_score"], d["band_lo"], d["band_hi"],
                          row["rvol_5m"], sf, d["adaptive_fired"], d["drift"]))
            cursor_ts, cursor_stock = row["ts"], row["stock"]
        execute_values(
            cur,
            f"INSERT INTO anomalies ({','.join(cols)}) VALUES %s",
            batch,
        )
        total += len(batch)
        print(f"detector: wrote {len(batch)} (total {total}), cursor={cursor_ts}", flush=True)


if __name__ == "__main__":
    main()
