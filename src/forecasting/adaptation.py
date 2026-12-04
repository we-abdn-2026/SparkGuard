"""Bounded, robust-clipped online residual bias adapter with epoch and dedup guards."""

from collections import deque
import math
import numpy as np


class ResidualBiasAdapter:
    """Bounded EWMA residual bias estimator that never mutates primary model weights."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        default_lr: float = 0.02,
        changepoint_lr: float = 0.1,
        clip_mad_multiple: float = 3.0,
        bound_mad_multiple: float = 5.0,
        lag_decay: float = 0.9,
        horizon_decay: float = 0.97,
        max_feedback_lag_buckets: int = 120,
    ) -> None:
        self.enabled = bool(enabled)
        self.default_lr = float(default_lr)
        self.changepoint_lr = float(changepoint_lr)
        self.clip_mad_multiple = float(clip_mad_multiple)
        self.bound_mad_multiple = float(bound_mad_multiple)
        self.lag_decay = float(lag_decay)
        self.horizon_decay = float(horizon_decay)
        self.max_feedback_lag_buckets = int(max_feedback_lag_buckets)
        self.context_epoch: int = 0
        self.bias: float = 0.0
        self.history: deque[float] = deque(maxlen=128)
        self._seen_keys: deque[tuple[int, int, int]] = deque(maxlen=1024)
        self._seen_set: set[tuple[int, int, int]] = set()
        self.rejected_feedback_count = 0

    def reset(self, context_epoch: int = 0) -> None:
        self.context_epoch = int(context_epoch)
        self.bias = 0.0
        self.history.clear()
        self._seen_keys.clear()
        self._seen_set.clear()
        self.rejected_feedback_count = 0

    def _robust_scale(self, reference_value: float) -> float:
        floor = max(1e-3, abs(reference_value) * 0.005)
        if len(self.history) < 6:
            return max(floor, 1.0)
        arr = np.asarray(self.history, dtype=np.float64)
        med = float(np.median(arr))
        mad = float(np.median(np.abs(arr - med)))
        return max(floor, 1.4826 * mad)

    def update_from_feedback(
        self,
        *,
        feedback_epoch: int,
        origin_bucket: int,
        target_bucket: int,
        base_residual: float,
        reference_value: float,
        changepoint_boost: bool = False,
    ) -> bool:
        if not self.enabled:
            return False
        if not math.isfinite(base_residual):
            self.rejected_feedback_count += 1
            return False
        lag = int(target_bucket) - int(origin_bucket)
        key = (int(feedback_epoch), int(origin_bucket), int(target_bucket))
        if (
            int(feedback_epoch) != self.context_epoch
            or lag < 1
            or lag > self.max_feedback_lag_buckets
            or key in self._seen_set
        ):
            self.rejected_feedback_count += 1
            return False

        if len(self._seen_keys) == self._seen_keys.maxlen:
            oldest = self._seen_keys.popleft()
            self._seen_set.discard(oldest)
        self._seen_keys.append(key)
        self._seen_set.add(key)

        scale = self._robust_scale(reference_value)
        self.history.append(float(base_residual))
        innovation = float(base_residual) - self.bias
        clipped_step = max(
            -self.clip_mad_multiple * scale,
            min(self.clip_mad_multiple * scale, innovation),
        )
        lr = min(0.1, self.changepoint_lr if changepoint_boost else self.default_lr)
        decay_weight = self.lag_decay ** max(0, lag - 1)
        next_bias = self.bias + lr * decay_weight * clipped_step
        bound = self.bound_mad_multiple * scale
        self.bias = max(-bound, min(bound, next_bias))
        return True

    def offset_for_horizon(self, horizon_buckets: int) -> float:
        if not self.enabled:
            return 0.0
        return float(self.bias * (self.horizon_decay ** max(0, int(horizon_buckets) - 1)))
