"""Baseline calibration, per-frame measurement orchestration and safe model snapshots.

Note: underlying frozen detectors and consistency windows remain stateful per Monitor;
this module separates calculation orchestration from SQLite persistence and review scheduling.
"""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import time
from typing import TYPE_CHECKING, Any, Callable

import cv2
import numpy as np

from src.frame_evidence import record_baseline_rejection
from src.inspection.simulator import DriftScenario, create_simulator
from src.inspection.spatial_evidence import (
    extract_residual_proxy_spatial,
    unavailable_spatial_evidence,
)
from src.monitoring import DetectionRecord
from src.monitoring.measurement import (
    baseline_sample,
    detector_for,
    grayscale,
    measure_frame,
    reference_detection,
    reject_baseline,
)

if TYPE_CHECKING:
    from src.pipeline import Monitor


@dataclass
class PreparedBaseline:
    candidate: Any
    reference_gray: np.ndarray
    images: list[np.ndarray]
    baseline: dict[str, Any]
    attempt: dict[str, Any]
    records: list[DetectionRecord] | None = None


@dataclass
class FrameObservation:
    frame: np.ndarray
    record: DetectionRecord
    measured: dict[str, Any]
    latest: dict[str, Any]
    spatial_mask_56: np.ndarray | None = None
    heatmap_png_source: bytes | Callable[[], bytes | None] | None = None


def prepare_baseline(
    monitor: "Monitor",
    count: int = 20,
    note: str = "",
    *,
    reference_images: list[np.ndarray] | None = None,
    provenance: dict[str, Any] | None = None,
    reference_records: list[DetectionRecord] | None = None,
) -> PreparedBaseline:
    if reference_images is not None:
        count = len(reference_images)
    if not 10 <= count <= 100:
        raise ValueError("Baseline sample count must be 10..100")
    if reference_records is not None and (
        len(reference_records) != count or any(r.status != "ok" for r in reference_records)
    ):
        raise ValueError("外部基线结果必须逐样本对齐且全部成功")
    if monitor.inspection_source["kind"] == "external_results" and reference_records is None:
        raise ValueError("外部检测模式必须提供基线检测结果")

    images, sample_metrics, rejected = [], [], []
    candidate = detector_for(monitor.settings)
    attempt = {
        "created": time.time(),
        "requested_samples": count,
        "valid_samples": 0,
        "rejected_samples": rejected,
        "status": "rejected",
        "error": "",
        "retained_generation": monitor.baseline_generation if monitor.baseline else None,
    }
    try:
        for index in range(count):
            image = monitor.read() if reference_images is None else reference_images[index]
            image, quality, reasons = baseline_sample(candidate, image, images)
            if reasons:
                rejected.append({"index": index + 1, "reasons": reasons, "image_quality": quality})
            else:
                attempt["valid_samples"] += 1
            images.append(image)
            sample_metrics.append(quality)
        reject_baseline(rejected, count)
        reference_gray = grayscale(images[0])
        records = (
            reference_records
            if reference_records is not None
            else [
                monitor.live_stream_reference_resolver(image, index)
                for index, image in enumerate(images)
            ]
            if monitor.inspection_source.get("kind") == "external_live_stream"
            and monitor.live_stream_reference_resolver is not None
            else [monitor.detection(image) for image in images]
            if monitor.vision is not None or monitor.inspection_source.get("kind") == "external_live_stream"
            else [reference_detection(image, reference_gray, time.time()) for image in images]
        )
        if any(record.status != "ok" for record in records):
            raise RuntimeError("视觉基线检测失败／超时，旧基线保持不变；核验模型后重试")
        candidate.set_baseline(images, records)
        ok, encoded = cv2.imencode(".png", images[0])
        if not ok:
            raise RuntimeError("Unable to encode baseline")
    except (RuntimeError, ValueError, cv2.error) as exc:
        record_baseline_rejection(monitor, attempt, exc)
        raise

    baseline = {
        "sample_count": len(images),
        "source": monitor.source,
        "injected": False,
        "image_quality": candidate.image_analyzer.baseline.to_dict(),
        "consistency": candidate.consistency_tracker.baseline.to_dict(),
        "frame_sha256": hashlib.sha256(encoded.tobytes()).hexdigest(),
        "created": time.time(),
        "generation": monitor.baseline_generation + 1,
        "quality_samples": sample_metrics,
        "operator_note": note.strip()[:2000],
        "inspection_source": monitor.inspection_source,
        "quality_gate": {
            "status": "passed",
            "valid_samples": count,
            "rejected_samples": 0,
            "policy": "all_samples",
            "brightness_range_exclusive": [10, 245],
            "minimum_contrast": 1,
        },
    }
    if provenance is not None:
        baseline["replay"] = provenance
    return PreparedBaseline(
        candidate=candidate,
        reference_gray=reference_gray,
        images=images,
        baseline=baseline,
        attempt=attempt,
        records=list(records),
    )


def measure_observation(
    monitor: "Monitor",
    frame: np.ndarray,
    scenario: str = "none",
    intensity: float = 0.5,
    *,
    sample: dict[str, Any] | None = None,
    detection_record: DetectionRecord | None = None,
) -> FrameObservation:
    if not monitor.baseline:
        raise RuntimeError("A baseline is required")
    if (
        monitor.inspection_source["kind"] in ("external_results", "external_live_stream")
        and detection_record is None
    ):
        raise RuntimeError("外部检测结果不可用，禁止回退至演示代理")
    if (
        monitor.vision is not None
        or monitor.inspection_source.get("kind") == "external_live_stream"
    ) and scenario != "none":
        raise RuntimeError("实时视觉或外部实时检测流模式不允许叠加未对齐的演示扰动")

    start = time.perf_counter()
    injected = scenario != "none" and intensity > 0
    if injected:
        key = (scenario, intensity)
        if monitor.simulator_key != key:
            options = {"direction": "right"} if scenario == "position_shift" else {}
            monitor.simulator = create_simulator(DriftScenario(scenario), intensity, **options)
            monitor.simulator_key = key
        frame = monitor.simulator.apply(frame)
    if sample is not None:
        injected = sample["perturbation"] != "none"
    monitor.injected = injected

    record = monitor.detection(frame) if detection_record is None else detection_record
    measured = measure_frame(monitor.detector, frame, record)

    src_kind = str(monitor.inspection_source.get("kind") or "reference_residual_demo")
    src_prov = str(monitor.inspection_source.get("provenance") or "synthetic_fixture")
    spatial_mask_56: np.ndarray | None = None
    heatmap_png_source: bytes | Callable[[], bytes | None] | None = None
    if record.status != "ok":
        spatial_evidence = unavailable_spatial_evidence(
            f"detection_{record.status}",
            source_kind=src_kind,
            provenance=src_prov,
        )
    elif monitor.vision is not None and hasattr(monitor.vision, "consume_spatial"):
        worker_spatial = monitor.vision.consume_spatial()
        if isinstance(worker_spatial, dict) and isinstance(worker_spatial.get("spatial_evidence"), dict):
            spatial_evidence = deepcopy(worker_spatial["spatial_evidence"])
            spatial_mask_56 = worker_spatial.get("mask_56")
            heatmap_png_source = worker_spatial.get("heatmap_png")
        else:
            spatial_evidence = unavailable_spatial_evidence(
                "visual_worker_spatial_unavailable",
                source_kind="local_visual",
                provenance=src_prov,
            )
    elif src_kind == "reference_residual_demo":
        registration = (
            measured.get("rule_report", {})
            .get("metrics", {})
            .get("image_drift", {})
            .get("registration")
        )
        spatial_evidence, spatial_mask_56, heatmap_png_source = extract_residual_proxy_spatial(
            frame, monitor.baseline_frame, registration
        )
    else:
        spatial_evidence = unavailable_spatial_evidence(
            "no_spatial_map_from_external_source",
            source_kind=src_kind,
            provenance=src_prov,
        )

    latest = {
        "frame": monitor.frame_count + 1,
        "created": time.time(),
        "source": monitor.source,
        "synthetic": sample["origin"] == "synthetic" if sample else monitor.source == "synthetic",
        "injected": injected,
        "scenario": sample["perturbation"] if sample else scenario if injected else "none",
        "intensity": None if sample and injected else intensity if injected else 0,
        "baseline_generation": monitor.baseline_generation,
        **measured,
        "spatial_evidence": spatial_evidence,
        "inspection_source": monitor.inspection_source,
        "vision_ms": round((time.perf_counter() - start) * 1000, 2),
    }
    if sample is not None:
        # Metadata and labels are retained separately from the model snapshot.
        latest["sample"] = sample
    return FrameObservation(
        frame=frame,
        record=record,
        measured=measured,
        latest=latest,
        spatial_mask_56=spatial_mask_56,
        heatmap_png_source=heatmap_png_source,
    )


def build_model_snapshot(monitor: "Monitor") -> dict[str, Any]:
    if not monitor.latest:
        raise RuntimeError("No measurement is available")
    # Ground-truth scenario labels and dataset annotations are withheld from model inference.
    safe = {
        k: v for k, v in monitor.latest.items()
        if k not in ("scenario", "intensity", "rule_report", "sample")
    }
    safe["detection"] = {
        k: monitor.latest["detection"][k]
        for k in ("detected", "confidence", "is_ng", "status")
    }
    safe["inspection_source"] = {
        k: monitor.inspection_source[k] for k in ("kind", "provenance")
    }
    if monitor.inspection_source.get("producer"):
        safe["inspection_source"]["score_semantics"] = monitor.inspection_source["producer"]["score_semantics"]
    metrics = monitor.latest["rule_report"]["metrics"]
    safe["current_metrics"] = {
        "image_quality": metrics["image_quality"],
        "consistency": metrics["consistency"],
        "relative_changes": metrics["image_drift"].get("changes", {}),
        "registration": metrics["image_drift"].get("registration", {}),
    }
    safe["baseline"] = {
        key: monitor.baseline[key] for key in ("sample_count", "image_quality", "consistency")
    }
    recent_items = (
        list(monitor.history)
        if monitor.history and monitor.history[-1] is monitor.latest
        else [*monitor.history, monitor.latest]
    )[-5:]
    safe["recent_trend"] = [
        {
            "frame": item["frame"],
            "confidence": item["detection"]["confidence"],
            "sharpness": item["rule_report"]["metrics"]["image_quality"]["sharpness"],
            "brightness": item["rule_report"]["metrics"]["image_quality"]["brightness"],
        }
        for item in recent_items
    ]
    safe["limitation"] = (
        "Imported upstream predictions, not independent ground truth; no environmental sensors."
        if monitor.inspection_source["kind"] in ("external_results", "local_visual")
        else "Reference-residual demo detector; no product defect ground truth or environmental sensors."
    )
    forecast_provider = getattr(monitor, "forecast_snapshot_provider", None)
    if callable(forecast_provider):
        fc_data = forecast_provider()
        if isinstance(fc_data, dict):
            safe["forecasting"] = fc_data
    return json.loads(json.dumps(safe, allow_nan=False))
