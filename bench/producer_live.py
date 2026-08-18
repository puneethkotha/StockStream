#!/usr/bin/env python3
"""
Live-ish source for the always-on demo: paces the recorded corpus into Kafka in
event-time order and loops. This is a deterministic stand-in for the yfinance
producer (producer/producer.py), which needs network access and open market
hours. Swapping the real producer in is a drop-in: it publishes the same schema
to the same topic; only KAFKA_BOOTSTRAP changes.

Env:
    KAFKA_BOOTSTRAP   default redpanda:9092
    TOPIC             default real-time-stock-prices
    CORPUS            default /work/replay_corpus.jsonl
    PACE_MS           default 40   (delay between bars; 0 = as fast as possible)
    LOOP              default 1    (loop forever)
"""
import json
import os
import time

from confluent_kafka import Producer

BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "redpanda:9092")
TOPIC = os.environ.get("TOPIC", "real-time-stock-prices")
CORPUS = os.environ.get("CORPUS", os.path.join(os.path.dirname(__file__), "replay_corpus.jsonl"))
PACE_MS = int(os.environ.get("PACE_MS", "40"))
LOOP = os.environ.get("LOOP", "1") == "1"


def rows():
    with open(CORPUS) as f:
        for line in f:
            line = line.strip()
            if line:
                yield line


def main():
    p = Producer({"bootstrap.servers": BOOTSTRAP})
    print(f"live replay -> {TOPIC} @ {BOOTSTRAP}, pace={PACE_MS}ms loop={LOOP}", flush=True)
    while True:
        n = 0
        for line in rows():
            row = json.loads(line)
            p.produce(TOPIC, key=str(row["stock"]).encode(), value=line.encode())
            n += 1
            if PACE_MS:
                time.sleep(PACE_MS / 1000.0)
            if n % 200 == 0:
                p.poll(0)
        p.flush(30)
        print(f"replayed {n} bars", flush=True)
        if not LOOP:
            break


if __name__ == "__main__":
    main()
