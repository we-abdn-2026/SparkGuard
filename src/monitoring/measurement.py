"""Executed replay measurement operations; no storage, locks or process lifecycle.

Keep all image conversions, baseline policy and numeric report projection here or
in the monitoring implementations covered by measurement_identity.
"""

from dataclasses import asdict

import cv2
import numpy as np

from src.inspection.quality_gate import quality_reasons
from src.monitoring import DetectionRecord, DriftDetector


class CalibrationError(RuntimeError):
    def __init__(self, message: str, metrics: dict[str, float]):
        super().__init__(message)
        self.metrics = metrics


def detector_for(settings: dict) -> DriftDetector:
    return DriftDetector({"window_size": settings["monitoring"]["window_size"]})


def grayscale(frame: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def reference_detection(frame: np.ndarray, reference: np.ndarray, timestamp: float) -> DetectionRecord:
    # Full-frame reference residual is a demo proxy, not a trained defect classifier.
    delta = float(np.mean(cv2.absdiff(grayscale(frame), reference))) / 255
    score = float(np.clip(1 - delta * 4, 0, 1))
    return DetectionRecord(timestamp, score >= 0.75, score, score < 0.75,
                           {"detector": "reference_residual_demo", "residual": delta})


def baseline_sample(candidate: DriftDetector, image: np.ndarray, previous: list) -> tuple:
    if image is None or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3 or not image.size:
        raise ValueError("Baseline requires non-empty uint8 BGR images")
    if previous and image.shape != previous[0].shape:
        raise ValueError("Baseline frame dimensions must match")
    image = image.copy()
    quality = candidate.image_analyzer.analyze(image).to_dict()
    return image, quality, quality_reasons(quality)


def reject_baseline(rejected: list[dict], count: int) -> None:
    if rejected:
        raise CalibrationError(
            f"基线质量门拒绝 {len(rejected)}/{count} 帧：过暗、过曝或缺少纹理；旧基线保持不变。",
            rejected[0]["image_quality"],
        )


def measure_frame(detector: DriftDetector, frame: np.ndarray, record: DetectionRecord) -> dict:
    report = detector.analyze(frame, record)
    availability = detector.consistency_tracker.availability()
    rule = asdict(report)
    rule["drift_type"] = report.drift_type.value
    return {"rule_report": rule, "window_count": len(detector.consistency_tracker.records),
            "warmup": not availability["ready"], "detection_availability": availability,
            "detection": asdict(record)}


def replay_measurement(payload: dict) -> dict:
    # Wall clocks and elapsed time are audit evidence, never numeric comparison inputs.
    return {"sample_id": payload["sample"]["id"], "image_sha256": payload["sample"]["sha256"],
            "rule_report": payload["rule_report"], "warmup": payload["warmup"],
            "window_count": payload["window_count"],
            "detection": {k: v for k, v in payload["detection"].items() if k != "timestamp"}}
