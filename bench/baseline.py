#!/usr/bin/env python3
"""
Phase 0 baseline: run the CURRENT static rules over the replay corpus and record
the alert set they fire. This is the honest "before" column for the backtest.

The legacy Spark consumer (consumer/consumer.py) applies consumer/alert_rules.py
AlertEngine to every bar inside foreachBatch. The static rules are pure functions
of a single bar, so evaluating the same AlertEngine over the corpus reproduces
exactly the alert set the Spark path would fire - without standing up the
9-container legacy stack. This script imports the real AlertEngine so the "before"
numbers come from the shipped code, not a reimplementation.

Determinism check: the corpus is replayed twice; the fired-alert sequence hash
must match across passes.

Usage:  python3 bench/baseline.py
Output: bench/baseline_report.json
"""
import hashlib
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from consumer.alert_rules import AlertEngine  # noqa: E402


def load_corpus(path):
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def run_static(rows):
    engine = AlertEngine()
    per_rule = {}
    fired_seq = []          # (date, stock, rule) for determinism hashing
    price_fired_bars = 0    # drop/spike/volatility
    all_fired_bars = 0      # any rule incl volume
    for r in rows:
        if r.get("close") is None:
            continue
        alerts = engine.process_stock_data(r)
        if alerts:
            rules = {a["rule"] for a in alerts}
            for a in alerts:
                per_rule[a["rule"]] = per_rule.get(a["rule"], 0) + 1
                fired_seq.append((r["date"], r["stock"], a["rule"]))
            all_fired_bars += 1
            if rules & {"PriceDropAlert", "PriceSpikeAlert", "VolatilityAlert"}:
                price_fired_bars += 1
    return per_rule, fired_seq, price_fired_bars, all_fired_bars


def seq_hash(seq):
    h = hashlib.sha256()
    for item in seq:
        h.update(("|".join(map(str, item)) + "\n").encode())
    return h.hexdigest()


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    corpus = os.path.join(here, "replay_corpus.jsonl")
    rows = load_corpus(corpus)

    per_rule_1, seq_1, price_1, all_1 = run_static(rows)
    _, seq_2, _, _ = run_static(rows)
    deterministic = seq_hash(seq_1) == seq_hash(seq_2)

    # trading-day count for per-day normalization
    days = {r["date"][:10] for r in rows}
    n_days = len(days)

    report = {
        "corpus": os.path.relpath(corpus, REPO),
        "bars": len(rows),
        "trading_days": n_days,
        "static_rules": {
            "PriceDropAlert": "open-vs-close of same bar >= 5%",
            "PriceSpikeAlert": "close-vs-open of same bar >= 5%",
            "HighVolumeAlert": "volume >= 1,000,000",
            "VolatilityAlert": "high-low spread >= 3%",
        },
        "alerts_per_rule": per_rule_1,
        "total_static_alerts": sum(per_rule_1.values()),
        "price_alert_bars": price_1,
        "any_alert_bars": all_1,
        "price_alerts_per_day": round(price_1 / n_days, 3),
        "any_alerts_per_day": round(all_1 / n_days, 3),
        "deterministic_over_two_passes": deterministic,
        "fired_seq_sha256": seq_hash(seq_1),
    }

    out = os.path.join(here, "baseline_report.json")
    with open(out, "w") as f:
        json.dump(report, f, indent=2)

    print(json.dumps(report, indent=2))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
