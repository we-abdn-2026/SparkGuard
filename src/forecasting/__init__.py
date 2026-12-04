"""Bounded streaming time-series forecasting, conformal calibration, shift metrics and Lab backtesting.

Completely decoupled from `src/monitoring/` and `src/evaluation.py`; never imports `LineControl`
or triggers control commands.
"""

from src.forecasting.contracts import (
    ALLOWED_BUCKET_SECONDS,
    BucketPolicySpec,
    ClockPolicySpec,
    ClosedBucket,
    DEFAULT_BUCKET_SECONDS,
    DEFAULT_HORIZONS,
    DEFAULT_SERIES,
    FORECAST_CONTRACT_VERSION,
    FORECAST_SCHEMA_VERSION,
    ForecastBacktestCommand,
    ForecastConfigureCommand,
    ForecasterSpec,
    GAP_RESET_BUCKETS,
    MAX_HISTORY_BUCKETS,
    MAX_RESIDUAL_WINDOW,
    MAX_SERIES,
    SHIFT_MIN_SAMPLES,
    SHIFT_WINDOW_MAX,
    SUPPORTED_SERIES,
    SeriesForecaster,
    SyntheticDegradationSpec,
    WARMUP_MIN_MATURED_RESIDUALS,
    WARMUP_MIN_VALID_BUCKETS,
)

__all__ = [
    "ALLOWED_BUCKET_SECONDS",
    "BucketPolicySpec",
    "ClockPolicySpec",
    "ClosedBucket",
    "DEFAULT_BUCKET_SECONDS",
    "DEFAULT_HORIZONS",
    "DEFAULT_SERIES",
    "FORECAST_CONTRACT_VERSION",
    "FORECAST_SCHEMA_VERSION",
    "ForecastBacktestCommand",
    "ForecastConfigureCommand",
    "ForecasterSpec",
    "GAP_RESET_BUCKETS",
    "MAX_HISTORY_BUCKETS",
    "MAX_RESIDUAL_WINDOW",
    "MAX_SERIES",
    "SHIFT_MIN_SAMPLES",
    "SHIFT_WINDOW_MAX",
    "SUPPORTED_SERIES",
    "SeriesForecaster",
    "SyntheticDegradationSpec",
    "WARMUP_MIN_MATURED_RESIDUALS",
    "WARMUP_MIN_VALID_BUCKETS",
]
