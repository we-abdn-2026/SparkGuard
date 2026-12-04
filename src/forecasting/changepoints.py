"""Online changepoint clues (Two-sided CUSUM + Page-Hinkley) on frozen 1-step residuals.

Never alters baseline or triggers line control; outputs statistical change clues only.
"""

from collections import deque
import math
from typing import Any
import numpy as np


class ResidualChangepointMonitor:
    """Operates strictly on pre-update 1-step forecast residuals."""

    def __init__(
        self,
        *,
        scale_window: int = 128,
        cusum_slack_k: float = 0.5,
        cusum_threshold_h: float = 4.5,
        ph_delta: float = 0.2,
        ph_lambda: float = 12.0,
        cooldown_buckets: int = 5,
    ) -> None:
        self.scale_window = int(scale_window)
        self.cusum_slack_k = float(cusum_slack_k)
        self.cusum_threshold_h = float(cusum_threshold_h)
        self.ph_delta = float(ph_delta)
        self.ph_lambda = float(ph_lambda)
        self.cooldown_buckets = int(cooldown_buckets)
        self.residuals: deque[float] = deque(maxlen=self.scale_window)
        self.cusum_pos = 0.0
        self.cusum_neg = 0.0
        self.ph_mean = 0.0
        self.ph_count = 0
        self.ph_cum_pos = 0.0
        self.ph_min_pos = 0.0
        self.ph_cum_neg = 0.0
        self.ph_max_neg = 0.0
        self.cooldown_remaining = 0
        self.last_detected: dict[str, Any] | None = None

    def reset(self) -> None:
        self.residuals.clear()
        self.cusum_pos = 0.0
        self.cusum_neg = 0.0
        self.ph_mean = 0.0
        self.ph_count = 0
        self.ph_cum_pos = 0.0
        self.ph_min_pos = 0.0
        self.ph_cum_neg = 0.0
        self.ph_max_neg = 0.0
        self.cooldown_remaining = 0
        self.last_detected = None

    def _robust_scale(self, fallback_ref: float) -> float:
        floor = max(1e-3, abs(fallback_ref) * 0.005)
        if len(self.residuals) < 8:
            return max(floor, 1.0)
        arr = np.asarray(self.residuals, dtype=np.float64)
        med = float(np.median(arr))
        mad = float(np.median(np.abs(arr - med)))
        return max(floor, 1.4826 * mad)

    def observe(
        self,
        *,
        one_step_residual: float,
        reference_level: float,
        bucket_index: int,
        end_utc: float,
    ) -> dict[str, Any]:
        if not math.isfinite(one_step_residual):
            raise ValueError("变点检测收到非有限一步预测残差")

        scale = self._robust_scale(reference_level)
        z = float(one_step_residual) / scale
        # Clip extreme single-bucket spikes from permanently saturating Page-Hinkley mean.
        z_clipped = max(-10.0, min(10.0, z))
        self.residuals.append(float(one_step_residual))

        if self.cooldown_remaining > 0:
            self.cooldown_remaining -= 1

        self.cusum_pos = max(0.0, self.cusum_pos + z_clipped - self.cusum_slack_k)
        self.cusum_neg = max(0.0, self.cusum_neg - z_clipped - self.cusum_slack_k)
        cusum_score = max(self.cusum_pos, self.cusum_neg)

        self.ph_count += 1
        self.ph_mean += (z_clipped - self.ph_mean) / float(self.ph_count)
        self.ph_cum_pos += z_clipped - self.ph_mean - self.ph_delta
        self.ph_min_pos = min(self.ph_min_pos, self.ph_cum_pos)
        ph_pos_score = self.ph_cum_pos - self.ph_min_pos

        self.ph_cum_neg += z_clipped - self.ph_mean + self.ph_delta
        self.ph_max_neg = max(self.ph_max_neg, self.ph_cum_neg)
        ph_neg_score = self.ph_max_neg - self.ph_cum_neg
        ph_score = max(ph_pos_score, ph_neg_score)

        warm_enough = len(self.residuals) >= 10
        cusum_hit = warm_enough and cusum_score >= self.cusum_threshold_h
        ph_hit = warm_enough and ph_score >= self.ph_lambda
        detected = bool(cusum_hit or ph_hit)

        algorithm = (
            "cusum+page_hinkley"
            if (cusum_hit and ph_hit)
            else "cusum"
            if cusum_hit
            else "page_hinkley"
            if ph_hit
            else "none"
        )
        direction = (
            "upward"
            if (self.cusum_pos >= self.cusum_neg and ph_pos_score >= ph_neg_score)
            else "downward"
        )

        if detected:
            self.last_detected = {
                "bucket_index": int(bucket_index),
                "detected_at_utc": round(float(end_utc), 6),
                "algorithm": algorithm,
                "direction": direction,
                "cusum_score": round(cusum_score, 4),
                "page_hinkley_score": round(ph_score, 4),
            }
            # Reset accumulators after firing so subsequent shifts can be localized cleanly,
            # while keeping a short adaptation boost window active.
            self.cusum_pos = 0.0
            self.cusum_neg = 0.0
            self.ph_cum_pos = 0.0
            self.ph_min_pos = 0.0
            self.ph_cum_neg = 0.0
            self.ph_max_neg = 0.0
            self.cooldown_remaining = self.cooldown_buckets

        return {
            "detected": detected,
            "adaptation_boost_active": detected or self.cooldown_remaining > 0,
            "algorithm": algorithm,
            "cusum_score": round(cusum_score, 4),
            "page_hinkley_score": round(ph_score, 4),
            "last_detected": self.last_detected,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "detected": self.cooldown_remaining == self.cooldown_buckets and self.last_detected is not None,
            "adaptation_boost_active": self.cooldown_remaining > 0,
            "cusum_score": round(max(self.cusum_pos, self.cusum_neg), 4),
            "page_hinkley_score": round(
                max(self.ph_cum_pos - self.ph_min_pos, self.ph_max_neg - self.ph_cum_neg),
                4,
            ),
            "last_detected": self.last_detected,
        }
