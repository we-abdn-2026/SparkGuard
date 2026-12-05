"""Damped Holt exponential smoothing with fixed hyperparameters."""

import math


class DampedHolt:
    """Fixed `alpha=0.2, beta=0.05, phi=0.98`; exports slope in metric units / second."""

    def __init__(
        self,
        bucket_seconds: int = 10,
        *,
        alpha: float = 0.2,
        beta: float = 0.05,
        phi: float = 0.98,
    ) -> None:
        self.bucket_seconds = float(bucket_seconds)
        self.alpha = float(alpha)
        self.beta = float(beta)
        self.phi = float(phi)
        self.level: float | None = None
        self.trend: float = 0.0
        self.corrupted = False
        self.error = ""

    def reset(self) -> None:
        self.level = None
        self.trend = 0.0
        self.corrupted = False
        self.error = ""

    def _damped_sum(self, steps: int) -> float:
        if steps <= 0:
            return 0.0
        if abs(1.0 - self.phi) < 1e-9:
            return float(steps)
        return self.phi * (1.0 - (self.phi ** steps)) / (1.0 - self.phi)

    def advance_missing(self, steps: int = 1) -> None:
        if self.corrupted:
            raise ValueError(self.error or "Holt 状态已损坏")
        if self.level is None or steps <= 0:
            return
        next_level = self.level + self._damped_sum(steps) * self.trend
        next_trend = (self.phi ** steps) * self.trend
        if not (math.isfinite(next_level) and math.isfinite(next_trend)):
            self.corrupted = True
            self.error = "Holt 缺失步推进出现非有限数值"
            raise ValueError(self.error)
        self.level = next_level
        self.trend = next_trend

    def update(self, y: float) -> None:
        if self.corrupted:
            raise ValueError(self.error or "Holt 状态已损坏")
        if not math.isfinite(y):
            self.corrupted = True
            self.error = "Holt 接收到非有限观测值"
            raise ValueError(self.error)
        val = float(y)
        if self.level is None:
            self.level = val
            self.trend = 0.0
            return
        prev_level = self.level
        prev_trend = self.trend
        new_level = self.alpha * val + (1.0 - self.alpha) * (prev_level + self.phi * prev_trend)
        new_trend = self.beta * (new_level - prev_level) + (1.0 - self.beta) * self.phi * prev_trend
        if not (math.isfinite(new_level) and math.isfinite(new_trend)):
            self.corrupted = True
            self.error = "Holt 更新后出现非有限状态"
            raise ValueError(self.error)
        self.level = new_level
        self.trend = new_trend

    def predict(self, horizon_buckets: int) -> float:
        if self.corrupted or self.level is None:
            raise ValueError(self.error or "Holt 尚未初始化")
        pred = self.level + self._damped_sum(int(horizon_buckets)) * self.trend
        if not math.isfinite(pred):
            self.corrupted = True
            self.error = "Holt 预测结果非有限"
            raise ValueError(self.error)
        return float(pred)

    def slope_per_second(self) -> float | None:
        if self.corrupted or self.level is None:
            return None
        return float((self.phi * self.trend) / self.bucket_seconds)
