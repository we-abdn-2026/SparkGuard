"""Unified reserve -> prepare -> verify -> commit transitions for vision and replay."""

from dataclasses import dataclass, field
from pathlib import Path
import platform
import tempfile
from typing import TYPE_CHECKING, Any
import uuid

import cv2
import numpy as np

from src.datasets import digest
from src.inspection.results import detection_record
from src.monitoring.measurement_identity import measurement_identity, orchestration_provenance
from src.pipeline import Monitor

if TYPE_CHECKING:
    from src.api.service import Workstation


@dataclass(frozen=True)
class TransitionToken:
    id: str
    kind: str
    monitor: Monitor
    session: str
    baseline_generation: int
    context_epoch: int
    frame_count: int
    epoch: int


@dataclass
class PreparedReplay:
    candidate: Monitor
    replay: dict[str, Any]
    committed: bool = field(default=False)


def reserve_transition(
    station: "Workstation",
    kind: str,
    *,
    expected_context: tuple[str, int, int] | None = None,
) -> TransitionToken:
    """Reserve an exclusive workstation transition without holding the lock during preparation."""
    if kind not in ("vision", "replay", "regime"):
        raise ValueError(f"Unsupported transition kind: {kind}")
    with station.lock:
        station.require_transition_idle()
        station.require_preview_idle()
        if station.stop.is_set():
            raise RuntimeError("应用正在关闭")
        if station.maintenance_busy:
            raise RuntimeError("存储维护进行中，请等待完成后再操作")
        if kind == "vision":
            if station.running or station.replay is not None or station.monitor.pending is not None:
                raise RuntimeError("请暂停监测、结束模型复核并切回普通采集源")
        elif kind == "regime":
            if station.profile == "lab":
                raise RuntimeError("Lab 不支持切换生产工况")
            if station.running or station.replay is not None:
                raise RuntimeError("请暂停实时监测并退出数据集回放后再激活工况")
            station.monitor.poll_review()
            if station.monitor.pending is not None:
                raise RuntimeError("模型复核进行中，请等待完成后再激活工况")
            if station.line_control is not None and station.line_control.snapshot()["state"] == "pending":
                raise RuntimeError("模拟停线控制命令待反馈，请等待完成后再激活工况")
            if expected_context is not None and (
                station.monitor.session,
                station.monitor.baseline_generation,
                station.monitor.context_epoch,
            ) != expected_context:
                raise RuntimeError("工作站观测上下文已变化，请刷新后再激活工况")
        else:
            if station.running:
                raise RuntimeError("请先暂停当前监测，再建立回放")
            station.monitor.poll_review()
            if station.monitor.pending is not None:
                raise RuntimeError("模型复核进行中，请等待完成后切换回放")
        token = TransitionToken(
            id=uuid.uuid4().hex,
            kind=kind,
            monitor=station.monitor,
            session=station.monitor.session,
            baseline_generation=station.monitor.baseline_generation,
            context_epoch=station.monitor.context_epoch,
            frame_count=station.monitor.frame_count,
            epoch=station._state_epoch,
        )
        station._transition_id = token.id
        station._transition_kind = kind
        if kind == "vision":
            station.vision_loading = True
            station.vision_management_error = ""
        elif kind == "regime":
            station.regime_loading = True
        else:
            station.replay_loading = True
        return token


def release_transition(station: "Workstation", token: TransitionToken | None) -> None:
    """Release only the reservation owned by `token`, never a newer caller's reservation."""
    if token is None:
        return
    with station.lock:
        if station._transition_id != token.id:
            return
        station._transition_id = None
        station._transition_kind = None
        if token.kind == "vision":
            station.vision_loading = False
        elif token.kind == "regime":
            station.regime_loading = False
        else:
            station.replay_loading = False


def _verify_token(station: "Workstation", token: TransitionToken, stale_message: str) -> None:
    if (
        station._transition_id != token.id
        or station.stop.is_set()
        or station.maintenance_busy
        or station.running
        or station.monitor.pending is not None
        or station.vision_frame is not None
        or station.is_stream_frame_pending()
        or station.preview_saving > 0
        or (token.kind in ("vision", "regime") and station.replay is not None)
        or (
            token.kind == "regime"
            and station.line_control is not None
            and station.line_control.snapshot()["state"] == "pending"
        )
        or station.monitor is not token.monitor
        or (
            station.monitor.session,
            station.monitor.baseline_generation,
            station.monitor.context_epoch,
            station.monitor.frame_count,
            station._state_epoch,
        )
        != (
            token.session,
            token.baseline_generation,
            token.context_epoch,
            token.frame_count,
            token.epoch,
        )
    ):
        raise RuntimeError(stale_message)


def prepare_replay(
    station: "Workstation",
    token: TransitionToken,
    dataset_id: str,
    result_id: str | None = None,
) -> PreparedReplay:
    """Load dataset/results, verify all sample pixels and calibrate in an isolated temp DB."""
    if token.kind != "replay":
        raise ValueError("Replay preparation requires a replay transition token")
    datasets = station.datasets
    results = station.results
    manifest = datasets.load(dataset_id)
    references = [sample for sample in manifest["samples"] if sample["split"] == "baseline"]
    evaluations = [sample for sample in manifest["samples"] if sample["split"] == "evaluation"]
    package = results.load(result_id) if result_id else None
    reference_records = None
    if package:
        if package["dataset_id"] != dataset_id:
            raise ValueError("检测结果包与所选数据集不匹配")
        reference_records = [detection_record(package, sample, index) for index, sample in enumerate(references)]
        if any(record.status != "ok" for record in reference_records):
            raise ValueError("基线检测结果不完整或存在失败，不能建立外部检测回放")
    # Preflight every sample image (both baseline and evaluation) before mutating live state.
    images = []
    for sample in manifest["samples"]:
        frame = datasets.image(dataset_id, sample)
        if sample["split"] == "baseline":
            images.append(frame)

    with tempfile.TemporaryDirectory(prefix="spark-replay-prep-") as staging:
        candidate = Monitor(Path(staging) / "candidate.sqlite")
        candidate.source = "dataset"
        if package:
            candidate.inspection_source = {
                "kind": "external_results",
                "result_id": result_id,
                "provenance": package["producer"]["provenance"],
                "producer": package["producer"],
            }
        identity = measurement_identity()
        config = {
            "dataset_id": dataset_id,
            "baseline_ids": [sample["id"] for sample in references],
            "evaluation_ids": [sample["id"] for sample in evaluations],
            "window_size": candidate.settings["monitoring"]["window_size"],
            "alert_policy": {
                "recovery_samples": candidate.settings["monitoring"]["alert_recovery_samples"],
                "complete_detection_window_required": True,
            },
            "thresholds": candidate.detector.thresholds,
            "detector": candidate.inspection_source["kind"],
            "inspection_source": candidate.inspection_source,
            "normalization": manifest["normalization"],
            "software": {
                "python": platform.python_version(),
                "opencv": cv2.__version__,
                "numpy": np.__version__,
            },
            "measurement_version": identity["measurement_version"],
            "measurement_identity": identity,
            "measurement_source_sha256": identity["measurement_source_sha256"],
        }
        fingerprint = digest(config)
        try:
            candidate.calibrate(
                reference_images=images,
                reference_records=reference_records,
                provenance={
                    "config": config,
                    "fingerprint": fingerprint,
                    "orchestration": orchestration_provenance(),
                },
            )
        except Exception:
            candidate.close()
            raise

    replay = {
        "dataset_id": dataset_id,
        "manifest": manifest,
        "samples": evaluations,
        "position": 0,
        "config": config,
        "fingerprint": fingerprint,
        "inspection_results": package,
    }
    return PreparedReplay(candidate=candidate, replay=replay)


def commit_replay(station: "Workstation", token: TransitionToken, prepared: PreparedReplay) -> dict[str, Any]:
    """Verify reservation, atomically persist old closure + new baseline, and swap Monitor."""
    old_monitor = None
    with station.lock:
        _verify_token(station, token, "工作站状态已变化，请重新建立回放")
        real_store = station.monitor.store
        closure = station.monitor.alert_closure("replay_replaced")
        baseline = prepared.candidate.baseline
        with real_store.connect() as db:
            if closure:
                real_store.append_many(station.monitor.session, closure, connection=db)
            real_store.append_many(
                prepared.candidate.session,
                [("baseline", baseline["created"], baseline)],
                connection=db,
            )
        # Only infallible memory updates execute after the SQLite transaction commits.
        prepared.candidate.store = real_store
        old_monitor = station.monitor
        prepared.candidate.context_epoch = max(
            prepared.candidate.context_epoch, old_monitor.context_epoch + 1
        )
        prepared.candidate.forecast_snapshot_provider = getattr(
            station, "_safe_forecast_for_snapshot", None
        )
        station.monitor = prepared.candidate
        station.scenario = "none"
        station.replay = prepared.replay
        station.on_context_changed()
        station._state_epoch += 1
        release_transition(station, token)
        prepared.committed = True
        summary = station.replay_state()
    if old_monitor is not None:
        try:
            old_monitor.close()
        except Exception as exc:
            raise RuntimeError(f"回放已建立生效，但旧采集资源清理失败：{exc}") from exc
    return summary


def run_replay_transition(
    station: "Workstation",
    dataset_id: str,
    result_id: str | None = None,
) -> dict[str, Any]:
    token = reserve_transition(station, "replay")
    prepared = None
    try:
        prepared = prepare_replay(station, token, dataset_id, result_id)
        return commit_replay(station, token, prepared)
    finally:
        try:
            if prepared is not None and not prepared.committed:
                prepared.candidate.close()
        finally:
            release_transition(station, token)


def prepare_vision(root: Path, timeout_seconds: float):
    # Late import preserves test monkeypatches on src.inspection.runtime.VisionRuntime.
    from src.inspection.runtime import VisionRuntime

    return VisionRuntime(root, timeout_seconds)


def commit_vision(station: "Workstation", token: TransitionToken, candidate) -> tuple[dict[str, Any], Any]:
    """Verify reservation, reset baseline durably, swap vision runtime and return previous runtime.

    Note: `token` remains reserved until post-commit `previous.close()` and `record_selection()`
    finish in `run_vision_transition`, preventing a second switch from overtaking selection history
    or having its `vision_management_error` overwritten by an earlier switch's cleanup.
    """
    with station.lock:
        _verify_token(station, token, "工作站状态已变化，请重新连接视觉模型")
        station.monitor.reset_baseline("visual_detector_changed")
        previous = station.monitor.vision
        station.monitor.vision = candidate
        station.monitor.inspection_source = {
            "kind": "local_visual",
            "provenance": candidate.producer["provenance"],
            "producer": candidate.producer,
            "model_id": candidate.id,
        }
        station.scenario = "none"
        station.on_context_changed()
        station.vision_management_error = ""
        station._state_epoch += 1
        return candidate.state(), previous


def run_vision_transition(
    station: "Workstation",
    root: Path,
    timeout_seconds: float,
    model_id: str | None = None,
) -> dict[str, Any]:
    token = reserve_transition(station, "vision")
    candidate = None
    committed = False
    previous = None
    try:
        try:
            candidate = prepare_vision(root, timeout_seconds)
            if model_id is not None and candidate.id != model_id:
                raise ValueError("已登记模型内容变化，请重新登记正确版本")
            runtime_state, previous = commit_vision(station, token, candidate)
            committed = True
            candidate = None
        except (OSError, EOFError, ValueError) as exc:
            message = f"视觉模型连接失败：{exc}"
            with station.lock:
                station.vision_management_error = message
            raise ValueError(message) from exc
        except Exception as exc:
            with station.lock:
                station.vision_management_error = str(exc)
            raise
        finally:
            if candidate is not None and not committed:
                candidate.close()

        cleanup_error = None
        if previous is not None:
            try:
                previous.close()
            except Exception as exc:
                cleanup_error = f"视觉模型已加载生效，但旧视觉进程关闭失败：{exc}"
        if model_id is not None and station.vision_catalog is not None:
            try:
                station.vision_catalog.record_selection(model_id, timeout_seconds)
            except Exception as exc:
                message = f"视觉模型已加载生效，但最近选择配置未能保存：{exc}"
                with station.lock:
                    station.vision_management_error = message
                raise RuntimeError(message) from exc
        if cleanup_error is not None:
            with station.lock:
                station.vision_management_error = cleanup_error
            raise RuntimeError(cleanup_error)
        return runtime_state
    finally:
        release_transition(station, token)
