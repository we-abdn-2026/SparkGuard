"""Atomic SQLite persistence for baselines, frame observations and frozen incidents."""

import base64
from copy import deepcopy
import sqlite3
import time
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

if TYPE_CHECKING:
    from src.frame_processing import FrameObservation, PreparedBaseline
    from src.pipeline import Monitor


def encode_png_bytes(frame: np.ndarray | None) -> bytes | None:
    if frame is None:
        return None
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError("Unable to encode incident evidence")
    return encoded.tobytes()


def encode_png_base64(frame: np.ndarray | None) -> str | None:
    raw = encode_png_bytes(frame)
    if raw is None:
        return None
    return base64.b64encode(raw).decode("ascii")


def incident_payload(
    monitor: "Monitor",
    trigger: str = "operator_bookmark",
    *,
    externalize: bool = True,
) -> dict[str, Any]:
    if monitor.latest is None or monitor.baseline is None:
        raise RuntimeError("A measured frame and baseline are required")
    encoded_frames = {
        "current": encode_png_bytes(monitor.last_frame),
        "previous": encode_png_bytes(monitor.previous_frame),
        "baseline": encode_png_bytes(monitor.baseline_frame),
    }
    heatmap_source = getattr(monitor, "last_heatmap_png", None)
    heatmap_bytes = (
        heatmap_source()
        if callable(heatmap_source)
        else heatmap_source
        if isinstance(heatmap_source, (bytes, bytearray))
        else None
    )
    if externalize:
        images: dict[str, Any] = {}
        with monitor.store.attachments.lifecycle.shared():
            for slot in ("current", "previous", "baseline"):
                raw = encoded_frames[slot]
                images[slot] = (
                    monitor.store.attachments.put_png_bytes(raw).to_payload()
                    if raw is not None
                    else None
                )
            if heatmap_bytes is not None:
                images["heatmap"] = monitor.store.attachments.put_png_bytes(
                    bytes(heatmap_bytes)
                ).to_payload()
    else:
        images = {
            slot: base64.b64encode(raw).decode("ascii") if raw is not None else None
            for slot, raw in encoded_frames.items()
        }
        if heatmap_bytes is not None:
            images["heatmap"] = base64.b64encode(bytes(heatmap_bytes)).decode("ascii")
    payload = {
        "trigger": trigger,
        "frame": monitor.latest["frame"],
        "baseline_generation": monitor.baseline_generation,
        "source": monitor.source,
        "synthetic": monitor.latest["synthetic"],
        "injected": monitor.latest["injected"],
        "scenario": monitor.latest["scenario"],
        "snapshot": monitor.snapshot(),
        "rule_report": monitor.latest["rule_report"],
        "detection": monitor.latest["detection"],
        "spatial_evidence": deepcopy(monitor.latest.get("spatial_evidence")),
        "inspection_source": monitor.inspection_source,
        "detection_availability": monitor.latest["detection_availability"],
        "images": images,
    }
    if "sample" in monitor.latest:
        payload["sample"] = monitor.latest["sample"]
    return payload


def persist_incident(
    monitor: "Monitor",
    trigger: str = "operator_bookmark",
    *,
    connection: sqlite3.Connection | None = None,
) -> int:
    with monitor.store.attachments.lifecycle.shared():
        payload = incident_payload(monitor, trigger, externalize=True)
        return monitor.store.append(
            monitor.session,
            "incident",
            time.time(),
            payload,
            connection=connection,
        )


def record_baseline_rejection(monitor: "Monitor", attempt: dict[str, Any], cause: Exception) -> None:
    attempt["error"] = str(cause)
    monitor.baseline_attempt = attempt
    try:
        monitor.store.append(monitor.session, "baseline_rejected", attempt["created"], attempt)
    except (sqlite3.Error, OSError) as storage_error:
        attempt["error"] += f"；拒绝记录无法保存：{storage_error}"
        raise RuntimeError(attempt["error"]) from cause


def commit_baseline(monitor: "Monitor", prepared: "PreparedBaseline") -> None:
    """Persist episode supersession and new baseline together before publishing live state."""
    attempt = prepared.attempt
    baseline = prepared.baseline
    encoded_reference_pngs: list[bytes] | None = None
    if prepared.records is not None and "replay" not in baseline:
        encoded_reference_pngs = []
        for image in prepared.images:
            raw = encode_png_bytes(image)
            if raw is None:
                raise RuntimeError("Unable to encode baseline reference image")
            encoded_reference_pngs.append(raw)
    try:
        monitor.store.append_many(
            monitor.session,
            monitor.alert_closure("baseline_replaced") + [("baseline", baseline["created"], baseline)],
        )
    except (sqlite3.Error, OSError) as exc:
        attempt["error"] = f"基线证据保存失败，旧基线保持不变：{exc}"
        monitor.baseline_attempt = attempt
        raise RuntimeError(attempt["error"]) from exc
    monitor._clear_baseline()
    monitor.detector = prepared.candidate
    monitor.reference_gray = prepared.reference_gray.copy()
    monitor.baseline_frame = prepared.images[0]
    monitor.last_frame = prepared.images[-1]
    monitor.baseline = baseline
    monitor.reference_records = list(prepared.records) if prepared.records is not None else []
    if encoded_reference_pngs is not None and prepared.records is not None:
        monitor.calibrated_reference = {
            "generation": monitor.baseline_generation,
            "png_bytes": encoded_reference_pngs,
            "records": list(prepared.records),
            "source": monitor.source,
            "inspection_source": deepcopy(monitor.inspection_source),
            "baseline": deepcopy(baseline),
        }
    monitor.baseline_attempt = {
        **attempt,
        "status": "passed",
        "retained_generation": None,
        "generation": monitor.baseline_generation,
    }


def commit_observation(monitor: "Monitor", observation: "FrameObservation") -> dict[str, Any]:
    """Commit incident lifecycle transition and frame observation in one SQLite transaction."""
    previous = (monitor.frame_count, monitor.previous_frame, monitor.last_frame, monitor.latest)
    previous_alerts = deepcopy(monitor.alerts)
    previous_heatmap = monitor.last_heatmap_png
    record = observation.record
    measured = observation.measured

    monitor.frame_count = observation.latest["frame"]
    monitor.previous_frame = monitor.last_frame
    monitor.last_frame = observation.frame
    monitor.latest = observation.latest
    monitor.last_heatmap_png = observation.heatmap_png_source

    spatial_ev = monitor.latest.get("spatial_evidence")
    primary_centroid: tuple[float, float] | None = None
    if isinstance(spatial_ev, dict):
        top_clusters = spatial_ev.get("top_clusters") or []
        if top_clusters and isinstance(top_clusters[0].get("centroid_norm"), list):
            c_raw = top_clusters[0]["centroid_norm"]
            if len(c_raw) == 2:
                primary_centroid = (float(c_raw[0]), float(c_raw[1]))
        cross_frame = monitor.spatial_tracker.observe(
            observation.spatial_mask_56,
            valid=(record.status == "ok" and spatial_ev.get("status") == "ok"),
            primary_centroid_norm=primary_centroid,
        )
        spatial_ev["cross_frame"] = cross_frame
    else:
        monitor.spatial_tracker.reset_streak()

    transition = monitor.alerts.observe(
        monitor.frame_count,
        monitor.baseline_generation,
        measured["rule_report"]["drift_type"],
        measured["rule_report"]["drift_detected"],
        record.status,
        not measured["warmup"],
    )
    monitor.latest["alert"] = monitor.alerts.snapshot()

    try:
        # Acquire attachment shared protection BEFORE opening SQLite transaction (strict lock order).
        with monitor.store.attachments.lifecycle.shared(), monitor.store.connect() as db:
            if transition == "opened":
                trigger = "inspection_unavailable" if record.status != "ok" else "rule_transition"
                # Invoke monitor.capture_incident so instance monkeypatches remain honored.
                incident_id = monitor.capture_incident(trigger, connection=db)
                monitor.alerts.episode["incident_id"] = incident_id
                monitor.latest["alert"] = monitor.alerts.snapshot()
            elif transition == "recovered":
                monitor.store.append(
                    monitor.session,
                    "incident_recovered",
                    monitor.latest["created"],
                    {
                        "incident_id": monitor.alerts.episode["incident_id"],
                        "frame": monitor.frame_count,
                        "baseline_generation": monitor.baseline_generation,
                        "reason": "consecutive_clear_frames",
                        "alert": monitor.alerts.snapshot(),
                        "snapshot": monitor.snapshot(),
                    },
                    connection=db,
                )
            elif transition == "updated":
                monitor.store.append(
                    monitor.session,
                    "incident_updated",
                    monitor.latest["created"],
                    {
                        "incident_id": monitor.alerts.episode["incident_id"],
                        "frame": monitor.frame_count,
                        "baseline_generation": monitor.baseline_generation,
                        "reason": "new_evidence_kind",
                        "trigger": "inspection_unavailable" if record.status != "ok" else "rule_transition",
                        "alert": monitor.alerts.snapshot(),
                        "snapshot": monitor.snapshot(),
                        "rule_report": monitor.latest["rule_report"],
                        "detection": monitor.latest["detection"],
                        "spatial_evidence": deepcopy(monitor.latest.get("spatial_evidence")),
                    },
                    connection=db,
                )
            monitor.store.append(
                monitor.session,
                "frame",
                monitor.latest["created"],
                monitor.latest,
                connection=db,
            )
    except (RuntimeError, ValueError, cv2.error, sqlite3.Error, OSError) as exc:
        monitor.frame_count, monitor.previous_frame, monitor.last_frame, monitor.latest = previous
        monitor.alerts = previous_alerts
        monitor.last_heatmap_png = previous_heatmap
        monitor.alerts.interrupt()
        # A failed observation breaks continuity; do not reuse its window as complete evidence.
        monitor.detector.consistency_tracker.records.clear()
        monitor.spatial_tracker.reset()
        raise RuntimeError(f"测量证据保存失败，监测已暂停：{exc}") from exc

    monitor.history.append(monitor.latest)
    return monitor.latest
