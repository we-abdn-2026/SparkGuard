"""Finite-sample rolling conformal calibration with distinct 80% (p10-p90) and 90% (p05-p95) intervals."""

from collections import deque
import math
from typing import Any
import numpy as np

from src.forecasting.contracts import (
    MAX_RESIDUAL_WINDOW,
    WARMUP_MIN_MATURED_RESIDUALS,
    WARMUP_MIN_VALID_BUCKETS,
)


class HorizonConformalCalibrator:
    """Maintains per-horizon bounded matured residuals and recent empirical coverage."""

    def __init__(
        self,
        horizons: list[int] | tuple[int, ...],
        *,
        enabled: bool = True,
        window_size: int = MAX_RESIDUAL_WINDOW,
        min_valid_buckets: int = WARMUP_MIN_VALID_BUCKETS,
        min_matured_residuals: int = WARMUP_MIN_MATURED_RESIDUALS,
        clamp_bounds: tuple[float, float] | None = None,
    ) -> None:
        self.horizons = tuple(sorted(set(int(h) for h in horizons)))
        self.enabled = bool(enabled)
        self.window_size = int(window_size)
        self.min_valid_buckets = int(min_valid_buckets)
        self.min_matured_residuals = int(min_matured_residuals)
        self.clamp_bounds = clamp_bounds
        self._abs_residuals: dict[int, deque[float]] = {
            h: deque(maxlen=self.window_size) for h in self.horizons
        }
        self._hits_80: dict[int, deque[bool]] = {
            h: deque(maxlen=self.window_size) for h in self.horizons
        }
        self._hits_90: dict[int, deque[bool]] = {
            h: deque(maxlen=self.window_size) for h in self.horizons
        }

    def reset(self, horizons: list[int] | tuple[int, ...] | None = None) -> None:
        if horizons is not None:
            self.horizons = tuple(sorted(set(int(h) for h in horizons)))
        self._abs_residuals = {h: deque(maxlen=self.window_size) for h in self.horizons}
        self._hits_80 = {h: deque(maxlen=self.window_size) for h in self.horizons}
        self._hits_90 = {h: deque(maxlen=self.window_size) for h in self.horizons}

    def record_matured(
        self,
        *,
        horizon: int,
        actual: float,
        predicted_median: float,
        issued_interval80: tuple[float, float] | None,
        issued_interval90: tuple[float, float] | None,
    ) -> None:
        h = int(horizon)
        if h not in self._abs_residuals:
            return
        if not (math.isfinite(actual) and math.isfinite(predicted_median)):
            return
        if issued_interval80 is not None:
            low80, high80 = issued_interval80
            self._hits_80[h].append(bool(low80 <= actual <= high80))
        if issued_interval90 is not None:
            low90, high90 = issued_interval90
            self._hits_90[h].append(bool(low90 <= actual <= high90))
        self._abs_residuals[h].append(abs(float(actual) - float(predicted_median)))

    @staticmethod
    def _order_stat_radius(scores: deque[float], nominal_coverage: float) -> float:
        sorted_scores = np.sort(np.asarray(scores, dtype=np.float64))
        n = int(sorted_scores.shape[0])
        rank = min(n, max(1, math.ceil((n + 1) * nominal_coverage)))
        return float(sorted_scores[rank - 1])

    def _clamp(self, value: float) -> float:
        if self.clamp_bounds is None:
            return value
        return max(self.clamp_bounds[0], min(self.clamp_bounds[1], value))

    def calibrate_point(
        self,
        *,
        horizon: int,
        point_forecast: float,
        valid_bucket_count: int,
        bucket_seconds: int,
    ) -> dict[str, Any]:
        h = int(horizon)
        scores = self._abs_residuals.get(h, deque())
        cal_count = len(scores)
        hits80 = self._hits_80.get(h, deque())
        hits90 = self._hits_90.get(h, deque())
        denom = len(hits80)
        cov80 = (sum(1 for hit in hits80 if hit) / denom) if denom > 0 else None
        cov90 = (sum(1 for hit in hits90 if hit) / len(hits90)) if len(hits90) > 0 else None

        if valid_bucket_count < self.min_valid_buckets:
            return {
                "horizon_buckets": h,
                "lead_seconds": h * int(bucket_seconds),
                "status": "warmup",
                "reason": f"valid_buckets_below_{self.min_valid_buckets}",
                "p10": None,
                "p50": None,
                "p90": None,
                "interval90": None,
                "calibration_count": cal_count,
                "recent_coverage80": None if cov80 is None else round(cov80, 4),
                "recent_coverage90": None if cov90 is None else round(cov90, 4),
                "coverage_denominator": denom,
            }

        if not self.enabled:
            median = self._clamp(float(point_forecast))
            return {
                "horizon_buckets": h,
                "lead_seconds": h * int(bucket_seconds),
                "status": "ok",
                "reason": "conformal_disabled",
                "p10": None,
                "p50": round(median, 6),
                "p90": None,
                "interval90": None,
                "calibration_count": cal_count,
                "recent_coverage80": None,
                "recent_coverage90": None,
                "coverage_denominator": 0,
            }

        if cal_count < self.min_matured_residuals:
            return {
                "horizon_buckets": h,
                "lead_seconds": h * int(bucket_seconds),
                "status": "warmup",
                "reason": f"matured_residuals_below_{self.min_matured_residuals}",
                "p10": None,
                "p50": None,
                "p90": None,
                "interval90": None,
                "calibration_count": cal_count,
                "recent_coverage80": None if cov80 is None else round(cov80, 4),
                "recent_coverage90": None if cov90 is None else round(cov90, 4),
                "coverage_denominator": denom,
            }

        q80 = self._order_stat_radius(scores, 0.80)
        q90 = max(q80, self._order_stat_radius(scores, 0.90))
        p50 = self._clamp(float(point_forecast))
        p10 = self._clamp(p50 - q80)
        p90 = self._clamp(p50 + q80)
        p05 = self._clamp(p50 - q90)
        p95 = self._clamp(p50 + q90)
        # Guarantee monotonic quantile ordering p05 <= p10 <= p50 <= p90 <= p95.
        p10 = min(p10, p50)
        p05 = min(p05, p10)
        p90 = max(p90, p50)
        p95 = max(p95, p90)

        return {
            "horizon_buckets": h,
            "lead_seconds": h * int(bucket_seconds),
            "status": "ok",
            "reason": "",
            "p10": round(p10, 6),
            "p50": round(p50, 6),
            "p90": round(p90, 6),
            "interval90": [round(p05, 6), round(p95, 6)],
            "calibration_count": cal_count,
            "recent_coverage80": None if cov80 is None else round(cov80, 4),
            "recent_coverage90": None if cov90 is None else round(cov90, 4),
            "coverage_denominator": denom,
        }

    def aggregate_coverage(self) -> dict[str, Any]:
        total = sum(len(v) for v in self._hits_80.values())
        if total == 0:
            return {
                "recent_coverage80": None,
                "recent_coverage90": None,
                "coverage_denominator": 0,
            }
        hits80 = sum(sum(1 for x in v if x) for v in self._hits_80.values())
        hits90 = sum(sum(1 for x in v if x) for v in self._hits_90.values())
        total90 = sum(len(v) for v in self._hits_90.values())
        return {
            "recent_coverage80": round(hits80 / total, 4),
            "recent_coverage90": round(hits90 / total90, 4) if total90 > 0 else None,
            "coverage_denominator": total,
        }
