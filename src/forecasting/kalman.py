"""Local linear trend Kalman filter with Joseph-form stabilized covariance updates."""

import math
import numpy as np


class LocalLinearKalman:
    """State `x = [level, slope_per_second]` with transition `F = [[1, dt], [0, 1]]`."""

    def __init__(
        self,
        bucket_seconds: int = 10,
        *,
        q_level: float = 0.05,
        q_slope: float = 0.002,
        r_obs: float = 1.0,
        init_level_var: float = 4.0,
        init_slope_var: float = 0.25,
        covariance_floor: float = 1e-9,
    ) -> None:
        self.bucket_seconds = float(bucket_seconds)
        self.q_level = float(q_level)
        self.q_slope = float(q_slope)
        self.r_obs = float(r_obs)
        self.init_level_var = float(init_level_var)
        self.init_slope_var = float(init_slope_var)
        self.covariance_floor = float(covariance_floor)
        self.state: np.ndarray | None = None
        self.cov: np.ndarray | None = None
        self.corrupted = False
        self.error = ""

    def reset(self) -> None:
        self.state = None
        self.cov = None
        self.corrupted = False
        self.error = ""

    def _fail(self, reason: str) -> None:
        self.corrupted = True
        self.error = reason
        raise ValueError(reason)

    def advance_missing(self, steps: int = 1) -> None:
        if self.corrupted:
            raise ValueError(self.error or "Kalman 状态已损坏")
        if self.state is None or self.cov is None or steps <= 0:
            return
        dt = self.bucket_seconds * float(steps)
        transition = np.array([[1.0, dt], [0.0, 1.0]], dtype=np.float64)
        q_mat = np.array(
            [
                [self.q_level * dt, 0.0],
                [0.0, self.q_slope * dt],
            ],
            dtype=np.float64,
        )
        next_state = transition @ self.state
        next_cov = transition @ self.cov @ transition.T + q_mat
        next_cov = 0.5 * (next_cov + next_cov.T)
        next_cov[0, 0] = max(float(next_cov[0, 0]), self.covariance_floor)
        next_cov[1, 1] = max(float(next_cov[1, 1]), self.covariance_floor)
        if not (np.all(np.isfinite(next_state)) and np.all(np.isfinite(next_cov))):
            self._fail("Kalman 预测协方差出现非有限数值")
        self.state = next_state
        self.cov = next_cov

    def update(self, y: float) -> None:
        if self.corrupted:
            raise ValueError(self.error or "Kalman 状态已损坏")
        if not math.isfinite(y):
            self._fail("Kalman 接收到非有限观测值")
        val = float(y)
        if self.state is None or self.cov is None:
            scale = max(1.0, abs(val) * 0.05)
            self.state = np.array([val, 0.0], dtype=np.float64)
            self.cov = np.array(
                [
                    [self.init_level_var * (scale ** 2), 0.0],
                    [0.0, self.init_slope_var * ((scale / self.bucket_seconds) ** 2)],
                ],
                dtype=np.float64,
            )
            return

        dt = self.bucket_seconds
        transition = np.array([[1.0, dt], [0.0, 1.0]], dtype=np.float64)
        scale = max(1.0, abs(float(self.state[0])) * 0.02)
        q_mat = np.array(
            [
                [self.q_level * dt * (scale ** 2), 0.0],
                [0.0, self.q_slope * dt * ((scale / dt) ** 2)],
            ],
            dtype=np.float64,
        )
        r_eff = max(self.covariance_floor, self.r_obs * (scale ** 2))

        x_prior = transition @ self.state
        p_prior = transition @ self.cov @ transition.T + q_mat
        p_prior = 0.5 * (p_prior + p_prior.T)

        h_vec = np.array([[1.0, 0.0]], dtype=np.float64)
        innovation = val - float(x_prior[0])
        s_val = max(self.covariance_floor, float((h_vec @ p_prior @ h_vec.T)[0, 0]) + r_eff)
        gain = (p_prior @ h_vec.T) / s_val  # shape (2, 1)

        x_post = x_prior + (gain[:, 0] * innovation)
        ident = np.eye(2, dtype=np.float64)
        i_kh = ident - (gain @ h_vec)
        p_post = i_kh @ p_prior @ i_kh.T + r_eff * (gain @ gain.T)
        p_post = 0.5 * (p_post + p_post.T)
        p_post[0, 0] = max(float(p_post[0, 0]), self.covariance_floor)
        p_post[1, 1] = max(float(p_post[1, 1]), self.covariance_floor)

        if not (
            np.all(np.isfinite(x_post))
            and np.all(np.isfinite(p_post))
            and float(p_post[0, 0]) > 0.0
            and float(p_post[1, 1]) > 0.0
        ):
            self._fail("Kalman 递推更新后出现非有限或退化协方差")

        self.state = x_post
        self.cov = p_post

    def predict(self, horizon_buckets: int) -> float:
        if self.corrupted or self.state is None:
            raise ValueError(self.error or "Kalman 尚未初始化")
        lead_seconds = float(horizon_buckets) * self.bucket_seconds
        pred = float(self.state[0] + lead_seconds * self.state[1])
        if not math.isfinite(pred):
            self._fail("Kalman 预测结果非有限")
        return pred

    def slope_summary(self, z_score: float = 1.6448536269514722) -> dict[str, float] | None:
        if self.corrupted or self.state is None or self.cov is None:
            return None
        slope = float(self.state[1])
        std = math.sqrt(max(self.covariance_floor, float(self.cov[1, 1])))
        return {
            "per_second": slope,
            "std_per_second": std,
            "ci90_low": slope - z_score * std,
            "ci90_high": slope + z_score * std,
        }
