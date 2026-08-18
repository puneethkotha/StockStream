#!/usr/bin/env python3
"""
Precompute the client-side replay bundle for the GitHub Pages demo. Runs the real
detector over the corpus (pandas feature path, verified equal to the RisingWave
MVs) and emits a compact columnar JSON the browser animates with no backend.

For each symbol/bar: close, VWAP, rvol, the adaptive band in PRICE space
(prev_close * exp(band on returns)), the flat static +/-5% reference, and the
adaptive/static/drift flags. Also carries the labeled event windows and the
backtest scoreboard from backtest_report.json.

Run: docker run --rm -v "$PWD:/repo" -w /repo -e PYTHONPATH=/repo ss_bench \
        python bench/build_demo_data.py
Output: docs/demo/replay_data.json
"""
import json
import math
import os

import numpy as np

from bench.features import compute_features, load_labels
from consumer.alert_rules import AlertEngine
from detector import DetectorConfig, EnsembleDetector

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "docs", "demo", "replay_data.json")
STATIC_PCT = 0.05  # the shipped PriceDrop/PriceSpike threshold, as a flat price band


def r4(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 4)


def main():
    feats = compute_features()
    labels = load_labels()
    cfg = DetectorConfig()
    ens = EnsembleDetector(cfg)
    engine = AlertEngine()

    series = {}
    for sym, g in feats.groupby("stock", sort=False):
        g = g.sort_values("ts").reset_index(drop=True)
        prev_close = g["close"].shift(1)
        col = {k: [] for k in ("t", "close", "vwap", "rvol", "blo", "bhi",
                               "slo", "shi", "af", "sf", "dr", "rz")}
        for i, row in enumerate(g.to_dict("records")):
            d = ens.update(row)
            pc = prev_close.iloc[i]
            pc = row["close"] if (pc is None or (isinstance(pc, float) and math.isnan(pc))) else pc
            blo = pc * math.exp(d["band_lo"])
            bhi = pc * math.exp(d["band_hi"])
            alerts = engine.process_stock_data({
                "stock": sym, "open": row["open"], "high": row["high"],
                "low": row["low"], "close": row["close"], "volume": row["volume"]})
            sf = bool({a["rule"] for a in alerts} & {"PriceDropAlert", "PriceSpikeAlert", "VolatilityAlert"})
            col["t"].append(row["ts"].strftime("%m-%d %H:%M"))
            col["close"].append(r4(row["close"]))
            col["vwap"].append(r4(row["vwap_5m"]))
            col["rvol"].append(r4(row["rvol_5m"]))
            col["blo"].append(r4(blo))
            col["bhi"].append(r4(bhi))
            col["slo"].append(r4(pc * (1 - STATIC_PCT)))
            col["shi"].append(r4(pc * (1 + STATIC_PCT)))
            col["af"].append(1 if d["adaptive_fired"] else 0)
            col["sf"].append(1 if sf else 0)
            col["dr"].append(1 if d["drift"] else 0)
            col["rz"].append(r4(d["robust_z"]))
        series[sym] = col

    lab = {}
    for _, ev in labels.iterrows():
        lab.setdefault(ev["symbol"], []).append({
            "start": ev["start_ts"].strftime("%m-%d %H:%M"),
            "end": ev["end_ts"].strftime("%m-%d %H:%M"),
            "type": ev["event_type"],
        })

    bt = json.load(open(os.path.join(HERE, "backtest_report.json")))
    scoreboard = {
        "static": bt["static_baseline"],
        "adaptive": bt["adaptive_f1_optimal"],
        "reduction": bt["false_alert_reduction_at_matched_recall"],
        "auc_pr": bt["adaptive_auc_pr_primary_sweep"],
        "events": bt["labeled_events"],
        "symbols": bt["symbols"],
        "trading_days": bt["trading_days"],
    }

    bundle = {
        "meta": {
            "symbols": list(series.keys()),
            "static_pct": STATIC_PCT,
            "k": cfg.k,
            "generated_from": "real detector over the committed replay corpus",
        },
        "scoreboard": scoreboard,
        "labels": lab,
        "series": series,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(bundle, f, separators=(",", ":"))
    size = os.path.getsize(OUT) / 1024
    print(f"wrote {OUT} ({size:.0f} KB), symbols={list(series.keys())}, "
          f"bars/symbol={len(next(iter(series.values()))['close'])}")


if __name__ == "__main__":
    main()
