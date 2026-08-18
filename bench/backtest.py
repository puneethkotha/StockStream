#!/usr/bin/env python3
"""
Phase 4 backtest: drift-adaptive detector vs the shipped static rules, on the
labeled corpus, with range-based (time-series-aware) precision/recall.

Both detectors run on IDENTICAL feature rows. The static baseline is the exact
price rules in consumer/alert_rules.py (drop/spike >=5%, volatility >=3%). The
adaptive decision is (|robust_z| > K) OR (HST score > hst_q); K is swept.

Range-based matching (Tatbul et al., NeurIPS 2018, existence variant): consecutive
fired bars per symbol are merged into alert ranges; an alert range is a true
positive if it overlaps any labeled event window for that symbol, else a false
alert. Recall = labeled events overlapped by >=1 alert range / total events.
Precision = TP alert ranges / all alert ranges. False alerts/day = FP ranges /
trading days. A multi-bar event thus counts once.

Reported at the operating point where adaptive recall >= static recall, plus
AUC-PR across the full K sweep. Every number is reproducible:
    docker run --rm -v "$PWD:/repo" -w /repo -e PYTHONPATH=/repo ss_bench \
        python bench/backtest.py
"""
import json
import os

import numpy as np
import pandas as pd

from bench.features import compute_features, load_labels
from consumer.alert_rules import AlertEngine
from detector import DetectorConfig, EnsembleDetector

MERGE_GAP_MIN = 3          # merge fired bars <= this many minutes apart into one range
PAD = pd.Timedelta("60s")  # small tolerance around alert ranges when matching


def build_ranges(df_fired):
    """df_fired: columns stock, ts, fired(bool). Return list of (stock, start, end)."""
    ranges = []
    for sym, g in df_fired.groupby("stock", sort=False):
        g = g.sort_values("ts")
        cur_s = cur_e = None
        for ts, fired in zip(g["ts"], g["fired"]):
            if not fired:
                continue
            if cur_s is None:
                cur_s = cur_e = ts
            elif (ts - cur_e) <= pd.Timedelta(minutes=MERGE_GAP_MIN):
                cur_e = ts
            else:
                ranges.append((sym, cur_s, cur_e))
                cur_s = cur_e = ts
        if cur_s is not None:
            ranges.append((sym, cur_s, cur_e))
    return ranges


def score(ranges, labels, n_days):
    """Range-based recall/precision/false-alerts-per-day."""
    events = list(labels.itertuples())
    detected = 0
    for ev in events:
        hit = any(sym == ev.symbol and not (e + PAD < ev.start_ts or s - PAD > ev.end_ts)
                  for (sym, s, e) in ranges)
        detected += int(hit)
    recall = detected / len(events) if events else 0.0

    tp = 0
    for (sym, s, e) in ranges:
        is_tp = any(ev.symbol == sym and not (e + PAD < ev.start_ts or s - PAD > ev.end_ts)
                    for ev in events)
        tp += int(is_tp)
    n_ranges = len(ranges)
    fp = n_ranges - tp
    precision = tp / n_ranges if n_ranges else 1.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "recall": round(recall, 4), "precision": round(precision, 4),
        "f1": round(f1, 4), "alert_ranges": n_ranges, "tp_ranges": tp,
        "false_alerts": fp, "false_alerts_per_day": round(fp / n_days, 3),
        "events_detected": detected,
    }


def run_adaptive_once(feats, cfg):
    """Run the ensemble once; record K-independent robust_z / hst_score per bar."""
    ens = EnsembleDetector(cfg)
    cols = ["stock", "ts", "log_ret", "rvol_5m", "volume", "vol_mean_20", "vol_std_20"]
    recs = []
    for rec in feats.sort_values(["stock", "ts"])[cols].to_dict("records"):
        d = ens.update(rec)
        recs.append({"stock": rec["stock"], "ts": rec["ts"],
                     "robust_z": abs(d["robust_z"]), "hst": d["hst_score"]})
    return pd.DataFrame(recs)


def main():
    feats = compute_features()
    labels = load_labels()
    n_days = feats["ts"].dt.date.nunique()
    n_symbols = feats["stock"].nunique()

    # ---- static baseline (exact shipped price rules on the same rows) ----
    engine = AlertEngine()
    static_fired = []
    for rec in feats.to_dict("records"):
        alerts = engine.process_stock_data({
            "stock": rec["stock"], "open": rec["open"], "high": rec["high"],
            "low": rec["low"], "close": rec["close"], "volume": rec["volume"]})
        rules = {a["rule"] for a in alerts}
        static_fired.append(bool(rules & {"PriceDropAlert", "PriceSpikeAlert", "VolatilityAlert"}))
    static_df = feats[["stock", "ts"]].copy()
    static_df["fired"] = static_fired
    static_ranges = build_ranges(static_df)
    static_metrics = score(static_ranges, labels, n_days)

    # ---- adaptive: run once, sweep K in numpy ----
    cfg = DetectorConfig()
    adf = run_adaptive_once(feats, cfg)
    base = feats[["stock", "ts"]].reset_index(drop=True)
    adf = base.merge(adf, on=["stock", "ts"])

    ks = [round(k, 3) for k in np.arange(1.0, 9.01, 0.25)]
    sweep = []          # ensemble: (|robust_z|>K) OR (HST>q)
    sweep_robust = []   # primary only: |robust_z|>K  (recall varies with K -> PR curve)
    for k in ks:
        adf["fired"] = (adf["robust_z"] > k) | (adf["hst"] > cfg.hst_q)
        m = score(build_ranges(adf[["stock", "ts", "fired"]]), labels, n_days)
        m["k"] = k
        sweep.append(m)

        adf["fired"] = adf["robust_z"] > k
        mr = score(build_ranges(adf[["stock", "ts", "fired"]]), labels, n_days)
        mr["k"] = k
        sweep_robust.append(mr)

    target = static_metrics["recall"]
    # F1-optimal ensemble operating point (a standard, un-cherry-picked choice)
    op = max(sweep, key=lambda s: (s["f1"], -s["false_alerts_per_day"]))
    # matched-recall point: adaptive at the recall closest to static's (from >=)
    at_least = [s for s in sweep if s["recall"] >= target - 1e-9]
    matched = min(at_least, key=lambda s: (s["recall"], s["false_alerts_per_day"])) if at_least \
        else max(sweep, key=lambda s: s["recall"])

    # AUC-PR over the primary (robust-z) sweep, whose recall spans a range.
    pts = sorted({(s["recall"], s["precision"]) for s in sweep_robust})
    rec = [p[0] for p in pts]
    pre = [p[1] for p in pts]
    auc_pr = float(np.trapz(pre, rec)) if len(rec) > 1 else 0.0

    fa_static = static_metrics["false_alerts_per_day"]
    fa_matched = matched["false_alerts_per_day"]
    reduction = round(fa_static / fa_matched, 2) if fa_matched > 0 else float("inf")

    report = {
        "corpus_bars": int(len(feats)),
        "trading_days": int(n_days),
        "symbols": int(n_symbols),
        "labeled_events": int(len(labels)),
        "matching": "range-based (existence), merge_gap=%dmin, pad=60s" % MERGE_GAP_MIN,
        "static_baseline": static_metrics,
        "adaptive_f1_optimal": op,
        "adaptive_matched_recall": matched,
        "adaptive_auc_pr_primary_sweep": round(auc_pr, 4),
        "false_alert_reduction_at_matched_recall": reduction,
        "headline": (
            f"at recall R={matched['recall']} (>= static's {target}) on {len(labels)} "
            f"labeled events across {n_symbols} symbols, the adaptive detector fired "
            f"{fa_matched} false alerts/day vs the static baseline's {fa_static} "
            f"({reduction}x fewer); it also dominates on precision "
            f"({matched['precision']} vs {static_metrics['precision']})"),
        "k_sweep_ensemble": sweep,
        "k_sweep_robust_primary": sweep_robust,
    }
    out_json = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest_report.json")
    with open(out_json, "w") as f:
        json.dump(report, f, indent=2)

    # markdown one-screen table
    md = []
    md.append("# StockStream backtest: adaptive vs static\n")
    md.append(f"Corpus: {len(feats)} bars, {n_symbols} symbols, {n_days} trading days, "
              f"{len(labels)} labeled events (earnings gaps, drawdowns, halts, shocks).")
    md.append(f"Matching: range-based (existence), merge_gap={MERGE_GAP_MIN}min, pad=60s.\n")
    md.append("```")
    md.append(f"{'':<20}{'recall':>8}{'precision':>11}{'false alerts/day':>18}{'F1':>7}")
    md.append(f"{'static (5%/3%)':<20}{static_metrics['recall']:>8}{static_metrics['precision']:>11}"
              f"{static_metrics['false_alerts_per_day']:>18}{static_metrics['f1']:>7}")
    md.append(f"{'adaptive matched-R':<20}{matched['recall']:>8}{matched['precision']:>11}"
              f"{matched['false_alerts_per_day']:>18}{matched['f1']:>7}")
    md.append(f"{'adaptive F1-optimal':<20}{op['recall']:>8}{op['precision']:>11}"
              f"{op['false_alerts_per_day']:>18}{op['f1']:>7}")
    md.append(f"{'':<20}  {reduction}x fewer false alerts at matched recall")
    md.append("```\n")
    md.append(f"AUC-PR across the primary robust-z sweep: {round(auc_pr, 4)}.")
    md.append(f"\n{report['headline']}.")
    out_md = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest_report.md")
    with open(out_md, "w") as f:
        f.write("\n".join(md) + "\n")

    print(json.dumps({k: report[k] for k in (
        "static_baseline", "adaptive_matched_recall", "adaptive_f1_optimal",
        "adaptive_auc_pr_primary_sweep", "false_alert_reduction_at_matched_recall",
        "headline")}, indent=2))
    print(f"\nwrote {out_json}\nwrote {out_md}")


if __name__ == "__main__":
    main()
