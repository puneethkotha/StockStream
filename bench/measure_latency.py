#!/usr/bin/env python3
"""
Engine latency probe: produce -> visible in RisingWave. Publishes N fresh bars
for an isolated PROBE symbol (event times after the corpus) one at a time, then
polls until each row is queryable, recording produce->raw_bars and
produce->features latency. Reports p50/p95.

Scope: this is *engine* latency (ingest -> feature availability), the fair
comparison point. On this data the live producer's 3s poll of 15-minute bars
dominates wall-clock freshness; that cadence is a source property, not an engine
property, and is reported separately. The legacy micro-batch end-to-end latency
is not re-measured here (it needs the retired 9-container stack); its structural
floor is discussed in the report.

Run: docker run --rm --network stockstream_ss -v "$PWD/bench:/work" \
        -e RW_HOST=risingwave -e KAFKA_BOOTSTRAP=redpanda:9092 ss_bench \
        python /work/measure_latency.py
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

import psycopg2
from confluent_kafka import Producer

RW_HOST = os.environ.get("RW_HOST", "risingwave")
RW_PORT = int(os.environ.get("RW_PORT", "4566"))
BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "redpanda:9092")
TOPIC = os.environ.get("TOPIC", "real-time-stock-prices")
N = int(os.environ.get("N", "250"))
POLL_S = 0.002


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = max(0, min(len(xs) - 1, int(round((p / 100.0) * (len(xs) - 1)))))
    return xs[k]


def main():
    prod = Producer({"bootstrap.servers": BOOTSTRAP})
    conn = psycopg2.connect(host=RW_HOST, port=RW_PORT, user="root", dbname="dev")
    conn.autocommit = True
    cur = conn.cursor()

    base = datetime(2024, 3, 11, 14, 30, tzinfo=timezone.utc)  # after corpus max
    price = 100.0
    lat_raw, lat_feat = [], []

    for i in range(N):
        ts = base + timedelta(minutes=i)
        price *= 1.0 + (0.0004 if i % 2 else -0.0003)
        row = {"stock": "PROBE", "date": ts.isoformat(), "open": round(price, 4),
               "high": round(price * 1.001, 4), "low": round(price * 0.999, 4),
               "close": round(price, 4), "volume": 100000 + i}
        payload = json.dumps(row)
        t0 = time.time()
        prod.produce(TOPIC, key=b"PROBE", value=payload.encode())
        prod.flush(5)

        iso = ts.strftime("%Y-%m-%d %H:%M:%S+00")
        # produce -> raw_bars
        while True:
            cur.execute("SELECT 1 FROM raw_bars WHERE stock='PROBE' AND date=%s LIMIT 1", (iso,))
            if cur.fetchone():
                lat_raw.append(time.time() - t0)
                break
            if time.time() - t0 > 30:
                break
            time.sleep(POLL_S)
        # produce -> features
        while True:
            cur.execute("SELECT 1 FROM features WHERE stock='PROBE' AND ts=%s LIMIT 1", (iso,))
            if cur.fetchone():
                lat_feat.append(time.time() - t0)
                break
            if time.time() - t0 > 30:
                break
            time.sleep(POLL_S)

    report = {
        "bars": N,
        "poll_granularity_ms": POLL_S * 1000,
        "produce_to_raw_bars_ms": {
            "p50": round(pct(lat_raw, 50) * 1000, 1),
            "p95": round(pct(lat_raw, 95) * 1000, 1),
            "n": len(lat_raw),
        },
        "produce_to_features_ms": {
            "p50": round(pct(lat_feat, 50) * 1000, 1),
            "p95": round(pct(lat_feat, 95) * 1000, 1),
            "n": len(lat_feat),
        },
        "note": "engine latency (ingest->feature). OVER-window features emit on "
                "append (not watermark-gated). Live yfinance producer cadence "
                "(3s poll of 15-min bars) is a separate source property.",
    }
    print(json.dumps(report, indent=2))
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "latency_report.json")
    with open(out, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
