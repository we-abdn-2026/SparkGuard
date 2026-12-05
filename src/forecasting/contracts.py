"""Versioned contracts, Pydantic commands and bounded constants for streaming forecasting."""

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORECAST_SCHEMA_VERSION = "spark-forecast-v1"
FORECAST_CONTRACT_VERSION = "wave5-forecast-contract-v1"

ALLOWED_BUCKET_SECONDS = (10, 30, 60)
DEFAULT_BUCKET_SECONDS = 10
DEFAULT_HORIZONS = (1, 3, 6, 12, 30, 60)
MAX_SERIES = 8
MAX_RESIDUAL_WINDOW = 256
MAX_HISTORY_BUCKETS = 300
GAP_RESET_BUCKETS = 3
WARMUP_MIN_VALID_BUCKETS = 30
WARMUP_MIN_MATURED_RESIDUALS = 40
SHIFT_MIN_SAMPLES = 30
SHIFT_WINDOW_MAX = 256
PLUGIN_IPC_MAX_BYTES = 1024 * 1024

SeriesName = Literal[
    "sharpness",
    "brightness",
    "contrast",
    "noise_level",
    "confidence",
    "anomaly_score",
    "ng_rate",
]

SUPPORTED_SERIES: tuple[SeriesName, ...] = (
    "sharpness",
    "brightness",
    "contrast",
    "noise_level",
    "confidence",
    "anomaly_score",
    "ng_rate",
)

DEFAULT_SERIES: tuple[SeriesName, ...] = (
    "sharpness",
    "brightness",
    "contrast",
    "noise_level",
    "confidence",
    "ng_rate",
)

SERIES_UNITS: dict[str, str] = {
    "sharpness": "相对量",
    "brightness": "灰度",
    "contrast": "灰度",
    "noise_level": "灰度",
    "confidence": "置信度",
    "anomaly_score": "异常分数",
    "ng_rate": "比例",
}


def _validate_horizons(horizons: list[int]) -> list[int]:
    if not horizons:
        raise ValueError("horizons 不能为空")
    cleaned = sorted(set(int(h) for h in horizons))
    if len(cleaned) != len(horizons):
        raise ValueError("horizons 不能包含重复步长")
    if any(h < 1 or h > 360 for h in cleaned):
        raise ValueError("预测步长必须位于 1..360 个桶之间")
    if list(horizons) != cleaned:
        raise ValueError("horizons 必须按严格递增顺序提供")
    return cleaned


def _validate_series(series: list[SeriesName]) -> list[SeriesName]:
    if not series:
        raise ValueError("series 不能为空")
    if len(series) > MAX_SERIES:
        raise ValueError(f"最多支持 {MAX_SERIES} 条时间序列")
    if len(set(series)) != len(series):
        raise ValueError("series 不能包含重复指标")
    return list(series)


class ForecastConfigureCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket_seconds: Literal[10, 30, 60] = DEFAULT_BUCKET_SECONDS
    horizons: list[int] = Field(
        default_factory=lambda: list(DEFAULT_HORIZONS),
        min_length=1,
        max_length=12,
    )
    series: list[SeriesName] = Field(
        default_factory=lambda: list(DEFAULT_SERIES),
        min_length=1,
        max_length=MAX_SERIES,
    )
    forecaster: Literal["kalman_holt_v1", "plugin"] = "kalman_holt_v1"
    enable_adaptation: bool = True
    enable_conformal: bool = True
    plugin_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$",
    )
    plugin_timeout_seconds: float = Field(default=1.0, ge=0.1, le=5.0)

    @model_validator(mode="after")
    def _check_fields(self) -> "ForecastConfigureCommand":
        self.horizons = _validate_horizons(self.horizons)
        self.series = _validate_series(self.series)
        if self.forecaster == "plugin" and not self.plugin_id:
            raise ValueError("启用子进程预测插件时必须指定服务端已登记的 plugin_id")
        if self.forecaster != "plugin" and self.plugin_id is not None:
            raise ValueError("默认内置预测器不允许携带 plugin_id")
        return self


class ForecasterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$",
    )
    algorithm: Literal[
        "kalman_holt_v1",
        "kalman_v1",
        "damped_holt_v1",
        "plugin",
    ] = "kalman_holt_v1"
    enable_adaptation: bool = True
    enable_conformal: bool = True
    plugin_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$",
    )
    plugin_timeout_seconds: float = Field(default=1.0, ge=0.1, le=5.0)

    @model_validator(mode="after")
    def _check_plugin(self) -> "ForecasterSpec":
        if self.algorithm == "plugin" and not self.plugin_id:
            raise ValueError("plugin 候选必须指定服务端已登记的 plugin_id")
        if self.algorithm != "plugin" and self.plugin_id is not None:
            raise ValueError("非 plugin 候选不允许指定 plugin_id")
        return self


class BucketPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket_seconds: Literal[10, 30, 60] = DEFAULT_BUCKET_SECONDS


class ClockPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["real_capture_time", "synthetic_clock"] = "real_capture_time"
    synthetic_start_utc: str = Field(
        default="2026-01-01T00:00:00+00:00",
        min_length=10,
        max_length=64,
    )
    synthetic_step_seconds: float = Field(default=10.0, gt=0.0, le=3600.0)


class SyntheticDegradationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["linear_drift", "step_shift", "noise_burst"] = "linear_drift"
    target_series: SeriesName = "sharpness"
    start_bucket_offset: int = Field(default=5, ge=0, le=10000)
    magnitude: float = Field(default=-15.0, ge=-10000.0, le=10000.0)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)


class ForecastBacktestCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    series: list[SeriesName] = Field(
        default_factory=lambda: ["sharpness", "brightness", "contrast"],
        min_length=1,
        max_length=MAX_SERIES,
    )
    forecaster_specs: list[ForecasterSpec] = Field(
        default_factory=lambda: [
            ForecasterSpec(spec_id="kalman_holt_adapted", algorithm="kalman_holt_v1"),
            ForecasterSpec(
                spec_id="kalman_only",
                algorithm="kalman_v1",
                enable_adaptation=False,
            ),
            ForecasterSpec(
                spec_id="holt_only",
                algorithm="damped_holt_v1",
                enable_adaptation=False,
            ),
        ],
        min_length=1,
        max_length=6,
    )
    bucket_policy: BucketPolicySpec = Field(default_factory=BucketPolicySpec)
    initial_training_buckets: int = Field(default=30, ge=5, le=5000)
    origin_stride: int = Field(default=1, ge=1, le=100)
    horizons: list[int] = Field(
        default_factory=lambda: [1, 3, 6, 12],
        min_length=1,
        max_length=12,
    )
    clock_policy: ClockPolicySpec = Field(default_factory=ClockPolicySpec)
    synthetic_degradation: SyntheticDegradationSpec | None = None

    @model_validator(mode="after")
    def _validate_command(self) -> "ForecastBacktestCommand":
        self.series = _validate_series(self.series)
        self.horizons = _validate_horizons(self.horizons)
        spec_ids = [s.spec_id for s in self.forecaster_specs]
        if len(set(spec_ids)) != len(spec_ids):
            raise ValueError("forecaster_specs 的 spec_id 不能重复")
        if (
            self.synthetic_degradation is not None
            and self.synthetic_degradation.target_series not in self.series
        ):
            raise ValueError("synthetic_degradation.target_series 必须包含在回测 series 中")
        return self


@dataclass(frozen=True)
class ClosedBucket:
    bucket_index: int
    end_bucket_index: int
    start_utc: float
    end_utc: float
    start_mono: float
    end_mono: float
    total_count: int
    valid_count: int
    unavailable_count: int
    value: float | None
    is_gap: bool
    gap_span: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket_index": self.bucket_index,
            "end_bucket_index": self.end_bucket_index,
            "start_utc": round(self.start_utc, 6),
            "end_utc": round(self.end_utc, 6),
            "total_count": self.total_count,
            "valid_count": self.valid_count,
            "unavailable_count": self.unavailable_count,
            "value": None if self.value is None else round(float(self.value), 6),
            "is_gap": self.is_gap,
            "gap_span": self.gap_span,
        }


class SeriesForecaster(Protocol):
    def descriptor(self) -> dict[str, Any]: ...
    def reset(self, context: dict[str, Any]) -> None: ...
    def update(self, closed_bucket: ClosedBucket) -> None: ...
    def predict(self, horizons: list[int]) -> dict[str, Any]: ...
    def close(self) -> None: ...
