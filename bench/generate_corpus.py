#!/usr/bin/env python3
"""
Deterministic replay corpus generator for StockStream.

Why synthetic and not live yfinance: yfinance only serves intraday history for a
short trailing window (roughly 8 days at 1-minute, 60 days at 2-minute), so it
cannot reach specific past earnings dates, drawdowns, or halts. A labeled corpus
of those events therefore cannot be pulled on demand. This module instead
generates a reproducible, per-symbol heteroskedastic minute-bar corpus with a
fixed seed and injects labeled market events at known timestamps. The bars are
synthetic; every downstream number (materialized-view correctness, backtest
precision/recall) is a real measurement over this corpus. Regenerate with:

    python3 bench/generate_corpus.py

Output (both committed):
    bench/replay_corpus.jsonl  - one JSON object per bar, exact producer schema
    bench/labels.csv           - labeled event windows (symbol,type,start,end,note)

Pure standard library so it runs anywhere without numpy/pandas.
"""
import csv
import json
import math
import os
import random
from datetime import datetime, timedelta, timezone

SEED = 20240304
ET = timezone(timedelta(hours=-5))  # US Eastern (EST), matches producer 'date' offset

# Five consecutive weekdays, no US market holiday that week.
DAYS = [datetime(2024, 3, d, tzinfo=ET) for d in (4, 5, 6, 7, 8)]
SESSION_MINUTES = 390  # 09:30 -> 16:00 exclusive

# Per-symbol character. sigma_ann drives normal per-minute volatility; the point
# of the corpus is that a single global 3%/5% threshold is mis-calibrated across
# these different regimes while a per-symbol adaptive band is not.
SYMBOLS = {
    #        start_price  sigma_ann  base_vol_per_min
    "AAPL":  (185.0,      0.26,      420_000),
    "MSFT":  (410.0,      0.24,      300_000),
    "GOOGL": (140.0,      0.32,      360_000),
    "AMZN":  (175.0,      0.38,      380_000),
    "NVDA":  (820.0,      0.58,      480_000),
    "TSLA":  (195.0,      0.66,      620_000),
}

MIN_PER_YEAR = 252 * SESSION_MINUTES  # annualization base for minute returns

# Injected events. Each is (symbol, day_index, type, params).
#   earnings_gap : overnight open gap + volatile reaction window
#   drawdown     : negative session drift with sharp shock minutes
#   halt         : frozen block (volume 0) then a resume jump
#   shock        : a single sharp minute (spike or drop)
EVENTS = [
    ("NVDA", 2, "earnings_gap", {"gap": 0.115, "react_min": 60, "shocks": [3, 9, 17]}),
    ("TSLA", 3, "earnings_gap", {"gap": -0.092, "react_min": 60, "shocks": [2, 7, 21]}),
    ("AMZN", 1, "drawdown",     {"session_ret": -0.086, "shocks": [40, 150, 300]}),
    ("GOOGL", 4, "drawdown",    {"session_ret": -0.079, "shocks": [55, 175, 290]}),
    ("TSLA", 1, "halt",         {"start": 90, "length": 25, "resume": -0.07}),
    ("NVDA", 4, "halt",         {"start": 240, "length": 20, "resume": 0.062}),
    ("MSFT", 0, "shock",        {"minute": 200, "ret": -0.061}),  # clean >5% drop
    ("AAPL", 3, "shock",        {"minute": 210, "ret": 0.041}),   # 4% - outlier for AAPL, under static 5%
    ("GOOGL", 2, "shock",       {"minute": 120, "ret": -0.048}),
    ("AMZN", 4, "shock",        {"minute": 160, "ret": 0.052}),
]


def ushape(i):
    """Intraday U-shaped multiplier for volume and volatility (high at open/close)."""
    x = i / (SESSION_MINUTES - 1)
    return 1.0 + 2.2 * (math.exp(-x / 0.12) + math.exp(-(1.0 - x) / 0.12))


def iso(dt):
    return dt.isoformat()


def build():
    rng = random.Random(SEED)
    bars = []          # list of dict rows
    label_rows = []    # (symbol, type, start_iso, end_iso, note)

    # Index events by (symbol, day_index)
    ev_by_sd = {}
    for sym, di, etype, params in EVENTS:
        ev_by_sd.setdefault((sym, di), []).append((etype, params))

    for sym, (start_price, sigma_ann, base_vol) in SYMBOLS.items():
        sig_min = sigma_ann / math.sqrt(MIN_PER_YEAR)
        prev_close = start_price
        for di, day in enumerate(DAYS):
            session_open_dt = day.replace(hour=9, minute=30, second=0, microsecond=0)
            events = ev_by_sd.get((sym, di), [])
            etypes = {e[0]: e[1] for e in events}

            # Session-level modifiers
            drift = 0.0
            sess_vol_mult = 1.0
            open_gap = 0.0
            shock_minutes = {}   # minute -> forced log return
            halt = None

            if "earnings_gap" in etypes:
                p = etypes["earnings_gap"]
                open_gap = p["gap"]
                sess_vol_mult = 2.4
                # reaction shocks: alternate sign, scaled to symbol vol
                for j, m in enumerate(p["shocks"]):
                    shock_minutes[m] = (1 if j % 2 == 0 else -1) * (5.0 * sig_min + 0.012)
            if "drawdown" in etypes:
                p = etypes["drawdown"]
                drift = math.log(1.0 + p["session_ret"]) / SESSION_MINUTES
                sess_vol_mult = max(sess_vol_mult, 1.8)
                for m in p["shocks"]:
                    shock_minutes[m] = -(6.0 * sig_min + 0.015)
            if "shock" in etypes:
                p = etypes["shock"]
                shock_minutes[p["minute"]] = math.log(1.0 + p["ret"])
            if "halt" in etypes:
                halt = etypes["halt"]

            # Apply overnight gap to the first open of the session
            day_open_price = prev_close * (1.0 + open_gap)
            cur = day_open_price
            label_start = None
            label_end = None

            for i in range(SESSION_MINUTES):
                ts = session_open_dt + timedelta(minutes=i)
                o = cur

                # Halt handling
                in_halt = False
                resume_ret = None
                if halt is not None:
                    hs, hl = halt["start"], halt["length"]
                    if hs <= i < hs + hl:
                        in_halt = True
                    elif i == hs + hl:
                        resume_ret = math.log(1.0 + halt["resume"])

                if in_halt:
                    # No trades: frozen price, zero volume
                    row = {
                        "stock": sym, "date": iso(ts),
                        "open": round(o, 4), "high": round(o, 4), "low": round(o, 4),
                        "close": round(o, 4), "volume": 0,
                    }
                    bars.append(row)
                    continue

                # Per-minute return
                if i in shock_minutes:
                    r = shock_minutes[i]
                elif resume_ret is not None:
                    r = resume_ret
                else:
                    local_sig = sig_min * ushape(i) ** 0.5 * sess_vol_mult
                    r = rng.gauss(drift, local_sig)

                c = o * math.exp(r)
                # Intrabar range
                base_rng = abs(rng.gauss(0.0, sig_min * ushape(i) ** 0.5 * sess_vol_mult)) * 0.8
                span = max(base_rng, abs(r) * 0.5)
                hi = max(o, c) * (1.0 + span)
                lo = min(o, c) * (1.0 - span)

                vol_mult = ushape(i) * (1.0 + max(-0.6, rng.gauss(0.0, 0.28)))
                if i in shock_minutes or resume_ret is not None:
                    vol_mult *= 3.0
                vol = max(1000, int(base_vol * vol_mult))

                row = {
                    "stock": sym, "date": iso(ts),
                    "open": round(o, 4), "high": round(hi, 4), "low": round(lo, 4),
                    "close": round(c, 4), "volume": vol,
                }
                bars.append(row)
                cur = c

            # Build label window for this session's event
            if events:
                if "earnings_gap" in etypes:
                    label_start = session_open_dt
                    label_end = session_open_dt + timedelta(minutes=etypes["earnings_gap"]["react_min"])
                    note = "earnings_gap"
                elif "drawdown" in etypes:
                    label_start = session_open_dt
                    label_end = session_open_dt + timedelta(minutes=SESSION_MINUTES - 1)
                    note = "drawdown"
                elif "halt" in etypes:
                    hs, hl = halt["start"], halt["length"]
                    label_start = session_open_dt + timedelta(minutes=hs)
                    label_end = session_open_dt + timedelta(minutes=hs + hl + 5)
                    note = "halt"
                elif "shock" in etypes:
                    m = etypes["shock"]["minute"]
                    label_start = session_open_dt + timedelta(minutes=m - 1)
                    label_end = session_open_dt + timedelta(minutes=m + 2)
                    note = "shock"
                label_rows.append((sym, note, iso(label_start), iso(label_end), note))

            prev_close = cur

    # Emit event-time ordered globally (stable): sort by (date, stock)
    bars.sort(key=lambda b: (b["date"], b["stock"]))
    return bars, label_rows


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    bars, labels = build()

    jsonl_path = os.path.join(here, "replay_corpus.jsonl")
    with open(jsonl_path, "w") as f:
        for b in bars:
            f.write(json.dumps(b) + "\n")

    labels_path = os.path.join(here, "labels.csv")
    with open(labels_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "event_type", "start_ts", "end_ts", "note"])
        for r in labels:
            w.writerow(r)

    # Summary
    by_sym = {}
    for b in bars:
        by_sym[b["stock"]] = by_sym.get(b["stock"], 0) + 1
    print(f"wrote {len(bars)} bars to {jsonl_path}")
    print(f"wrote {len(labels)} labeled events to {labels_path}")
    print("bars per symbol:", by_sym)
    print("event types:", sorted({r[1] for r in labels}))


if __name__ == "__main__":
    main()
