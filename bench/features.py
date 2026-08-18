"""
Per-bar feature computation over the replay corpus, mirroring sql/10_features.sql
exactly (verified equal to the RisingWave MVs by bench/verify_mv.py). The backtest
and detector checks consume these so that "detector on RisingWave features" and
"detector in the backtest" are the same computation on the same numbers.
"""
import json
import os

import numpy as np
import pandas as pd

CORPUS = os.environ.get(
    "CORPUS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "replay_corpus.jsonl")
)


def load_corpus(path=CORPUS):
    rows = [json.loads(l) for l in open(path) if l.strip()]
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["date"], utc=True)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.sort_values(["stock", "ts"]).reset_index(drop=True)


def compute_features(df=None):
    """Return a DataFrame with per-bar features, sorted by (stock, ts)."""
    if df is None:
        df = load_corpus()
    out = []
    for sym, g in df.groupby("stock", sort=False):
        g = g.sort_values("ts").reset_index(drop=True)
        close, vol = g["close"], g["volume"]
        logret = np.log(close / close.shift(1))
        sma5 = close.rolling(5, min_periods=1).mean()
        sma20 = close.rolling(20, min_periods=1).mean()
        vwap5 = (close * vol).rolling(5, min_periods=1).sum() / vol.rolling(5, min_periods=1).sum()
        sx = logret.rolling(5, min_periods=1).sum()
        sxx = (logret * logret).rolling(5, min_periods=1).sum()
        n = logret.notna().rolling(5, min_periods=1).sum()
        rvol5 = np.sqrt(((sxx - sx * sx / n) / (n - 1)).clip(lower=0))
        vmean20 = vol.rolling(20, min_periods=1).mean()
        vsx = vol.rolling(20, min_periods=1).sum()
        vsxx = (vol * vol).rolling(20, min_periods=1).sum()
        vn = vol.notna().rolling(20, min_periods=1).sum()
        vstd20 = np.sqrt(((vsxx - vsx * vsx / vn) / (vn - 1)).clip(lower=0))
        r = g.copy()
        r["log_ret"] = logret
        r["sma_5m"] = sma5
        r["sma_20m"] = sma20
        r["vwap_5m"] = vwap5
        r["rvol_5m"] = rvol5
        r["vol_mean_20"] = vmean20
        r["vol_std_20"] = vstd20
        r["row_i"] = np.arange(len(g))
        out.append(r)
    return pd.concat(out, ignore_index=True).sort_values(["stock", "ts"]).reset_index(drop=True)


def load_labels(path=None):
    if path is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "labels.csv")
    lab = pd.read_csv(path)
    lab["start_ts"] = pd.to_datetime(lab["start_ts"], utc=True)
    lab["end_ts"] = pd.to_datetime(lab["end_ts"], utc=True)
    return lab
