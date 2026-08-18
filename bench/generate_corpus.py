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

Design choices that make the static/adaptive comparison meaningful and honest:
  * Per-symbol volatility heterogeneity. Volatile names (TSLA, NVDA) have much
    wider 1-minute high-low spreads than calm names (AAPL, MSFT). A single global
    3% volatility threshold is therefore mis-calibrated: it trips on the volatile
    names' NORMAL bars (false alerts) while a per-symbol adaptive band does not.
  * Overnight gap events (gap_only) with a calm intraday reaction. The static
    single-bar rules compare open-vs-close and high-vs-low WITHIN one bar, so a
    gap between yesterday's close and today's open is invisible to them; the
    adaptive detector sees it as a large cross-bar return. This is a structural
    weakness of single-bar thresholds, not a tuned strawman.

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

DAYS = [datetime(2024, 3, d, tzinfo=ET) for d in (4, 5, 6, 7, 8)]
SESSION_MINUTES = 390  # 09:30 -> 16:00 exclusive

# start_price, sigma_ann (return vol), base_vol_per_min, typ_spread (typical
# 1-min high-low fraction). typ_spread is what drives the static 3% volatility
# rule's per-symbol mis-calibration.
SYMBOLS = {
    "AAPL":  (185.0, 0.26, 420_000, 0.0038),
    "MSFT":  (410.0, 0.22, 300_000, 0.0032),
    "GOOGL": (140.0, 0.34, 360_000, 0.0044),
    "AMZN":  (175.0, 0.40, 380_000, 0.0052),
    "NVDA":  (820.0, 0.58, 480_000, 0.0060),
    "TSLA":  (195.0, 0.66, 620_000, 0.0074),
}

MIN_PER_YEAR = 252 * SESSION_MINUTES

# Injected events. Types:
#   earnings_gap : overnight open gap + volatile reaction (caught by both)
#   gap_only     : overnight open gap, calm intraday (static structurally misses)
#   drawdown     : negative session drift with sharp shock minutes
#   halt         : frozen block (volume 0) then a resume jump
#   shock        : a single sharp minute (spike or drop)
#   subtle_shock : a single borderline minute (~3 sigma for that symbol) - real but
#                  near the noise floor, so it creates a genuine precision/recall
#                  tradeoff as K is swept (and is invisible to the static rules).
EVENTS = [
    ("NVDA", 2, "earnings_gap", {"gap": 0.12, "react_min": 60, "shocks": [3, 9, 17]}),
    ("TSLA", 3, "gap_only",     {"gap": -0.10, "window_min": 6}),
    ("AAPL", 1, "gap_only",     {"gap": 0.075, "window_min": 6}),
    ("AMZN", 1, "drawdown",     {"session_ret": -0.088, "shocks": [40, 150, 300]}),
    ("GOOGL", 4, "drawdown",    {"session_ret": -0.081, "shocks": [55, 175, 290]}),
    ("TSLA", 1, "halt",         {"start": 90, "length": 25, "resume": -0.075}),
    ("NVDA", 4, "halt",         {"start": 240, "length": 20, "resume": 0.065}),
    ("MSFT", 0, "shock",        {"minute": 200, "ret": -0.062}),
    ("AAPL", 3, "shock",        {"minute": 210, "ret": 0.045}),
    ("GOOGL", 2, "shock",       {"minute": 120, "ret": -0.05}),
    ("AMZN", 4, "shock",        {"minute": 160, "ret": 0.055}),
    # borderline events (sigma multiples for that symbol), spread across the range
    ("MSFT", 2, "subtle_shock", {"minute": 95,  "sigma": 3.0}),
    ("AAPL", 4, "subtle_shock", {"minute": 300, "sigma": 3.4}),
    ("GOOGL", 0, "subtle_shock", {"minute": 250, "sigma": 3.8}),
    ("AMZN", 2, "subtle_shock", {"minute": 60,  "sigma": 2.8}),
    ("NVDA", 0, "subtle_shock", {"minute": 330, "sigma": 4.2}),
    ("MSFT", 4, "subtle_shock", {"minute": 140, "sigma": 3.6}),
]


def ushape(i):
    x = i / (SESSION_MINUTES - 1)
    return 1.0 + 2.2 * (math.exp(-x / 0.12) + math.exp(-(1.0 - x) / 0.12))


def iso(dt):
    return dt.isoformat()


def build():
    rng = random.Random(SEED)
    bars = []
    label_rows = []

    ev_by_sd = {}
    for sym, di, etype, params in EVENTS:
        ev_by_sd.setdefault((sym, di), []).append((etype, params))

    for sym, (start_price, sigma_ann, base_vol, typ_spread) in SYMBOLS.items():
        sig_min = sigma_ann / math.sqrt(MIN_PER_YEAR)
        prev_close = start_price
        for di, day in enumerate(DAYS):
            session_open_dt = day.replace(hour=9, minute=30, second=0, microsecond=0)
            events = ev_by_sd.get((sym, di), [])
            etypes = {e[0]: e[1] for e in events}

            drift = 0.0
            sess_vol_mult = 1.0
            open_gap = 0.0
            shock_minutes = {}
            halt = None

            if "earnings_gap" in etypes:
                p = etypes["earnings_gap"]
                open_gap = p["gap"]
                sess_vol_mult = 2.4
                for j, m in enumerate(p["shocks"]):
                    shock_minutes[m] = (1 if j % 2 == 0 else -1) * (5.0 * sig_min + 0.012)
            if "gap_only" in etypes:
                open_gap = etypes["gap_only"]["gap"]  # calm reaction: no vol mult, no shocks
            if "drawdown" in etypes:
                p = etypes["drawdown"]
                drift = math.log(1.0 + p["session_ret"]) / SESSION_MINUTES
                sess_vol_mult = max(sess_vol_mult, 1.8)
                for m in p["shocks"]:
                    shock_minutes[m] = -(6.0 * sig_min + 0.015)
            if "shock" in etypes:
                p = etypes["shock"]
                shock_minutes[p["minute"]] = math.log(1.0 + p["ret"])
            if "subtle_shock" in etypes:
                p = etypes["subtle_shock"]
                sign = 1 if (p["minute"] % 2 == 0) else -1
                shock_minutes[p["minute"]] = sign * p["sigma"] * sig_min
            if "halt" in etypes:
                halt = etypes["halt"]

            day_open_price = prev_close * (1.0 + open_gap)
            cur = day_open_price

            for i in range(SESSION_MINUTES):
                ts = session_open_dt + timedelta(minutes=i)
                o = cur

                in_halt = False
                resume_ret = None
                if halt is not None:
                    hs, hl = halt["start"], halt["length"]
                    if hs <= i < hs + hl:
                        in_halt = True
                    elif i == hs + hl:
                        resume_ret = math.log(1.0 + halt["resume"])

                if in_halt:
                    bars.append({"stock": sym, "date": iso(ts), "open": round(o, 4),
                                 "high": round(o, 4), "low": round(o, 4),
                                 "close": round(o, 4), "volume": 0})
                    continue

                if i in shock_minutes:
                    r = shock_minutes[i]
                elif resume_ret is not None:
                    r = resume_ret
                else:
                    local_sig = sig_min * ushape(i) ** 0.5 * sess_vol_mult
                    r = rng.gauss(drift, local_sig)

                c = o * math.exp(r)
                # intrabar high-low: half-normal spread scaled by symbol typ_spread,
                # intraday U-shape, session vol; always covers the open-close move.
                spread = abs(rng.gauss(0.0, typ_spread)) * ushape(i) ** 0.5 * sess_vol_mult
                span = max(spread, abs(r) * 1.05)
                hi = max(o, c) * (1.0 + span / 2.0)
                lo = min(o, c) * (1.0 - span / 2.0)

                vol_mult = ushape(i) * (1.0 + max(-0.6, rng.gauss(0.0, 0.28)))
                if i in shock_minutes or resume_ret is not None:
                    vol_mult *= 3.0
                vol = max(1000, int(base_vol * vol_mult))

                bars.append({"stock": sym, "date": iso(ts), "open": round(o, 4),
                             "high": round(hi, 4), "low": round(lo, 4),
                             "close": round(c, 4), "volume": vol})
                cur = c

            if events:
                if "earnings_gap" in etypes:
                    ls = session_open_dt
                    le = session_open_dt + timedelta(minutes=etypes["earnings_gap"]["react_min"])
                    note = "earnings_gap"
                elif "gap_only" in etypes:
                    ls = session_open_dt
                    le = session_open_dt + timedelta(minutes=etypes["gap_only"]["window_min"])
                    note = "gap_only"
                elif "drawdown" in etypes:
                    ls = session_open_dt
                    le = session_open_dt + timedelta(minutes=SESSION_MINUTES - 1)
                    note = "drawdown"
                elif "halt" in etypes:
                    hs, hl = halt["start"], halt["length"]
                    ls = session_open_dt + timedelta(minutes=hs)
                    le = session_open_dt + timedelta(minutes=hs + hl + 5)
                    note = "halt"
                elif "shock" in etypes:
                    m = etypes["shock"]["minute"]
                    ls = session_open_dt + timedelta(minutes=m - 1)
                    le = session_open_dt + timedelta(minutes=m + 2)
                    note = "shock"
                elif "subtle_shock" in etypes:
                    m = etypes["subtle_shock"]["minute"]
                    ls = session_open_dt + timedelta(minutes=m - 1)
                    le = session_open_dt + timedelta(minutes=m + 2)
                    note = "subtle_shock"
                label_rows.append((sym, note, iso(ls), iso(le), note))

            prev_close = cur

    bars.sort(key=lambda b: (b["date"], b["stock"]))
    return bars, label_rows


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    bars, labels = build()

    with open(os.path.join(here, "replay_corpus.jsonl"), "w") as f:
        for b in bars:
            f.write(json.dumps(b) + "\n")
    with open(os.path.join(here, "labels.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "event_type", "start_ts", "end_ts", "note"])
        for r in labels:
            w.writerow(r)

    by_sym = {}
    for b in bars:
        by_sym[b["stock"]] = by_sym.get(b["stock"], 0) + 1
    print(f"wrote {len(bars)} bars, {len(labels)} labeled events")
    print("bars per symbol:", by_sym)
    print("event types:", sorted({r[1] for r in labels}))


if __name__ == "__main__":
    main()
