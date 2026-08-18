# StockStream backtest: adaptive vs static

Corpus: 11700 bars, 6 symbols, 5 trading days, 17 labeled events (earnings gaps, drawdowns, halts, shocks).
Matching: range-based (existence), merge_gap=3min, pad=60s.

```
                      recall  precision  false alerts/day     F1
static (5%/3%)        0.5294     0.4545               6.0 0.4891
adaptive matched-R    0.7647     0.8846               0.6 0.8203
adaptive F1-optimal   0.7647     0.8846               0.6 0.8203
                      10.0x fewer false alerts at matched recall
```

AUC-PR across the primary robust-z sweep: 0.1533.

at recall R=0.7647 (>= static's 0.5294) on 17 labeled events across 6 symbols, the adaptive detector fired 0.6 false alerts/day vs the static baseline's 6.0 (10.0x fewer); it also dominates on precision (0.8846 vs 0.4545).
