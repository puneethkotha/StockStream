#!/usr/bin/env python3
"""
Phase 2 correctness: diff RisingWave's incrementally-maintained materialized
views against an independent pandas/numpy reference computed over the same corpus.

Checks:
  1. features MV  : sma_5m, sma_20m, vwap_5m, rvol_5m, vol_mean_20, vol_std_20
                    vs pandas rolling reference (row-frame semantics identical to
                    the SQL OVER windows). Reported as max relative error.
  2. vwap_5m_hop  : event-time 5-min hopping VWAP (EMIT ON WINDOW CLOSE) vs a
                    pandas hop reference over the same windows.
  3. watermark    : closed hop windows vs total windows (emit-on-close behavior).

Run inside the ss network:
    docker run --rm --network stockstream_ss -v "$PWD/bench:/work" \
        -e RW_HOST=risingwave ss_bench python /work/verify_mv.py
"""
import json
import os

import numpy as np
import pandas as pd
import psycopg2

RW_HOST = os.environ.get("RW_HOST", "risingwave")
RW_PORT = int(os.environ.get("RW_PORT", "4566"))
CORPUS = os.environ.get("CORPUS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "replay_corpus.jsonl"))
WARMUP = 20  # compare only rows where both 5- and 20-bar frames are full


def load_corpus():
    rows = [json.loads(l) for l in open(CORPUS) if l.strip()]
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["date"], utc=True)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.sort_values(["stock", "ts"]).reset_index(drop=True)


def reference_features(df):
    """Mirror sql/10_features.sql exactly: bounded row frames, sums-based variance."""
    out = []
    for sym, g in df.groupby("stock", sort=False):
        g = g.sort_values("ts").reset_index(drop=True)
        close, vol = g["close"], g["volume"]
        logret = np.log(close / close.shift(1))
        sma5 = close.rolling(5, min_periods=1).mean()
        sma20 = close.rolling(20, min_periods=1).mean()
        pv5 = (close * vol).rolling(5, min_periods=1).sum()
        v5 = vol.rolling(5, min_periods=1).sum()
        vwap5 = pv5 / v5
        # rolling sample var of log returns over 5 rows via running sums
        sx = logret.rolling(5, min_periods=1).sum()
        sxx = (logret * logret).rolling(5, min_periods=1).sum()
        n = logret.notna().rolling(5, min_periods=1).sum()
        var5 = (sxx - sx * sx / n) / (n - 1)
        rvol5 = np.sqrt(var5.clip(lower=0))
        vmean20 = vol.rolling(20, min_periods=1).mean()
        vsx = vol.rolling(20, min_periods=1).sum()
        vsxx = (vol * vol).rolling(20, min_periods=1).sum()
        vn = vol.notna().rolling(20, min_periods=1).sum()
        vstd20 = np.sqrt(((vsxx - vsx * vsx / vn) / (vn - 1)).clip(lower=0))
        r = pd.DataFrame({
            "stock": sym, "ts": g["ts"], "row_i": np.arange(len(g)),
            "sma_5m": sma5, "sma_20m": sma20, "vwap_5m": vwap5, "rvol_5m": rvol5,
            "vol_mean_20": vmean20, "vol_std_20": vstd20,
        })
        out.append(r)
    return pd.concat(out, ignore_index=True)


def fetch(conn, sql):
    return pd.read_sql(sql, conn)


def rel_err(a, b):
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    denom = np.maximum(np.abs(b), 1e-9)
    return np.abs(a - b) / denom


def main():
    df = load_corpus()
    ref = reference_features(df)

    conn = psycopg2.connect(host=RW_HOST, port=RW_PORT, user="root", dbname="dev")

    mv = fetch(conn, "SELECT stock, ts, sma_5m, sma_20m, vwap_5m, rvol_5m, "
                     "vol_mean_20, vol_std_20 FROM features")
    mv["ts"] = pd.to_datetime(mv["ts"], utc=True)

    m = ref.merge(mv, on=["stock", "ts"], suffixes=("_ref", "_mv"))
    interior = m[m["row_i"] >= WARMUP].copy()

    # Compare with np.isclose semantics (rtol + atol). Pure relative error is
    # meaningless for rvol on near-zero-variance rows (halts / ultra-calm
    # windows), where RisingWave's incremental running-sum variance and pandas'
    # rolling recompute differ only by float summation order. atol absorbs that;
    # rtol governs everything of real magnitude. max_rel_err is reported only over
    # rows above a per-column floor so the number is interpretable.
    RTOL, ATOL = 1e-6, 1e-9
    floors = {"sma_5m": 1e-3, "sma_20m": 1e-3, "vwap_5m": 1e-3, "rvol_5m": 1e-6,
              "vol_mean_20": 1e-3, "vol_std_20": 1e-6}
    cols = ["sma_5m", "sma_20m", "vwap_5m", "rvol_5m", "vol_mean_20", "vol_std_20"]
    results = {}
    all_pass = True
    for c in cols:
        a = np.asarray(interior[f"{c}_mv"], float)
        b = np.asarray(interior[f"{c}_ref"], float)
        abs_err = np.abs(a - b)
        close = np.isclose(a, b, rtol=RTOL, atol=ATOL, equal_nan=True)
        col_pass = bool(close.all())
        mask = np.abs(b) > floors[c]
        mre = float(np.nanmax(abs_err[mask] / np.abs(b[mask]))) if mask.any() else 0.0
        results[c] = {
            "max_abs_err": float(np.nanmax(abs_err)),
            "max_rel_err_above_floor": mre,
            "isclose_pass": col_pass,
        }
        all_pass = all_pass and col_pass
    worst = all_pass

    # --- hop VWAP (EMIT ON WINDOW CLOSE) ---
    hop = fetch(conn, "SELECT stock, window_start, window_end, vwap, vol, n_bars FROM vwap_5m_hop")
    hop["window_start"] = pd.to_datetime(hop["window_start"], utc=True)
    hop_check = {"closed_windows": int(len(hop))}
    if len(hop):
        hop_ref_err = []
        d = df.set_index("ts")
        for _, row in hop.iterrows():
            ws = row["window_start"]
            we = ws + pd.Timedelta(minutes=5)
            sub = df[(df["stock"] == row["stock"]) & (df["ts"] >= ws) & (df["ts"] < we)]
            if len(sub) and sub["volume"].sum() > 0:
                ref_vwap = (sub["close"] * sub["volume"]).sum() / sub["volume"].sum()
                hop_ref_err.append(abs(row["vwap"] - ref_vwap) / max(abs(ref_vwap), 1e-9))
        hop_check["max_rel_err"] = float(np.nanmax(hop_ref_err)) if hop_ref_err else None
        hop_check["windows_checked"] = len(hop_ref_err)

    # total possible hop windows (for watermark/emit-on-close context)
    total_windows = fetch(conn, "SELECT count(*) AS n FROM ("
                                "SELECT stock, window_start FROM HOP(raw_bars, date, "
                                "INTERVAL '1' MINUTE, INTERVAL '5' MINUTE) "
                                "GROUP BY stock, window_start) t")["n"].iloc[0]
    hop_check["total_windows_incl_open"] = int(total_windows)
    hop_check["open_windows_held_back_by_watermark"] = int(total_windows) - int(len(hop))

    conn.close()

    report = {
        "features_rows_compared": int(len(interior)),
        "warmup_rows_excluded_per_symbol": WARMUP,
        "tolerance": {"rtol": RTOL, "atol": ATOL},
        "features_pass": all_pass,
        "features_columns": results,
        "hop_vwap": hop_check,
    }
    print(json.dumps(report, indent=2, default=str))
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mv_correctness_report.json")
    with open(out, "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nwrote {out}")
    print("PASS" if report["features_pass"] else "FAIL")


if __name__ == "__main__":
    main()
