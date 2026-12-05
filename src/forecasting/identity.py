"""Cryptographic source and parameter identity for streaming forecasting and Lab backtests."""

import hashlib
import json
from pathlib import Path
from typing import Any

from src.forecasting.contracts import (
    FORECAST_CONTRACT_VERSION,
    FORECAST_SCHEMA_VERSION,
    GAP_RESET_BUCKETS,
    MAX_HISTORY_BUCKETS,
    MAX_RESIDUAL_WINDOW,
    WARMUP_MIN_MATURED_RESIDUALS,
    WARMUP_MIN_VALID_BUCKETS,
)

ROOT = Path(__file__).resolve().parents[2]

FORECAST_EXECUTION_FILES: tuple[str, ...] = (
    "src/forecasting/contracts.py",
    "src/forecasting/identity.py",
    "src/forecasting/bucketing.py",
    "src/forecasting/kalman.py",
    "src/forecasting/holt.py",
    "src/forecasting/changepoints.py",
    "src/forecasting/adaptation.py",
    "src/forecasting/conformal.py",
    "src/forecasting/thresholds.py",
    "src/forecasting/distribution.py",
    "src/forecasting/overrides.py",
    "src/forecasting/plugins.py",
    "src/forecasting/runtime.py",
)

FORECAST_EVALUATION_FILES: tuple[str, ...] = (
    *FORECAST_EXECUTION_FILES,
    "src/forecasting/backtesting.py",
    "src/forecasting/reports.py",
)


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _hash_required_files(relative_paths: tuple[str, ...], root: Path = ROOT) -> tuple[str, dict[str, str]]:
    per_file: dict[str, str] = {}
    for rel in relative_paths:
        target = root / rel
        if target.is_symlink() or not target.is_file():
            raise RuntimeError(f"预测源码身份核验失败：缺少必要执行文件 {rel}")
        per_file[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    combined = _canonical_sha256(per_file)
    return combined, per_file


def default_numerical_parameters(
    *,
    algorithm: str = "kalman_holt_v1",
    bucket_seconds: int = 10,
    enable_adaptation: bool = True,
    enable_conformal: bool = True,
) -> dict[str, Any]:
    return {
        "algorithm": algorithm,
        "ensemble_weights": (
            {"kalman": 0.5, "damped_holt": 0.5}
            if algorithm == "kalman_holt_v1"
            else {"kalman": 1.0, "damped_holt": 0.0}
            if algorithm == "kalman_v1"
            else {"kalman": 0.0, "damped_holt": 1.0}
            if algorithm == "damped_holt_v1"
            else None
        ),
        "kalman": {
            "state": ["level", "slope_per_second"],
            "q_level": 0.05,
            "q_slope": 0.002,
            "r_obs": 1.0,
            "init_level_var": 4.0,
            "init_slope_var": 0.25,
            "covariance_floor": 1e-9,
            "update_form": "joseph_stabilized",
        },
        "damped_holt": {
            "alpha": 0.2,
            "beta": 0.05,
            "phi": 0.98,
        },
        "adaptation": {
            "enabled": enable_adaptation,
            "default_lr": 0.02,
            "changepoint_lr": 0.1,
            "clip_mad_multiple": 3.0,
            "bound_mad_multiple": 5.0,
            "lag_decay": 0.9,
            "horizon_decay": 0.97,
        },
        "conformal": {
            "enabled": enable_conformal,
            "method": "rolling_split_conformal_abs_order_stat_v1",
            "rank_rule": "min(n, ceil((n + 1) * nominal_coverage))",
            "nominal_intervals": {"p10_p90": 0.80, "p05_p95": 0.90},
            "window_size": MAX_RESIDUAL_WINDOW,
            "min_valid_buckets": WARMUP_MIN_VALID_BUCKETS,
            "min_matured_residuals": WARMUP_MIN_MATURED_RESIDUALS,
        },
        "time_policy": {
            "bucket_seconds": bucket_seconds,
            "gap_reset_buckets": GAP_RESET_BUCKETS,
            "max_history_buckets": MAX_HISTORY_BUCKETS,
            "late_closed_bucket_policy": "reject",
        },
    }


def build_forecaster_identity(
    *,
    algorithm: str = "kalman_holt_v1",
    bucket_seconds: int = 10,
    horizons: list[int] | tuple[int, ...] = (1, 3, 6, 12, 30, 60),
    enable_adaptation: bool = True,
    enable_conformal: bool = True,
    plugin_descriptor: dict[str, Any] | None = None,
    root: Path = ROOT,
) -> dict[str, Any]:
    source_sha, files = _hash_required_files(FORECAST_EXECUTION_FILES, root=root)
    params = default_numerical_parameters(
        algorithm=algorithm,
        bucket_seconds=bucket_seconds,
        enable_adaptation=enable_adaptation,
        enable_conformal=enable_conformal,
    )
    payload = {
        "schema_version": FORECAST_SCHEMA_VERSION,
        "forecast_contract_version": FORECAST_CONTRACT_VERSION,
        "forecast_source_sha256": source_sha,
        "horizons": list(horizons),
        "parameters": params,
        "plugin": plugin_descriptor,
    }
    return {
        **payload,
        "config_sha256": _canonical_sha256(payload),
        "source_files": files,
    }


def build_forecast_evaluation_identity(*, root: Path = ROOT) -> dict[str, Any]:
    exec_sha, _ = _hash_required_files(FORECAST_EXECUTION_FILES, root=root)
    eval_sha, eval_files = _hash_required_files(FORECAST_EVALUATION_FILES, root=root)
    return {
        "forecast_contract_version": FORECAST_CONTRACT_VERSION,
        "forecast_source_sha256": exec_sha,
        "forecast_evaluation_source_sha256": eval_sha,
        "evaluation_files": eval_files,
    }
