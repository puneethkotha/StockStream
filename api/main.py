#!/usr/bin/env python3
"""
Thin read API over RisingWave's Postgres wire. Serves the feature and anomaly
series the terminal UI needs, plus a WebSocket that streams new anomaly rows for a
symbol. RisingWave is both the processor and the serving store, so this layer is a
stateless proxy - no ORM, no cache, no second database.

Endpoints:
  GET  /health
  GET  /symbols
  GET  /features/{symbol}?limit=N       recent feature rows
  GET  /anomalies/{symbol}?limit=N      recent decision rows (band + flags)
  GET  /backtest                        the committed backtest report
  WS   /ws/anomalies/{symbol}           push new anomaly rows as they appear

Env: RW_HOST (risingwave), RW_PORT (4566), RW_DB (dev), RW_USER (root)
Run: uvicorn api.main:app --host 0.0.0.0 --port 8000
"""
import asyncio
import json
import os

import psycopg2
import psycopg2.extras
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

RW = dict(host=os.environ.get("RW_HOST", "risingwave"),
          port=int(os.environ.get("RW_PORT", "4566")),
          dbname=os.environ.get("RW_DB", "dev"),
          user=os.environ.get("RW_USER", "root"))

app = FastAPI(title="StockStream read API", version="2.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def query(sql, params=None):
    conn = psycopg2.connect(**RW)
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params or ())
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


@app.get("/health")
def health():
    try:
        query("SELECT 1 AS ok")
        return {"status": "ok"}
    except Exception as e:  # noqa: BLE001
        return {"status": "degraded", "error": str(e)}


@app.get("/symbols")
def symbols():
    rows = query("SELECT DISTINCT stock FROM features WHERE stock <> 'PROBE' ORDER BY stock")
    return [r["stock"] for r in rows]


@app.get("/features/{symbol}")
def features(symbol: str, limit: int = 500):
    return query(
        "SELECT ts, close, vwap_5m, sma_5m, sma_20m, rvol_5m, log_ret "
        "FROM features WHERE stock = %s ORDER BY ts DESC LIMIT %s",
        (symbol, min(limit, 5000)))[::-1]


@app.get("/anomalies/{symbol}")
def anomalies(symbol: str, limit: int = 500):
    return query(
        "SELECT ts, close, band_lo, band_hi, robust_z, rvol_5m, "
        "static_fired, adaptive_fired, drift_flag "
        "FROM anomalies WHERE stock = %s ORDER BY ts DESC LIMIT %s",
        (symbol, min(limit, 5000)))[::-1]


@app.get("/backtest")
def backtest():
    path = os.path.join(os.path.dirname(__file__), "..", "bench", "backtest_report.json")
    with open(path) as f:
        r = json.load(f)
    return {k: r[k] for k in (
        "static_baseline", "adaptive_f1_optimal", "adaptive_matched_recall",
        "false_alert_reduction_at_matched_recall", "adaptive_auc_pr_primary_sweep",
        "labeled_events", "symbols", "trading_days")}


@app.websocket("/ws/anomalies/{symbol}")
async def ws_anomalies(ws: WebSocket, symbol: str):
    await ws.accept()
    last_ts = None
    try:
        while True:
            if last_ts is None:
                rows = query("SELECT ts, close, band_lo, band_hi, robust_z, "
                             "static_fired, adaptive_fired, drift_flag FROM anomalies "
                             "WHERE stock = %s ORDER BY ts DESC LIMIT 200", (symbol,))[::-1]
            else:
                rows = query("SELECT ts, close, band_lo, band_hi, robust_z, "
                             "static_fired, adaptive_fired, drift_flag FROM anomalies "
                             "WHERE stock = %s AND ts > %s ORDER BY ts LIMIT 500",
                             (symbol, last_ts))
            if rows:
                last_ts = rows[-1]["ts"]
                await ws.send_text(json.dumps(rows, default=str))
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return
