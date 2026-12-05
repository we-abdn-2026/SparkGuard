"""Local measurement pipeline. Model review never controls a physical device."""

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
import uuid

import cv2
import numpy as np

from src.config import load_settings
from src.frame_evidence import commit_baseline, commit_observation, incident_payload, persist_incident
from src.frame_processing import build_model_snapshot, measure_observation, prepare_baseline
from src.inspection.camera import Camera, CameraConfig, DummyCamera, VideoFileCamera
from src.inspection.spatial_evidence import SpatialIoUTracker
from src.llm import SparkXClient
from src.monitoring import DetectionRecord
from src.monitoring.alert_tracker import AlertTracker
from src.monitoring.measurement import detector_for, grayscale, reference_detection
from src.review_runtime import (
    execute_review_snapshot,
    poll_review as poll_pending_review,
    record_human_review,
    record_incident_assessment as save_incident_assessment,
    submit_review,
)
from src.storage import EvidenceStore

ROOT = Path(__file__).resolve().parent.parent
MODEL_LOCK = threading.Lock()
REVIEW_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="spark-review")


class ReviewFailure(RuntimeError):
    def __init__(self, message: str, evidence: dict[str, Any]):
        super().__init__(message)
        self.evidence = evidence


def review_snapshot(
    snapshot: dict[str, Any],
    context: str,
    model: str,
    endpoint: str,
    thinking: bool = False,
    deployment: dict | None = None,
    policy: dict | None = None,
) -> dict[str, Any]:
    return execute_review_snapshot(
        snapshot,
        context,
        model,
        endpoint,
        thinking,
        deployment,
        policy,
        client_cls=SparkXClient,
        lock=MODEL_LOCK,
        failure_cls=ReviewFailure,
    )


class Monitor:
    def __init__(self, db_path: Path | None = None):
        self.settings = load_settings()
        self.store = EvidenceStore(db_path or ROOT / self.settings["storage"]["database"])
        self.session = uuid.uuid4().hex
        self.camera: Camera | None = None
        self.source = "synthetic"
        self.injected = False
        self.detector = detector_for(self.settings)
        self.baseline: dict[str, Any] | None = None
        self.baseline_frame: np.ndarray | None = None
        self.reference_gray: np.ndarray | None = None
        self.last_frame: np.ndarray | None = None
        self.latest: dict[str, Any] | None = None
        self.history: deque = deque(maxlen=300)
        self.frame_count = 0
        self.review: dict[str, Any] | None = None
        self.review_error = ""
        self.review_failure: dict[str, Any] | None = None
        self.capture_error = ""
        self.assessment: dict[str, Any] | None = None
        self.pending: Future | None = None
        self.simulator = None
        self.simulator_key = None
        self.baseline_generation = 0
        self.context_epoch = 0
        self.active_regime: dict[str, Any] | None = None
        self.calibrated_reference: dict[str, Any] | None = None
        self.reference_records: list[DetectionRecord] = []
        self.pending_generation = 0
        self.pending_incident_id: int | None = None
        self.previous_frame: np.ndarray | None = None
        self.alerts = AlertTracker(self.settings["monitoring"]["alert_recovery_samples"])
        self.baseline_attempt: dict[str, Any] | None = None
        self.inspection_source = {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"}
        self.vision = None
        self.live_stream_reference_resolver = None
        self.spatial_tracker = SpatialIoUTracker()
        self.last_heatmap_png: Any = None
        self.forecast_snapshot_provider: Any = None

    def open_source(
        self,
        mode: str,
        device: int = 0,
        video: Path | None = None,
        backend: str = "auto",
    ) -> None:
        if mode not in ("synthetic", "video", "camera") or (mode == "video" and video is None):
            raise ValueError("Choose a valid capture source; video mode requires a file")
        candidate = (
            DummyCamera()
            if mode == "synthetic"
            else VideoFileCamera(video, loop=False)
            if mode == "video" and video
            else Camera(CameraConfig(device_id=device, backend=backend))
        )
        if not candidate.open():
            candidate.close()
            raise RuntimeError("Cannot open the selected camera/video source")
        try:
            self.reset_baseline("source_changed")
        except Exception:
            candidate.close()
            raise
        if self.camera:
            self.camera.close()
        self.camera = candidate
        self.source = mode

    def alert_closure(self, reason: str) -> list[tuple[str, float, dict]]:
        if not self.alerts.active:
            return []
        return [(
            "incident_closed",
            time.time(),
            {
                **self.alerts.snapshot(),
                "incident_id": self.alerts.episode["incident_id"],
                "reason": reason,
                "frame": self.frame_count,
                "baseline_generation": self.baseline_generation,
            },
        )]

    def reset_baseline(self, reason: str = "baseline_reset") -> None:
        self.store.append_many(self.session, self.alert_closure(reason))
        self._clear_baseline()

    def _clear_baseline(self) -> None:
        self.baseline_generation += 1
        self.context_epoch += 1
        self.active_regime = None
        self.calibrated_reference = None
        self.reference_records = []
        self.baseline = None
        self.baseline_frame = None
        self.last_frame = None
        self.latest = None
        self.review = None
        self.review_error = ""
        self.review_failure = None
        self.capture_error = ""
        self.assessment = None
        self.previous_frame = None
        self.alerts = AlertTracker(self.settings["monitoring"]["alert_recovery_samples"])
        self.baseline_attempt = None
        self.history.clear()
        self.reference_gray = None
        self.detector = detector_for(self.settings)
        self.spatial_tracker.reset()
        self.last_heatmap_png = None
        if self.vision is not None and hasattr(self.vision, "consume_spatial"):
            self.vision.consume_spatial()

    def read(self) -> np.ndarray:
        if not self.camera:
            raise RuntimeError("No capture source is open")
        ok, image = self.camera.read()
        if not ok or image is None:
            raise RuntimeError("Capture ended or camera disconnected")
        return cv2.resize(image, (640, 480), interpolation=cv2.INTER_AREA)

    def detection(self, frame: np.ndarray) -> DetectionRecord:
        if self.inspection_source.get("kind") in ("external_results", "external_live_stream"):
            raise RuntimeError("外部检测源必须使用显式对齐结果，禁止回退至演示代理")
        if self.vision is not None:
            return self.vision.infer(frame)
        if self.reference_gray is None:
            self.reference_gray = grayscale(frame).copy()
        return reference_detection(frame, self.reference_gray, time.time())

    def calibrate(
        self,
        count: int = 20,
        note: str = "",
        *,
        reference_images: list[np.ndarray] | None = None,
        provenance: dict[str, Any] | None = None,
        reference_records: list[DetectionRecord] | None = None,
    ) -> None:
        prepared = prepare_baseline(
            self,
            count,
            note,
            reference_images=reference_images,
            provenance=provenance,
            reference_records=reference_records,
        )
        commit_baseline(self, prepared)

    def process(
        self,
        frame: np.ndarray,
        scenario: str = "none",
        intensity: float = 0.5,
        *,
        sample: dict[str, Any] | None = None,
        detection_record: DetectionRecord | None = None,
    ) -> dict[str, Any]:
        observation = measure_observation(
            self,
            frame,
            scenario,
            intensity,
            sample=sample,
            detection_record=detection_record,
        )
        return commit_observation(self, observation)

    def capture_incident(
        self,
        trigger: str = "operator_bookmark",
        *,
        connection: sqlite3.Connection | None = None,
    ) -> int:
        return persist_incident(self, trigger, connection=connection)

    def record_incident_assessment(
        self,
        session: str,
        incident_id: int,
        outcome: str,
        note: str,
        **structured: Any,
    ) -> int:
        return save_incident_assessment(self, session, incident_id, outcome, note, **structured)

    def snapshot(self) -> dict[str, Any]:
        return build_model_snapshot(self)

    def request_review(
        self,
        context: str,
        model: str,
        endpoint: str,
        thinking: bool = False,
        incident_id: int | None = None,
        deployment: dict | None = None,
        policy: dict | None = None,
    ) -> None:
        submit_review(
            self,
            context,
            model,
            endpoint,
            thinking=thinking,
            incident_id=incident_id,
            deployment=deployment,
            policy=policy,
            submit_fn=REVIEW_POOL.submit,
            runner_fn=review_snapshot,
        )

    def poll_review(self) -> None:
        poll_pending_review(self, failure_cls=ReviewFailure)

    def record_assessment(self, outcome: str, note: str) -> None:
        record_human_review(self, outcome, note)

    def export(self) -> bytes:
        metadata = {
            "baseline": self.baseline,
            "exported": time.time(),
            "disclaimer": (
                "Synthetic/injected records are not field validation. "
                "Scores are heuristic; software-only simulated line control; no physical actuation."
            ),
        }
        return b"".join(self.store.export_session(self.session, metadata))

    def close(self) -> None:
        if self.vision is not None:
            self.vision.close()
        if self.camera:
            self.camera.close()
