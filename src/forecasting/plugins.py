"""Bounded server-registered subprocess runner for `SeriesForecaster` plugins.

Never executes arbitrary request-supplied Python/shell commands and never falls back
silently to `kalman_holt_v1` on timeout or plugin failure.
"""

from copy import deepcopy
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
from typing import Any, Callable
import uuid

from src.forecasting.contracts import ClosedBucket, PLUGIN_IPC_MAX_BYTES


@dataclass(frozen=True)
class RegisteredPluginSpec:
    plugin_id: str
    name: str
    version: str
    command_factory: Callable[[], list[str]]


def _builtin_worker_cmd() -> list[str]:
    return [sys.executable, "-m", "src.forecasting.plugins", "--worker", "kalman_holt_subprocess_v1"]


REGISTERED_FORECAST_PLUGINS: dict[str, RegisteredPluginSpec] = {
    "kalman_holt_subprocess_v1": RegisteredPluginSpec(
        plugin_id="kalman_holt_subprocess_v1",
        name="Kalman+Holt Isolated Worker",
        version="1.0.0",
        command_factory=_builtin_worker_cmd,
    ),
}


def get_registered_plugin(plugin_id: str) -> RegisteredPluginSpec:
    spec = REGISTERED_FORECAST_PLUGINS.get(plugin_id)
    if spec is None:
        raise ValueError(f"未在服务端白名单登记的预测插件：{plugin_id}")
    return spec


class SubprocessSeriesForecaster:
    """One subprocess worker per instance, single in-flight IPC call, strict timeout and 1 MiB cap."""

    def __init__(
        self,
        plugin_id: str,
        *,
        series_name: str,
        bucket_seconds: int = 10,
        horizons: list[int] | tuple[int, ...] = (1, 3, 6, 12, 30, 60),
        timeout_seconds: float = 1.0,
        enable_adaptation: bool = True,
        enable_conformal: bool = True,
    ) -> None:
        if not (0.05 <= float(timeout_seconds) <= 5.0):
            raise ValueError("插件超时时间必须在 0.05..5.0 秒之间")
        self.spec = get_registered_plugin(plugin_id)
        self.series_name = series_name
        self.bucket_seconds = int(bucket_seconds)
        self.horizons = list(horizons)
        self.timeout_seconds = float(timeout_seconds)
        self.enable_adaptation = bool(enable_adaptation)
        self.enable_conformal = bool(enable_conformal)
        self._lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader_queue: queue.Queue[bytes | Exception] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._context: dict[str, Any] = {}
        self._generation: int = 0
        self.failed_reason: str = ""
        self.needs_reload: bool = False
        self._cached_prediction: dict[str, Any] = self._make_empty_prediction(
            status="warmup", reason="awaiting_closed_valid_bucket"
        )

    @staticmethod
    def _make_empty_prediction(*, status: str, reason: str) -> dict[str, Any]:
        return {
            "status": status,
            "reason": reason,
            "as_of_bucket": None,
            "issued_at_utc": None,
            "valid_bucket_count": 0,
            "gap_reset_count": 0,
            "quantiles": [],
            "slope": None,
            "changepoint": None,
            "recent_coverage": {
                "recent_coverage80": None,
                "recent_coverage90": None,
                "coverage_denominator": 0,
            },
        }

    def _set_cached_prediction(
        self, pred: dict[str, Any], *, expected_generation: int | None = None
    ) -> dict[str, Any]:
        with self._cache_lock:
            if expected_generation is not None and expected_generation != self._generation:
                return deepcopy(self._cached_prediction)
            self._cached_prediction = deepcopy(pred)
        return pred

    def current_generation(self) -> int:
        with self._cache_lock:
            return self._generation

    def prepare_context_change(
        self, context: dict[str, Any], *, reload_worker: bool = False
    ) -> int:
        """Synchronously invalidate stale cached predictions before async worker reset/reload."""
        with self._cache_lock:
            self._generation += 1
            gen = self._generation
            if reload_worker:
                self.needs_reload = False
                self.failed_reason = ""
            if self.needs_reload:
                self._cached_prediction = self._make_empty_prediction(
                    status="unavailable",
                    reason=self.failed_reason or "plugin_needs_reload",
                )
            else:
                self._cached_prediction = self._make_empty_prediction(
                    status="warmup",
                    reason="awaiting_closed_valid_bucket",
                )
            return gen

    def mark_queue_overflow(self, reason: str = "plugin_queue_overflow") -> None:
        """Synchronously transition to explicit unavailable state on bounded queue backpressure."""
        with self._cache_lock:
            self._generation += 1
            self.failed_reason = reason
            self.needs_reload = True
            self._cached_prediction = self._make_empty_prediction(
                status="unavailable", reason=reason
            )

    def _is_stale_generation(self, expected_generation: int | None) -> bool:
        if expected_generation is None:
            return False
        with self._cache_lock:
            return expected_generation != self._generation

    def predict_nonblocking(self, horizons: list[int]) -> dict[str, Any]:
        """Read-only lock-free snapshot for Workstation.lock callers; never touches IPC pipes."""
        with self._cache_lock:
            if self.needs_reload:
                return self._make_empty_prediction(
                    status="unavailable",
                    reason=self.failed_reason or "plugin_needs_reload",
                )
            return deepcopy(self._cached_prediction)

    def descriptor(self) -> dict[str, Any]:
        return {
            "plugin_id": self.spec.plugin_id,
            "name": self.spec.name,
            "version": self.spec.version,
            "timeout_seconds": self.timeout_seconds,
            "enable_adaptation": self.enable_adaptation,
            "enable_conformal": self.enable_conformal,
            "ipc_max_bytes": PLUGIN_IPC_MAX_BYTES,
        }

    def _start_worker_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None and not self.needs_reload:
            return
        self._kill_worker_locked()
        root = Path(__file__).resolve().parents[2]
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        self._reader_queue = queue.Queue()
        self._proc = subprocess.Popen(
            self.spec.command_factory(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(root),
            env=env,
        )
        proc = self._proc

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    line = proc.stdout.readline(PLUGIN_IPC_MAX_BYTES + 2)
                    if not line:
                        self._reader_queue.put(EOFError("plugin_eof"))
                        return
                    if len(line) > PLUGIN_IPC_MAX_BYTES:
                        self._reader_queue.put(ValueError("plugin_response_exceeds_1mib"))
                        return
                    self._reader_queue.put(line)
            except Exception as exc:  # pragma: no cover - defensive pipe cleanup
                self._reader_queue.put(exc)

        self._reader_thread = threading.Thread(
            target=_reader,
            name=f"forecast-plugin-{self.spec.plugin_id}",
            daemon=True,
        )
        self._reader_thread.start()
        self.failed_reason = ""
        self.needs_reload = False

    def _kill_worker_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass

    def reload(
        self, context: dict[str, Any], *, expected_generation: int | None = None
    ) -> None:
        with self._lock:
            if self._is_stale_generation(expected_generation):
                return
            self._kill_worker_locked()
            with self._cache_lock:
                if expected_generation is not None and expected_generation != self._generation:
                    return
                self.needs_reload = False
                self.failed_reason = ""
            self._context = dict(context)
            self._set_cached_prediction(
                self._make_empty_prediction(
                    status="warmup", reason="awaiting_closed_valid_bucket"
                ),
                expected_generation=expected_generation,
            )
            try:
                self._start_worker_locked()
                self._rpc_locked(
                    "reset",
                    {
                        "series": self.series_name,
                        "bucket_seconds": self.bucket_seconds,
                        "horizons": self.horizons,
                        "enable_adaptation": self.enable_adaptation,
                        "enable_conformal": self.enable_conformal,
                    },
                )
            except (RuntimeError, ValueError) as exc:
                self._set_cached_prediction(
                    self._make_empty_prediction(status="unavailable", reason=str(exc)),
                    expected_generation=expected_generation,
                )

    def _rpc_locked(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.needs_reload or self._proc is None or self._proc.poll() is not None:
            self.needs_reload = True
            if not self.failed_reason:
                self.failed_reason = "plugin_worker_unavailable"
            raise RuntimeError(self.failed_reason)

        req_id = uuid.uuid4().hex
        ctx = {
            "session": self._context.get("session"),
            "baseline_generation": self._context.get("baseline_generation"),
            "context_epoch": self._context.get("context_epoch"),
            "series": self.series_name,
        }
        message = {
            "request_id": req_id,
            "context": ctx,
            "op": op,
            "payload": payload,
        }
        encoded = (
            json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        if len(encoded) > PLUGIN_IPC_MAX_BYTES:
            raise ValueError("plugin_request_exceeds_1mib")

        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(encoded)
            self._proc.stdin.flush()
        except OSError as exc:
            self.failed_reason = f"plugin_ipc_write_failed:{exc}"
            self.needs_reload = True
            self._kill_worker_locked()
            raise RuntimeError(self.failed_reason) from exc

        try:
            item = self._reader_queue.get(timeout=self.timeout_seconds)
        except queue.Empty as exc:
            self.failed_reason = "plugin_timeout"
            self.needs_reload = True
            self._kill_worker_locked()
            raise RuntimeError("plugin_timeout") from exc

        if isinstance(item, Exception):
            self.failed_reason = str(item)
            self.needs_reload = True
            self._kill_worker_locked()
            raise RuntimeError(self.failed_reason) from item

        def _reject_nan(val: str) -> Any:
            raise ValueError(f"plugin_non_finite:{val}")

        try:
            resp = json.loads(item.decode("utf-8"), parse_constant=_reject_nan)
        except ValueError as exc:
            self.failed_reason = f"plugin_protocol_corrupt:{exc}"
            self.needs_reload = True
            self._kill_worker_locked()
            raise ValueError(self.failed_reason) from exc

        if not isinstance(resp, dict):
            self.failed_reason = "plugin_protocol_not_object"
            self.needs_reload = True
            self._kill_worker_locked()
            raise ValueError(self.failed_reason)

        if resp.get("request_id") != req_id or resp.get("context") != ctx:
            self.failed_reason = "plugin_context_or_request_id_mismatch"
            self.needs_reload = True
            self._kill_worker_locked()
            raise ValueError(self.failed_reason)

        if not resp.get("ok", False):
            err = str(resp.get("error") or "plugin_execution_error")
            self.failed_reason = err
            raise ValueError(err)

        result = resp.get("result")
        if not isinstance(result, dict):
            raise ValueError("plugin_result_not_object")
        return result

    def reset(
        self, context: dict[str, Any], *, expected_generation: int | None = None
    ) -> None:
        with self._lock:
            if self._is_stale_generation(expected_generation):
                return
            self._context = dict(context)
            if self.needs_reload:
                self._set_cached_prediction(
                    self._make_empty_prediction(
                        status="unavailable",
                        reason=self.failed_reason or "plugin_needs_reload",
                    ),
                    expected_generation=expected_generation,
                )
                return
            self._set_cached_prediction(
                self._make_empty_prediction(
                    status="warmup", reason="awaiting_closed_valid_bucket"
                ),
                expected_generation=expected_generation,
            )
            try:
                self._start_worker_locked()
                self._rpc_locked(
                    "reset",
                    {
                        "series": self.series_name,
                        "bucket_seconds": self.bucket_seconds,
                        "horizons": self.horizons,
                        "enable_adaptation": self.enable_adaptation,
                        "enable_conformal": self.enable_conformal,
                    },
                )
            except (RuntimeError, ValueError) as exc:
                self._set_cached_prediction(
                    self._make_empty_prediction(status="unavailable", reason=str(exc)),
                    expected_generation=expected_generation,
                )

    def update(
        self,
        closed_bucket: ClosedBucket,
        *,
        expected_generation: int | None = None,
    ) -> None:
        with self._lock:
            if self._is_stale_generation(expected_generation) or self.needs_reload:
                return
            try:
                self._rpc_locked(
                    "update",
                    {
                        "bucket": {
                            "bucket_index": closed_bucket.bucket_index,
                            "end_bucket_index": closed_bucket.end_bucket_index,
                            "start_utc": closed_bucket.start_utc,
                            "end_utc": closed_bucket.end_utc,
                            "start_mono": closed_bucket.start_mono,
                            "end_mono": closed_bucket.end_mono,
                            "total_count": closed_bucket.total_count,
                            "valid_count": closed_bucket.valid_count,
                            "unavailable_count": closed_bucket.unavailable_count,
                            "value": closed_bucket.value,
                            "is_gap": closed_bucket.is_gap,
                            "gap_span": closed_bucket.gap_span,
                        }
                    },
                )
            except (RuntimeError, ValueError) as exc:
                self._set_cached_prediction(
                    self._make_empty_prediction(status="unavailable", reason=str(exc)),
                    expected_generation=expected_generation,
                )

    def predict(
        self,
        horizons: list[int],
        *,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._is_stale_generation(expected_generation):
                return self.predict_nonblocking(horizons)
            if self.needs_reload:
                return self._set_cached_prediction(
                    self._make_empty_prediction(
                        status="unavailable",
                        reason=self.failed_reason or "plugin_needs_reload",
                    ),
                    expected_generation=expected_generation,
                )
            try:
                result = self._rpc_locked("predict", {"horizons": [int(h) for h in horizons]})
            except RuntimeError as exc:
                return self._set_cached_prediction(
                    self._make_empty_prediction(status="unavailable", reason=str(exc)),
                    expected_generation=expected_generation,
                )
            except ValueError as exc:
                return self._set_cached_prediction(
                    self._make_empty_prediction(status="error", reason=str(exc)),
                    expected_generation=expected_generation,
                )

            # Validate numerical invariants on plugin output; never trust external quantiles blindly.
            for q in result.get("quantiles") or []:
                vals = [q.get("p10"), q.get("p50"), q.get("p90")]
                i90 = q.get("interval90")
                if any(v is not None and not math.isfinite(float(v)) for v in vals):
                    return self._set_cached_prediction(
                        {
                            **result,
                            "status": "error",
                            "reason": "plugin_non_finite_quantiles",
                            "quantiles": [],
                        },
                        expected_generation=expected_generation,
                    )
                if all(v is not None for v in vals) and isinstance(i90, list) and len(i90) == 2:
                    p05, p95 = float(i90[0]), float(i90[1])
                    p10, p50, p90 = float(vals[0]), float(vals[1]), float(vals[2])
                    if not (
                        math.isfinite(p05)
                        and math.isfinite(p95)
                        and p05 <= p10 <= p50 <= p90 <= p95
                    ):
                        return self._set_cached_prediction(
                            {
                                **result,
                                "status": "error",
                                "reason": "plugin_unordered_quantiles",
                                "quantiles": [],
                            },
                            expected_generation=expected_generation,
                        )
            return self._set_cached_prediction(
                result, expected_generation=expected_generation
            )

    def force_kill_nonblocking(self) -> None:
        """Invalidate generation and send SIGKILL without waiting on `_lock`."""
        with self._cache_lock:
            self._generation += 1
            self.needs_reload = True
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def close(self) -> None:
        self.force_kill_nonblocking()
        with self._lock:
            self._kill_worker_locked()


def _run_builtin_worker() -> int:
    from src.forecasting.runtime import InProcessSeriesForecaster

    forecaster: InProcessSeriesForecaster | None = None
    for raw_line in sys.stdin.buffer:
        if len(raw_line) > PLUGIN_IPC_MAX_BYTES:
            resp = {"ok": False, "error": "request_too_large"}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        req = json.loads(raw_line.decode("utf-8"))
        req_id = req.get("request_id")
        ctx = req.get("context")
        op = req.get("op")
        payload = req.get("payload") or {}
        try:
            if op == "reset":
                forecaster = InProcessSeriesForecaster(
                    series_name=str(payload.get("series") or "sharpness"),
                    bucket_seconds=int(payload.get("bucket_seconds") or 10),
                    horizons=list(payload.get("horizons") or [1, 3, 6, 12, 30, 60]),
                    algorithm="kalman_holt_v1",
                    enable_adaptation=bool(payload.get("enable_adaptation", True)),
                    enable_conformal=bool(payload.get("enable_conformal", True)),
                )
                forecaster.reset(ctx or {})
                result: dict[str, Any] = {"reset": True}
            elif op == "update":
                if forecaster is None:
                    raise RuntimeError("worker_not_initialized")
                b = payload["bucket"]
                forecaster.update(
                    ClosedBucket(
                        bucket_index=int(b["bucket_index"]),
                        end_bucket_index=int(b["end_bucket_index"]),
                        start_utc=float(b["start_utc"]),
                        end_utc=float(b["end_utc"]),
                        start_mono=float(b["start_mono"]),
                        end_mono=float(b["end_mono"]),
                        total_count=int(b["total_count"]),
                        valid_count=int(b["valid_count"]),
                        unavailable_count=int(b["unavailable_count"]),
                        value=None if b["value"] is None else float(b["value"]),
                        is_gap=bool(b["is_gap"]),
                        gap_span=int(b.get("gap_span", 1)),
                    )
                )
                result = {"updated": True}
            elif op == "predict":
                if forecaster is None:
                    raise RuntimeError("worker_not_initialized")
                result = forecaster.predict([int(h) for h in payload.get("horizons") or []])
            else:
                raise ValueError(f"unsupported_op:{op}")
            out = {"request_id": req_id, "context": ctx, "ok": True, "result": result}
        except Exception as exc:
            out = {"request_id": req_id, "context": ctx, "ok": False, "error": str(exc)}
        sys.stdout.write(json.dumps(out, ensure_ascii=False, allow_nan=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess IPC tests
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        raise SystemExit(_run_builtin_worker())
