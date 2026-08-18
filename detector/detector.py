"""
Drift-adaptive online anomaly detector.

Per symbol, one instance maintains:
  * a robust adaptive band on log returns - EW mean/variance (decayed, giving the
    drawn envelope) plus a median / MAD estimate for a robust z-score. A point is
    anomalous when the robust z exceeds K scaled MADs. This is the PRIMARY signal
    and is strong on clustered bursts (a halt/gap trips the band even when many
    points move together).
  * a River HalfSpaceTrees score on a small symbol-relative feature vector - a
    second, model-based signal. HST is the online isolation-forest variant; it is
    weak when anomalies cluster within a window, which is exactly why it CORROBORATES
    the robust band rather than replacing it.
  * River ADWIN + Page-Hinkley drift detectors on the return stream. On a drift
    signal the band's adaptation rate is boosted briefly so the detector
    re-baselines after a regime change instead of alert-storming every new bar.

The EW mean/variance is maintained directly (not via River's fixed-fading EWMean)
so the per-step fading factor can switch to `fast_fading` during a drift boost and
back to `base_fading` afterwards without discarding state.

Deterministic given a fixed seed. The same class powers the backtest and the live
sidecar so both decisions share inputs exactly.
"""
import math
from collections import deque
from statistics import median

from river import anomaly, drift

from .config import DetectorConfig


class SymbolDetector:
    def __init__(self, cfg: DetectorConfig):
        self.cfg = cfg
        self.K = cfg.k
        self._mean = 0.0
        self._var = 0.0
        self._inited = False
        self.rets = deque(maxlen=cfg.robust_window)
        self.hst = anomaly.HalfSpaceTrees(
            n_trees=cfg.hst_trees, height=cfg.hst_height,
            window_size=cfg.hst_window, seed=cfg.seed,
        )
        self.adwin = drift.ADWIN()
        self.ph = drift.PageHinkley(min_instances=30, delta=cfg.ph_delta, threshold=cfg.ph_threshold)
        self.boost = 0

    def _robust_z(self, r):
        if len(self.rets) < 10:
            return 0.0, 0.0, 1.0
        arr = sorted(self.rets)
        med = median(arr)
        mad = median([abs(x - med) for x in arr]) * 1.4826
        scale = mad if mad > 1e-9 else 1e-9
        return (r - med) / scale, med, scale

    @staticmethod
    def _squash(x, s):
        return min(1.0, abs(x) / s)

    def update(self, row):
        """row: dict with log_ret, rvol_5m, volume, vol_mean_20, vol_std_20.
        Returns the detector decision + drawn band for this bar."""
        r = row.get("log_ret")
        if r is None or (isinstance(r, float) and math.isnan(r)):
            std = math.sqrt(self._var) if self._var > 0 else 0.0
            return {
                "z": 0.0, "robust_z": 0.0, "hst_score": 0.0,
                "band_lo": self._mean - self.K * std, "band_hi": self._mean + self.K * std,
                "band_width": 2 * self.K * std, "mean": self._mean, "std": std,
                "adaptive_fired": False, "robust_fired": False, "hst_fired": False,
                "drift": False,
            }

        std = math.sqrt(self._var) if self._var > 0 else 0.0
        z = (r - self._mean) / std if std > 1e-12 else 0.0
        band_lo = self._mean - self.K * std
        band_hi = self._mean + self.K * std

        rz, med, scale = self._robust_z(r)

        vstd = row.get("vol_std_20") or 0.0
        vmean = row.get("vol_mean_20") or 0.0
        vol_z = (row.get("volume", 0.0) - vmean) / vstd if vstd and vstd > 1e-9 else 0.0

        feat = {
            "rz": self._squash(rz, 12.0),
            "z": self._squash(z, 12.0),
            "vol_z": self._squash(vol_z, 12.0),
        }
        hst_score = self.hst.score_one(feat)
        self.hst.learn_one(feat)

        robust_fired = abs(rz) > self.K
        hst_fired = hst_score > self.cfg.hst_q
        adaptive_fired = robust_fired or hst_fired

        # drift on a volatility proxy |return|: a regime change shifts the mean of
        # |return| even though the raw return stream stays zero-mean.
        proxy = abs(r)
        self.adwin.update(proxy)
        self.ph.update(proxy * self.cfg.drift_proxy_scale)
        drift_flag = bool(self.adwin.drift_detected or self.ph.drift_detected)
        if drift_flag:
            self.boost = self.cfg.drift_boost_steps

        # EW update with per-step fading (fast during a drift boost)
        if self.boost > 0:
            a = self.cfg.fast_fading
            self.boost -= 1
        else:
            a = self.cfg.base_fading
        if not self._inited:
            self._mean, self._var, self._inited = r, 0.0, True
        else:
            prev = self._mean
            self._mean = (1 - a) * self._mean + a * r
            self._var = (1 - a) * self._var + a * (r - prev) ** 2
        self.rets.append(r)

        return {
            "z": z, "robust_z": rz, "hst_score": hst_score,
            "band_lo": band_lo, "band_hi": band_hi, "band_width": 2 * self.K * std,
            "mean": self._mean, "std": std,
            "adaptive_fired": adaptive_fired, "robust_fired": robust_fired,
            "hst_fired": hst_fired, "drift": drift_flag,
        }


class EnsembleDetector:
    """Manages one SymbolDetector per symbol."""

    def __init__(self, cfg: DetectorConfig):
        self.cfg = cfg
        self.detectors = {}

    def update(self, row):
        sym = row["stock"]
        det = self.detectors.get(sym)
        if det is None:
            det = self.detectors[sym] = SymbolDetector(self.cfg)
        return det.update(row)
