#!/usr/bin/env python3
"""
Phase 3 acceptance checks for the drift-adaptive detector:
  1. Determinism: identical decision sequence across two runs with a fixed seed.
  2. Adaptive band tracks volatility: Pearson r(band_width, rvol_5m) > 0.6.
  3. Drift detectors fire inside the injected regime-change windows
     (earnings gaps + halts).

Run: docker run --rm -v "$PWD:/repo" -w /repo -e PYTHONPATH=/repo ss_bench \
        python bench/detector_checks.py
"""
import json
import os

import numpy as np
import pandas as pd

from bench.features import compute_features, load_labels
from detector import DetectorConfig, EnsembleDetector


def run_detector(feats, cfg):
    """Feed features per symbol in event-time order; return a decisions DataFrame."""
    ens = EnsembleDetector(cfg)
    recs = []
    cols = ["stock", "ts", "row_i", "log_ret", "rvol_5m", "volume", "vol_mean_20", "vol_std_20"]
    for rec in feats.sort_values(["stock", "ts"])[cols].to_dict("records"):
        d = ens.update(rec)
        recs.append({"stock": rec["stock"], "ts": rec["ts"], "row_i": rec["row_i"],
                     "rvol_5m": rec["rvol_5m"], **d})
    return pd.DataFrame(recs)


def decision_signature(dec):
    return [(r.stock, r.ts.isoformat(), bool(r.adaptive_fired), bool(r.drift))
            for r in dec.itertuples()]


def main():
    feats = compute_features()
    cfg = DetectorConfig()

    d1 = run_detector(feats, cfg)
    d2 = run_detector(feats, cfg)
    deterministic = decision_signature(d1) == decision_signature(d2)

    interior = d1[(d1["row_i"] >= 20) & (d1["band_width"] > 0)]
    r = float(np.corrcoef(interior["band_width"], interior["rvol_5m"])[0, 1])

    labels = load_labels()
    drift_events = []
    for _, ev in labels.iterrows():
        m = (d1["stock"] == ev["symbol"]) & (d1["ts"] >= ev["start_ts"]) & (d1["ts"] <= ev["end_ts"])
        fired = bool(d1[m]["drift"].any())
        drift_events.append({"symbol": ev["symbol"], "type": ev["event_type"],
                             "start": ev["start_ts"].isoformat(), "drift_fired": fired})

    regime = [e for e in drift_events if e["type"] in ("earnings_gap", "halt")]
    regime_hit = sum(e["drift_fired"] for e in regime)

    report = {
        "deterministic_two_runs": deterministic,
        "band_width_vs_rvol_pearson_r": round(r, 4),
        "band_tracks_volatility_pass": r > 0.6,
        "total_adaptive_fires": int(d1["adaptive_fired"].sum()),
        "total_drift_signals": int(d1["drift"].sum()),
        "regime_change_events": len(regime),
        "regime_change_events_with_drift": regime_hit,
        "drift_by_event": drift_events,
        "all_pass": bool(deterministic and r > 0.6 and regime_hit == len(regime)),
    }
    print(json.dumps(report, indent=2))
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "detector_checks_report.json")
    with open(out, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\nwrote {out}")
    print("PASS" if report["all_pass"] else "CHECK")


if __name__ == "__main__":
    main()
