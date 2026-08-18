#!/usr/bin/env python3
"""
Bulk-load the replay corpus into the Kafka topic (one message per bar, exact
producer schema, keyed by symbol). Used to populate RisingWave for the MV
correctness check and the ingestion count check.

Env:
    KAFKA_BOOTSTRAP   default redpanda:9092
    TOPIC             default real-time-stock-prices
    CORPUS            default /work/replay_corpus.jsonl

Usage (inside the ss network):
    docker compose run --rm -e KAFKA_BOOTSTRAP=redpanda:9092 \
        --entrypoint python producer /work/feed_kafka.py
"""
import json
import os
import sys

from confluent_kafka import Producer

BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "redpanda:9092")
TOPIC = os.environ.get("TOPIC", "real-time-stock-prices")
CORPUS = os.environ.get("CORPUS", os.path.join(os.path.dirname(__file__), "replay_corpus.jsonl"))


def main():
    p = Producer({"bootstrap.servers": BOOTSTRAP, "linger.ms": 50, "batch.num.messages": 10000})
    n = 0
    with open(CORPUS) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            p.produce(TOPIC, key=str(row["stock"]).encode(), value=line.encode())
            n += 1
            if n % 5000 == 0:
                p.poll(0)
                sys.stderr.write(f"  produced {n}\n")
    p.flush(30)
    print(f"produced {n} bars to topic '{TOPIC}' at {BOOTSTRAP}")


if __name__ == "__main__":
    main()
