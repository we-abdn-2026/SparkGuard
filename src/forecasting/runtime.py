"""Bounded streaming `SeriesForecaster` and workstation-owned `ForecastRuntime`."""

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import threading
import time
from typing import Any

from src.forecasting.adaptation import ResidualBiasAdapter
from src.forecasting.bucketing import SeriesBucketer
from src.forecasting.changepoints import ResidualChangepointMonitor
from src.forecasting.conformal import HorizonConformalCalibrator
from src.forecasting.contracts import (
    ClosedBucket,
    FORECAST_SCHEMA_VERSION,
    ForecastConfigureCommand,
    GAP_RESET_BUCKETS,
    SERIES_UNITS,
    WARMUP_MIN_VALID_BUCKETS,
)
from src.forecasting.distribution import DistributionShiftTracker
from src.forecasting.holt import DampedHolt
from src.forecasting.identity import build_forecaster_identity
from src.forecasting.kalman import LocalLinearKalman
from src.forecasting.overrides import compute_override_stats
from src.forecasting.plugins import (
    REGISTERED_FORECAST_PLUGINS,
    SubprocessSeriesForecaster,
    get_registered_plugin,
)
from src.forecasting.thresholds import compute_time_to_threshold, resolve_metric_threshold
from src.sqlite_store import connect

PREFERENCE_KEY_FORECAST = "forecast_config"
MAX_PLUGIN_PENDING_TASKS = 64
MAX_PLUGIN_COALESCED_BUCKETS = 256


class _BoundedPluginWorker:
    """Single-worker background dispatcher with strict O(1) bounded queue and sequential bucket coalescing."""

    def __init__(
        self,
        max_pending: int = MAX_PLUGIN_PENDING_TASKS,
        max_coalesced_buckets: int = MAX_PLUGIN_COALESCED_BUCKETS,
    ) -> None:
        self.max_pending = int(max_pending)
        self.max_coalesced_buckets = int(max_coalesced_buckets)
        self._cond = threading.Condition()
        # Each item is `[kind, fn, args, meta]` where `meta` is `None` or `[forecaster, gen, buckets_list, horizons]`
        self._queue: deque[list[Any]] = deque()
        self._busy = False
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name="forecast-plugin-bg", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait()
                if not self._queue and self._closed:
                    return
                kind, fn, args, meta = self._queue.popleft()
                self._busy = True
            try:
                if kind == "buckets" and meta is not None:
                    fc, gen, buckets_list, hs = meta
                    for cb in buckets_list:
                        fc.update(cb, expected_generation=gen)
                    fc.predict(hs, expected_generation=gen)
                else:
                    fn(*args)
            except Exception:
                pass
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def pending_count(self) -> int:
        with self._cond:
            return len(self._queue)

    def pending_bucket_count(self) -> int:
        with self._cond:
            return sum(
                len(item[3][2]) if item[0] == "buckets" and item[3] is not None else 0
                for item in self._queue
            )

    def clear_steps(self) -> None:
        """Drop queued step/reset ops superseded by a newer context/config while preserving `cleanup`."""
        with self._cond:
            self._queue = deque(item for item in self._queue if item[0] == "cleanup")
            self._cond.notify_all()

    def drop_forecaster_steps(self, forecaster: SubprocessSeriesForecaster) -> None:
        with self._cond:
            self._queue = deque(
                item
                for item in self._queue
                if not (item[0] == "buckets" and item[3] is not None and item[3][0] is forecaster)
            )
            self._cond.notify_all()

    def submit_cleanup(self, fn: Any, *args: Any) -> bool:
        with self._cond:
            if self._closed or len(self._queue) >= self.max_pending:
                return False
            self._queue.append(["cleanup", fn, args, None])
            self._cond.notify()
            return True

    def submit_step(self, fn: Any, *args: Any) -> bool:
        with self._cond:
            if self._closed or len(self._queue) >= self.max_pending:
                return False
            self._queue.append(["step", fn, args, None])
            self._cond.notify()
            return True

    def submit_buckets(
        self,
        forecaster: SubprocessSeriesForecaster,
        generation: int,
        buckets: list[ClosedBucket],
        horizons: list[int],
    ) -> bool:
        with self._cond:
            if self._closed:
                return False
            # Coalesce onto an existing unpopped bucket batch for the exact same `(forecaster, generation)`
            for item in reversed(self._queue):
                if item[0] == "buckets" and item[3] is not None:
                    fc, gen, existing_buckets, _hs = item[3]
                    if fc is forecaster and gen == generation:
                        if len(existing_buckets) + len(buckets) > self.max_coalesced_buckets:
                            return False
                        existing_buckets.extend(buckets)
                        item[3][3] = list(horizons)
                        self._cond.notify()
                        return True
                    if fc is forecaster:
                        break
            if len(buckets) > self.max_coalesced_buckets or len(self._queue) >= self.max_pending:
                return False
            self._queue.append(
                ["buckets", None, (), [forecaster, generation, list(buckets), list(horizons)]]
            )
            self._cond.notify()
            return True

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._queue or self._busy:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=rem)
            return True

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._closed = True
            self._queue = deque(item for item in self._queue if item[0] == "cleanup")
            self._cond.notify_all()
        self._thread.join(timeout=timeout)


@dataclass(frozen=True)
class _SealedPrediction:
    context_epoch: int
    origin_bucket: int
    target_bucket: int
    horizon: int
    base_median: float
    adapted_median: float
    interval80: tuple[float, float] | None
    interval90: tuple[float, float] | None
    track_conformal: bool = True


class InProcessSeriesForecaster:
    """Deterministic constant-memory streaming forecaster for one metric series."""

    def __init__(
        self,
        *,
        series_name: str,
        bucket_seconds: int = 10,
        horizons: list[int] | tuple[int, ...] = (1, 3, 6, 12, 30, 60),
        algorithm: str = "kalman_holt_v1",
        enable_adaptation: bool = True,
        enable_conformal: bool = True,
    ) -> None:
        if algorithm not in ("kalman_holt_v1", "kalman_v1", "damped_holt_v1"):
            raise ValueError(f"不支持的内置预测算法：{algorithm}")
        self.series_name = series_name
        self.bucket_seconds = int(bucket_seconds)
        self.horizons = sorted(set(int(h) for h in horizons))
        self.algorithm = algorithm
        self.enable_adaptation = bool(enable_adaptation)
        self.enable_conformal = bool(enable_conformal)

        clamp_bounds = (0.0, 1.0) if series_name in ("ng_rate", "confidence") else None
        self.kalman = LocalLinearKalman(self.bucket_seconds)
        self.holt = DampedHolt(self.bucket_seconds)
        self.changepoint = ResidualChangepointMonitor()
        self.adapter = ResidualBiasAdapter(enabled=self.enable_adaptation)
        self.conformal = HorizonConformalCalibrator(
            self.horizons,
            enabled=self.enable_conformal,
            clamp_bounds=clamp_bounds,
        )

        self.context: dict[str, Any] = {}
        self.context_epoch: int = 0
        self.valid_bucket_count: int = 0
        self.consecutive_gaps: int = 0
        self.gap_reset_count: int = 0
        self.last_valid_bucket: ClosedBucket | None = None
        self.last_closed_bucket: ClosedBucket | None = None
        self._pending_by_target: dict[int, list[_SealedPrediction]] = {}
        self.corrupted: bool = False
        self.error_reason: str = ""

    def descriptor(self) -> dict[str, Any]:
        return {
            "mode": "in_process",
            "algorithm": self.algorithm,
            "enable_adaptation": self.enable_adaptation,
            "enable_conformal": self.enable_conformal,
        }

    def _reset_streaming_state(self) -> None:
        self.kalman.reset()
        self.holt.reset()
        self.changepoint.reset()
        self.adapter.reset(self.context_epoch)
        self.conformal.reset(self.horizons)
        self.valid_bucket_count = 0
        self.consecutive_gaps = 0
        self.last_valid_bucket = None
        self._pending_by_target.clear()
        self.corrupted = False
        self.error_reason = ""

    def reset(self, context: dict[str, Any]) -> None:
        self.context = dict(context)
        self.context_epoch = int(context.get("context_epoch") or 0)
        self.gap_reset_count = 0
        self.last_closed_bucket = None
        self._reset_streaming_state()

    def _base_forecast(self, horizon: int) -> float:
        if self.algorithm == "kalman_v1":
            return self.kalman.predict(horizon)
        if self.algorithm == "damped_holt_v1":
            return self.holt.predict(horizon)
        return 0.5 * self.kalman.predict(horizon) + 0.5 * self.holt.predict(horizon)

    def _purge_expired_targets(self, through_bucket: int) -> None:
        stale = [target for target in self._pending_by_target if target <= through_bucket]
        for target in stale:
            self._pending_by_target.pop(target, None)

    def update(self, closed_bucket: ClosedBucket) -> None:
        if self.corrupted:
            return
        self.last_closed_bucket = closed_bucket
        try:
            if closed_bucket.is_gap:
                self._purge_expired_targets(closed_bucket.end_bucket_index)
                self.consecutive_gaps += max(1, int(closed_bucket.gap_span))
                if self.consecutive_gaps >= GAP_RESET_BUCKETS:
                    self.gap_reset_count += 1
                    self._reset_streaming_state()
                else:
                    if self.algorithm in ("kalman_holt_v1", "kalman_v1"):
                        self.kalman.advance_missing(closed_bucket.gap_span)
                    if self.algorithm in ("kalman_holt_v1", "damped_holt_v1"):
                        self.holt.advance_missing(closed_bucket.gap_span)
                return

            if closed_bucket.value is None or not math.isfinite(closed_bucket.value):
                raise ValueError("非空封闭桶包含非有限观测值")

            y_val = float(closed_bucket.value)
            k = int(closed_bucket.bucket_index)
            self._purge_expired_targets(k - 1)
            matured = self._pending_by_target.pop(k, [])
            self.consecutive_gaps = 0

            # 1. Mature sealed predictions BEFORE updating primary recursive state.
            cp_boost = self.changepoint.cooldown_remaining > 0
            for pred in matured:
                if pred.context_epoch != self.context_epoch:
                    continue
                if pred.horizon == 1:
                    one_step_res = y_val - pred.adapted_median
                    cp_res = self.changepoint.observe(
                        one_step_residual=one_step_res,
                        reference_level=y_val,
                        bucket_index=k,
                        end_utc=closed_bucket.end_utc,
                    )
                    cp_boost = bool(cp_res["adaptation_boost_active"])
                    self.adapter.update_from_feedback(
                        feedback_epoch=pred.context_epoch,
                        origin_bucket=pred.origin_bucket,
                        target_bucket=k,
                        base_residual=y_val - pred.base_median,
                        reference_value=y_val,
                        changepoint_boost=cp_boost,
                    )
                if pred.track_conformal:
                    self.conformal.record_matured(
                        horizon=pred.horizon,
                        actual=y_val,
                        predicted_median=pred.adapted_median,
                        issued_interval80=pred.interval80,
                        issued_interval90=pred.interval90,
                    )

            # 2. Update primary recursive state (Kalman & Damped Holt).
            if self.algorithm in ("kalman_holt_v1", "kalman_v1"):
                self.kalman.update(y_val)
            if self.algorithm in ("kalman_holt_v1", "damped_holt_v1"):
                self.holt.update(y_val)
            self.valid_bucket_count += 1
            self.last_valid_bucket = closed_bucket

            # 3. Issue & seal new predictions into bounded target map (<= max_horizon keys).
            # Always include internal `h=1` even when `1` is not in `self.horizons` so frozen 1-step
            # residual changepoint monitoring and bias adaptation stay active across any horizon spec!
            requested_set = set(self.horizons)
            seal_horizons = sorted(requested_set | {1})
            max_h = max(seal_horizons)
            for h in seal_horizons:
                base_m = self._base_forecast(h)
                adapted_m = base_m + self.adapter.offset_for_horizon(h)
                in_requested = h in requested_set
                if in_requested:
                    cal = self.conformal.calibrate_point(
                        horizon=h,
                        point_forecast=adapted_m,
                        valid_bucket_count=self.valid_bucket_count,
                        bucket_seconds=self.bucket_seconds,
                    )
                    i80 = (
                        (float(cal["p10"]), float(cal["p90"]))
                        if cal["p10"] is not None and cal["p90"] is not None
                        else None
                    )
                    i90 = (
                        (float(cal["interval90"][0]), float(cal["interval90"][1]))
                        if isinstance(cal["interval90"], list) and len(cal["interval90"]) == 2
                        else None
                    )
                else:
                    i80 = None
                    i90 = None
                target_idx = k + h
                bucket_list = self._pending_by_target.setdefault(target_idx, [])
                bucket_list.append(
                    _SealedPrediction(
                        context_epoch=self.context_epoch,
                        origin_bucket=k,
                        target_bucket=target_idx,
                        horizon=h,
                        base_median=base_m,
                        adapted_median=adapted_m,
                        interval80=i80,
                        interval90=i90,
                        track_conformal=in_requested,
                    )
                )
            # Enforce strict upper bound on pending target keys.
            if len(self._pending_by_target) > max_h + 4:
                for old_target in sorted(self._pending_by_target)[
                    : len(self._pending_by_target) - (max_h + 4)
                ]:
                    self._pending_by_target.pop(old_target, None)
        except ValueError as exc:
            self.corrupted = True
            self.error_reason = str(exc)

    def predict(self, horizons: list[int]) -> dict[str, Any]:
        req_horizons = [int(h) for h in horizons]
        if self.corrupted:
            return {
                "status": "error",
                "reason": self.error_reason or "numerical_state_corrupted",
                "as_of_bucket": None
                if self.last_closed_bucket is None
                else self.last_closed_bucket.end_bucket_index,
                "issued_at_utc": None,
                "valid_bucket_count": self.valid_bucket_count,
                "gap_reset_count": self.gap_reset_count,
                "quantiles": [],
                "slope": None,
                "changepoint": self.changepoint.snapshot(),
                "recent_coverage": self.conformal.aggregate_coverage(),
            }

        if self.last_valid_bucket is None or self.valid_bucket_count == 0:
            reason = (
                "gap_reset_re_warming"
                if self.gap_reset_count > 0
                else "awaiting_closed_valid_bucket"
            )
            return {
                "status": "warmup",
                "reason": reason,
                "as_of_bucket": None
                if self.last_closed_bucket is None
                else self.last_closed_bucket.end_bucket_index,
                "issued_at_utc": None,
                "valid_bucket_count": 0,
                "gap_reset_count": self.gap_reset_count,
                "quantiles": [
                    {
                        "horizon_buckets": h,
                        "lead_seconds": h * self.bucket_seconds,
                        "status": "warmup",
                        "reason": reason,
                        "p10": None,
                        "p50": None,
                        "p90": None,
                        "interval90": None,
                        "calibration_count": 0,
                        "recent_coverage80": None,
                        "recent_coverage90": None,
                        "coverage_denominator": 0,
                    }
                    for h in req_horizons
                ],
                "slope": None,
                "changepoint": self.changepoint.snapshot(),
                "recent_coverage": self.conformal.aggregate_coverage(),
            }

        try:
            quantile_entries = []
            for h in req_horizons:
                base_m = self._base_forecast(h)
                adapted_m = base_m + self.adapter.offset_for_horizon(h)
                quantile_entries.append(
                    self.conformal.calibrate_point(
                        horizon=h,
                        point_forecast=adapted_m,
                        valid_bucket_count=self.valid_bucket_count,
                        bucket_seconds=self.bucket_seconds,
                    )
                )
        except ValueError as exc:
            self.corrupted = True
            self.error_reason = str(exc)
            return {
                "status": "error",
                "reason": self.error_reason,
                "as_of_bucket": self.last_valid_bucket.bucket_index,
                "issued_at_utc": round(self.last_valid_bucket.end_utc, 6),
                "valid_bucket_count": self.valid_bucket_count,
                "gap_reset_count": self.gap_reset_count,
                "quantiles": [],
                "slope": None,
                "changepoint": self.changepoint.snapshot(),
                "recent_coverage": self.conformal.aggregate_coverage(),
            }

        k_slope = (
            self.kalman.slope_summary()
            if self.algorithm in ("kalman_holt_v1", "kalman_v1")
            else None
        )
        h_slope = (
            self.holt.slope_per_second()
            if self.algorithm in ("kalman_holt_v1", "damped_holt_v1")
            else None
        )
        combined_slope = (
            0.5 * k_slope["per_second"] + 0.5 * h_slope
            if (k_slope is not None and h_slope is not None)
            else k_slope["per_second"]
            if k_slope is not None
            else h_slope
        )
        slope_dict = {
            "per_second": None if combined_slope is None else round(combined_slope, 6),
            "kalman": None
            if k_slope is None
            else {k: round(v, 6) for k, v in k_slope.items()},
            "holt_per_second": None if h_slope is None else round(h_slope, 6),
            "adaptation_bias": round(self.adapter.bias, 6),
        }

        any_ok = any(q["status"] == "ok" for q in quantile_entries)
        warming_horizons = [q["horizon_buckets"] for q in quantile_entries if q["status"] == "warmup"]
        if not any_ok:
            env_status = "warmup"
            env_reason = (
                f"valid_buckets_{self.valid_bucket_count}_of_{WARMUP_MIN_VALID_BUCKETS}"
                if self.valid_bucket_count < WARMUP_MIN_VALID_BUCKETS
                else "awaiting_matured_residuals"
            )
        else:
            env_status = "ok"
            env_reason = (
                f"partial_horizons_warming:{','.join(str(x) for x in warming_horizons)}"
                if warming_horizons
                else ""
            )

        return {
            "status": env_status,
            "reason": env_reason,
            "as_of_bucket": self.last_valid_bucket.bucket_index,
            "issued_at_utc": round(self.last_valid_bucket.end_utc, 6),
            "current_bucket_value": None
            if self.last_valid_bucket.value is None
            else round(float(self.last_valid_bucket.value), 6),
            "valid_bucket_count": self.valid_bucket_count,
            "gap_reset_count": self.gap_reset_count,
            "quantiles": quantile_entries,
            "slope": slope_dict,
            "changepoint": self.changepoint.snapshot(),
            "recent_coverage": self.conformal.aggregate_coverage(),
        }

    def close(self) -> None:
        return None


def extract_frame_series_values(latest: dict[str, Any]) -> dict[str, float | None]:
    """Extract per-series values independently so missing detection never erases valid quality metrics."""
    iq = ((latest.get("rule_report") or {}).get("metrics") or {}).get("image_quality") or {}
    det = latest.get("detection") or {}
    det_ok = det.get("status") == "ok"
    src = latest.get("inspection_source") or {}
    producer = src.get("producer") or {}
    semantics = (
        producer.get("score_semantics")
        if isinstance(producer, dict) and producer.get("score_semantics")
        else "decision_confidence"
    )

    out: dict[str, float | None] = {}
    for key in ("sharpness", "brightness", "contrast", "noise_level"):
        val = iq.get(key)
        out[key] = (
            float(val)
            if isinstance(val, (int, float)) and math.isfinite(float(val))
            else None
        )

    if det_ok and semantics != "anomaly_score":
        conf = det.get("confidence")
        out["confidence"] = (
            float(conf)
            if isinstance(conf, (int, float)) and math.isfinite(float(conf))
            else None
        )
        out["anomaly_score"] = None
    elif det_ok and semantics == "anomaly_score":
        res = (det.get("metadata") or {}).get("result") or {}
        anom = (
            res.get("anomaly_score")
            if isinstance(res, dict) and res.get("anomaly_score") is not None
            else det.get("confidence")
        )
        out["anomaly_score"] = (
            float(anom)
            if isinstance(anom, (int, float)) and math.isfinite(float(anom))
            else None
        )
        out["confidence"] = None
    else:
        out["confidence"] = None
        out["anomaly_score"] = None

    is_ng = det.get("is_ng")
    out["ng_rate"] = (
        (1.0 if bool(is_ng) else 0.0)
        if (det_ok and is_ng in (True, False, 0, 1))
        else None
    )
    return out


class ForecastRuntime:
    """Workstation-owned streaming forecast, TTD and distribution shift coordinator."""

    def __init__(self, database: Path, *, station_id: str = "local", enabled: bool = True) -> None:
        self.database = Path(database).resolve()
        self.station_id = station_id
        self.enabled = bool(enabled)
        self.config = self._load_saved_config() if self.enabled else ForecastConfigureCommand()
        self.context: dict[str, Any] = {
            "session": "",
            "baseline_generation": 0,
            "context_epoch": 0,
            "regime_version_id": None,
        }
        self._baseline: dict[str, Any] | None = None
        self._thresholds: dict[str, Any] | None = None
        self._inspection_source: dict[str, Any] | None = None
        self._bucketers: dict[str, SeriesBucketer] = {}
        self._forecasters: dict[str, Any] = {}
        self._plugin_executor: _BoundedPluginWorker | None = (
            _BoundedPluginWorker(max_pending=MAX_PLUGIN_PENDING_TASKS)
            if self.enabled
            else None
        )
        self._closed = False
        self.shift_tracker = DistributionShiftTracker()
        self.runtime_error: str = ""
        self._rebuild_pipelines()

    def _load_saved_config(self) -> ForecastConfigureCommand:
        if not self.database.exists():
            return ForecastConfigureCommand()
        try:
            with connect(self.database, readonly=True) as db:
                row = db.execute(
                    "SELECT payload FROM workstation_preferences WHERE key = ?",
                    (PREFERENCE_KEY_FORECAST,),
                ).fetchone()
            if row and row[0]:
                return ForecastConfigureCommand.model_validate_json(row[0])
        except Exception:
            pass
        return ForecastConfigureCommand()

    def _save_config(self, command: ForecastConfigureCommand) -> None:
        payload = json.dumps(command.model_dump(), ensure_ascii=False, allow_nan=False)
        with connect(self.database) as db:
            db.execute(
                "INSERT INTO workstation_preferences(key, schema_version, payload) "
                "VALUES (?, 1, ?) ON CONFLICT(key) DO UPDATE SET "
                "schema_version=excluded.schema_version, payload=excluded.payload",
                (PREFERENCE_KEY_FORECAST, payload),
            )

    def _close_forecasters(self) -> None:
        for f in self._forecasters.values():
            try:
                f.close()
            except Exception:
                pass
        self._forecasters.clear()
        self._bucketers.clear()

    def _dispatch_plugin_step(
        self, forecaster: SubprocessSeriesForecaster, fn: Any, *args: Any
    ) -> None:
        if self._plugin_executor is None or self._closed:
            return
        if not self._plugin_executor.submit_step(fn, *args):
            forecaster.mark_queue_overflow("plugin_queue_overflow")
            forecaster.force_kill_nonblocking()
            self._plugin_executor.submit_cleanup(forecaster.close)

    def _dispatch_plugin_cleanup(self, forecaster: SubprocessSeriesForecaster) -> None:
        forecaster.force_kill_nonblocking()
        if self._plugin_executor is None or self._closed:
            forecaster.close()
            return
        self._plugin_executor.submit_cleanup(forecaster.close)

    def _rebuild_pipelines(self, *, explicit_reload: bool = False) -> None:
        if self._plugin_executor is not None:
            self._plugin_executor.clear_steps()
        old_forecasters = list(self._forecasters.values())
        self._forecasters.clear()
        self._bucketers.clear()
        for f in old_forecasters:
            if isinstance(f, SubprocessSeriesForecaster):
                self._dispatch_plugin_cleanup(f)
            else:
                f.close()
        self.runtime_error = ""
        if not self.enabled:
            return
        ctx_copy = dict(self.context)
        for name in self.config.series:
            self._bucketers[name] = SeriesBucketer(self.config.bucket_seconds)
            if self.config.forecaster == "plugin" and self.config.plugin_id:
                plugin = SubprocessSeriesForecaster(
                    self.config.plugin_id,
                    series_name=name,
                    bucket_seconds=self.config.bucket_seconds,
                    horizons=self.config.horizons,
                    timeout_seconds=self.config.plugin_timeout_seconds,
                    enable_adaptation=self.config.enable_adaptation,
                    enable_conformal=self.config.enable_conformal,
                )
                if explicit_reload and self._baseline is not None:
                    gen = plugin.prepare_context_change(ctx_copy, reload_worker=True)
                    self._dispatch_plugin_step(
                        plugin,
                        lambda p=plugin, c=ctx_copy, g=gen: p.reload(
                            c, expected_generation=g
                        ),
                    )
                elif self._baseline is not None:
                    gen = plugin.prepare_context_change(ctx_copy, reload_worker=False)
                    self._dispatch_plugin_step(
                        plugin,
                        lambda p=plugin, c=ctx_copy, g=gen: p.reset(
                            c, expected_generation=g
                        ),
                    )
                self._forecasters[name] = plugin
            else:
                forecaster = InProcessSeriesForecaster(
                    series_name=name,
                    bucket_seconds=self.config.bucket_seconds,
                    horizons=self.config.horizons,
                    algorithm="kalman_holt_v1",
                    enable_adaptation=self.config.enable_adaptation,
                    enable_conformal=self.config.enable_conformal,
                )
                forecaster.reset(ctx_copy)
                self._forecasters[name] = forecaster

    def configure(self, command: ForecastConfigureCommand) -> None:
        if command.forecaster == "plugin" and command.plugin_id:
            get_registered_plugin(command.plugin_id)
        self._save_config(command)
        self.config = command
        self._rebuild_pipelines(explicit_reload=(command.forecaster == "plugin"))

    def reset_context(
        self,
        *,
        session: str,
        baseline_generation: int,
        context_epoch: int,
        regime_version_id: str | None,
        baseline: dict[str, Any] | None,
        reference_records: list[Any] | None,
        inspection_source: dict[str, Any] | None,
        thresholds: dict[str, Any] | None,
    ) -> None:
        self.context = {
            "session": str(session),
            "baseline_generation": int(baseline_generation),
            "context_epoch": int(context_epoch),
            "regime_version_id": regime_version_id,
        }
        self._baseline = deepcopy(baseline)
        self._thresholds = deepcopy(thresholds)
        self._inspection_source = deepcopy(inspection_source)
        self.runtime_error = ""
        if self._plugin_executor is not None:
            self._plugin_executor.clear_steps()
        ctx_copy = dict(self.context)
        for bucketer in self._bucketers.values():
            bucketer.reset()
        for forecaster in self._forecasters.values():
            if isinstance(forecaster, SubprocessSeriesForecaster):
                gen = forecaster.prepare_context_change(ctx_copy, reload_worker=False)
                if self._baseline is not None:
                    self._dispatch_plugin_step(
                        forecaster,
                        lambda fc=forecaster, c=ctx_copy, g=gen: fc.reset(
                            c, expected_generation=g
                        ),
                    )
            else:
                forecaster.reset(ctx_copy)
        self.shift_tracker.reset_context(
            baseline_generation=baseline_generation,
            regime_version=regime_version_id,
            baseline=self._baseline,
            reference_records=reference_records,
            inspection_source=self._inspection_source,
        )

    def observe_committed_frame(
        self,
        *,
        latest: dict[str, Any],
        captured_utc: float,
        captured_mono: float,
    ) -> list[dict[str, Any]]:
        """Update shift window, bucketers and forecasters strictly AFTER frame DB commit."""
        if not self.enabled or self._baseline is None:
            return []
        self.shift_tracker.observe_frame(latest)
        values = extract_frame_series_values(latest)
        closed_events: list[dict[str, Any]] = []
        for series_name, bucketer in self._bucketers.items():
            val = values.get(series_name)
            closed_list = bucketer.ingest(
                captured_utc=captured_utc,
                captured_mono=captured_mono,
                value=val,
            )
            forecaster = self._forecasters.get(series_name)
            if forecaster is None:
                continue
            if isinstance(forecaster, SubprocessSeriesForecaster):
                if closed_list and not forecaster.needs_reload:
                    gen = forecaster.current_generation()
                    if (
                        self._plugin_executor is not None
                        and not self._closed
                        and not self._plugin_executor.submit_buckets(
                            forecaster,
                            gen,
                            list(closed_list),
                            list(self.config.horizons),
                        )
                    ):
                        forecaster.mark_queue_overflow("plugin_queue_overflow")
                        self._plugin_executor.drop_forecaster_steps(forecaster)
                        forecaster.force_kill_nonblocking()
                        self._plugin_executor.submit_cleanup(forecaster.close)
                continue
            for closed_b in closed_list:
                forecaster.update(closed_b)
                if not closed_b.is_gap:
                    pred = forecaster.predict(self.config.horizons)
                    closed_events.append(
                        {
                            "schema_version": FORECAST_SCHEMA_VERSION,
                            "context": dict(self.context),
                            "series": series_name,
                            "bucket": closed_b.to_dict(),
                            "status": pred["status"],
                            "reason": pred["reason"],
                            "quantiles": pred["quantiles"],
                            "slope": pred["slope"],
                            "changepoint": pred["changepoint"],
                        }
                    )
        return closed_events

    def record_error(self, message: str) -> None:
        self.runtime_error = str(message)[:1000]

    def identity(self) -> dict[str, Any]:
        plugin_desc = None
        if self.config.forecaster == "plugin" and self.config.plugin_id:
            first = next(iter(self._forecasters.values()), None)
            if first is not None and hasattr(first, "descriptor"):
                plugin_desc = first.descriptor()
        return build_forecaster_identity(
            algorithm=self.config.forecaster,
            bucket_seconds=self.config.bucket_seconds,
            horizons=self.config.horizons,
            enable_adaptation=self.config.enable_adaptation,
            enable_conformal=self.config.enable_conformal,
            plugin_descriptor=plugin_desc,
        )

    def _series_envelope(self, series_name: str, identity: dict[str, Any]) -> dict[str, Any]:
        max_h_sec = float(max(self.config.horizons) * self.config.bucket_seconds)
        thr_meta = resolve_metric_threshold(
            metric=series_name,
            baseline=self._baseline,
            thresholds=self._thresholds,
            inspection_source=self._inspection_source,
            baseline_generation=self.context["baseline_generation"],
        )
        if self.runtime_error:
            return {
                "schema_version": FORECAST_SCHEMA_VERSION,
                "forecaster_identity": identity["config_sha256"],
                "context": dict(self.context),
                "as_of_bucket": None,
                "issued_at_utc": None,
                "status": "error",
                "reason": self.runtime_error,
                "quantiles": [],
                "slope": None,
                "changepoint": None,
                "time_to_threshold": compute_time_to_threshold(
                    threshold_meta=thr_meta,
                    current_value=None,
                    quantiles=[],
                    kalman_slope=None,
                    holt_slope_per_second=None,
                    max_horizon_seconds=max_h_sec,
                ),
                "recent_coverage": {
                    "recent_coverage80": None,
                    "recent_coverage90": None,
                    "coverage_denominator": 0,
                },
            }

        if self._baseline is None:
            return {
                "schema_version": FORECAST_SCHEMA_VERSION,
                "forecaster_identity": identity["config_sha256"],
                "context": dict(self.context),
                "as_of_bucket": None,
                "issued_at_utc": None,
                "status": "unavailable",
                "reason": "baseline_missing",
                "quantiles": [],
                "slope": None,
                "changepoint": None,
                "time_to_threshold": compute_time_to_threshold(
                    threshold_meta=thr_meta,
                    current_value=None,
                    quantiles=[],
                    kalman_slope=None,
                    holt_slope_per_second=None,
                    max_horizon_seconds=max_h_sec,
                ),
                "recent_coverage": {
                    "recent_coverage80": None,
                    "recent_coverage90": None,
                    "coverage_denominator": 0,
                },
            }

        semantics = (
            ((self._inspection_source or {}).get("producer") or {}).get("score_semantics")
            or "decision_confidence"
        )
        if (series_name == "confidence" and semantics == "anomaly_score") or (
            series_name == "anomaly_score" and semantics != "anomaly_score"
        ):
            return {
                "schema_version": FORECAST_SCHEMA_VERSION,
                "forecaster_identity": identity["config_sha256"],
                "context": dict(self.context),
                "as_of_bucket": None,
                "issued_at_utc": None,
                "status": "unavailable",
                "reason": f"score_semantics_mismatch:{semantics}",
                "quantiles": [],
                "slope": None,
                "changepoint": None,
                "time_to_threshold": compute_time_to_threshold(
                    threshold_meta=thr_meta,
                    current_value=None,
                    quantiles=[],
                    kalman_slope=None,
                    holt_slope_per_second=None,
                    max_horizon_seconds=max_h_sec,
                ),
                "recent_coverage": {
                    "recent_coverage80": None,
                    "recent_coverage90": None,
                    "coverage_denominator": 0,
                },
            }

        forecaster = self._forecasters.get(series_name)
        if forecaster is None:
            return {
                "schema_version": FORECAST_SCHEMA_VERSION,
                "forecaster_identity": identity["config_sha256"],
                "context": dict(self.context),
                "as_of_bucket": None,
                "issued_at_utc": None,
                "status": "unavailable",
                "reason": "series_not_configured",
                "quantiles": [],
                "slope": None,
                "changepoint": None,
                "time_to_threshold": compute_time_to_threshold(
                    threshold_meta=thr_meta,
                    current_value=None,
                    quantiles=[],
                    kalman_slope=None,
                    holt_slope_per_second=None,
                    max_horizon_seconds=max_h_sec,
                ),
                "recent_coverage": {
                    "recent_coverage80": None,
                    "recent_coverage90": None,
                    "coverage_denominator": 0,
                },
            }

        pred = (
            forecaster.predict_nonblocking(self.config.horizons)
            if isinstance(forecaster, SubprocessSeriesForecaster)
            else forecaster.predict(self.config.horizons)
        )
        slope = pred.get("slope") or {}
        ttd = compute_time_to_threshold(
            threshold_meta=thr_meta,
            current_value=pred.get("current_bucket_value")
            if pred["status"] in ("ok", "warmup")
            else None,
            quantiles=pred.get("quantiles") or [],
            kalman_slope=slope.get("kalman") if isinstance(slope, dict) else None,
            holt_slope_per_second=slope.get("holt_per_second") if isinstance(slope, dict) else None,
            max_horizon_seconds=max_h_sec,
        )
        return {
            "schema_version": FORECAST_SCHEMA_VERSION,
            "forecaster_identity": identity["config_sha256"],
            "context": dict(self.context),
            "as_of_bucket": pred.get("as_of_bucket"),
            "issued_at_utc": pred.get("issued_at_utc"),
            "valid_bucket_count": pred.get("valid_bucket_count", 0),
            "gap_reset_count": pred.get("gap_reset_count", 0),
            "status": pred["status"],
            "reason": pred.get("reason", ""),
            "quantiles": pred.get("quantiles") or [],
            "slope": pred.get("slope"),
            "changepoint": pred.get("changepoint"),
            "time_to_threshold": ttd,
            "recent_coverage": pred.get("recent_coverage"),
        }

    def snapshot_in_lock(self) -> dict[str, Any]:
        """Read-only snapshot under Workstation.lock; NEVER advances buckets or updates filters."""
        ident = self.identity()
        series_map: dict[str, Any] = {}
        statuses: list[str] = []
        for name in self.config.series:
            bucketer = self._bucketers.get(name)
            env = self._series_envelope(name, ident)
            statuses.append(env["status"])
            series_map[name] = {
                "metric": name,
                "unit": SERIES_UNITS.get(name, "相对量"),
                "history_buckets": bucketer.history_dicts() if bucketer else [],
                "open_bucket": bucketer.open_dict() if bucketer else None,
                "late_rejected_count": bucketer.late_rejected_count if bucketer else 0,
                "envelope": env,
            }

        if self.runtime_error or "error" in statuses:
            top_status = "error"
        elif self._baseline is None or all(st == "unavailable" for st in statuses):
            top_status = "unavailable"
        elif any(st == "ok" for st in statuses):
            top_status = "ok"
        else:
            top_status = "warmup"

        return {
            "schema_version": FORECAST_SCHEMA_VERSION,
            "forecaster_identity": ident,
            "config": self.config.model_dump(),
            "context": dict(self.context),
            "status": top_status,
            "error": self.runtime_error,
            "series": series_map,
            "distribution_shift": self.shift_tracker.snapshot(),
            "registered_plugins": [
                {
                    "plugin_id": spec.plugin_id,
                    "name": spec.name,
                    "version": spec.version,
                }
                for spec in REGISTERED_FORECAST_PLUGINS.values()
            ],
        }

    def full_snapshot(
        self,
        *,
        lock: Any,
        window_start_utc: float | None = None,
    ) -> dict[str, Any]:
        """Capture streaming state under `lock` and compute human override stats lock-free."""
        with lock:
            in_mem = self.snapshot_in_lock()
        overrides = compute_override_stats(
            self.database,
            window_start_utc=window_start_utc,
        )
        return {
            **in_mem,
            "override_stats": overrides,
        }

    def close(self) -> None:
        self._closed = True
        for f in list(self._forecasters.values()):
            if isinstance(f, SubprocessSeriesForecaster):
                f.force_kill_nonblocking()
        if self._plugin_executor is not None:
            self._plugin_executor.shutdown(timeout=5.0)
        self._close_forecasters()
