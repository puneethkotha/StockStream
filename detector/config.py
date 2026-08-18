"""Detector configuration. The only operating knobs are K (band width in scaled
deviations, swept by the backtest) and the decay half-life (bars)."""
from dataclasses import dataclass


@dataclass
class DetectorConfig:
    k: float = 4.0                 # anomaly threshold in robust/scaled deviations (swept)
    decay_halflife: float = 20.0  # EW half-life in bars for the adaptive band
    robust_window: int = 120      # rolling window for median / MAD
    hst_q: float = 0.92           # Half-Space Trees score threshold (corroborating)
    hst_trees: int = 25
    hst_height: int = 8
    hst_window: int = 250
    drift_boost_steps: int = 15   # bars of fast re-baselining after a drift signal
    fast_halflife: float = 6.0    # EW half-life during a drift boost
    # Drift runs on a volatility proxy |return| (mean-shift detectors cannot see a
    # variance change in a zero-mean return stream, but they see it in |return|).
    drift_proxy_scale: float = 1000.0
    ph_threshold: float = 8.0
    ph_delta: float = 0.5
    seed: int = 42

    @property
    def base_fading(self) -> float:
        return 1.0 - 0.5 ** (1.0 / max(1.0, self.decay_halflife))

    @property
    def fast_fading(self) -> float:
        return 1.0 - 0.5 ** (1.0 / max(1.0, self.fast_halflife))

    @classmethod
    def from_yaml(cls, path: str) -> "DetectorConfig":
        import yaml
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        fields = {k: v for k, v in data.items() if k in cls.__annotations__}
        return cls(**fields)
