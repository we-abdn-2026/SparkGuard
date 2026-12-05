"""Pure spatial evidence extraction, cross-frame Spatial IoU tracking, and score-preserving model tap.

Wave 6 (Slices 27–28):
- Lives in `src/inspection/` (never `src/monitoring/`) so `V2_MEASUREMENT_IDENTITY` stays untouched.
- Never modifies byte-frozen `padim.py`, `methods.py`, `vision_model.py`, `alignment.py`, or `release_deployment.py`.
- Preserves exact `anomaly_score` and `is_ng` verdicts from underlying visual models.
- Marks `persistence_clue` strictly as an observational clue, never asserting physical ground truth.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
import math
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

SPATIAL_SCHEMA_VERSION = "spark-spatial-v1"
CANONICAL_WORK_SIZE = (320, 240)  # (width, height), exact 0.5x of 640x480
MASK_GRID_SIZE = (56, 56)  # (width, height), < 4 KiB per frame in ring buffer
DEFAULT_HISTORY_WINDOW = 5
MAX_TOP_CLUSTERS = 3
MIN_CLUSTER_PIXELS = 4


def unavailable_spatial_evidence(
    reason: str,
    *,
    source_kind: str = "unavailable",
    provenance: str = "unknown",
) -> dict[str, Any]:
    return {
        "schema_version": SPATIAL_SCHEMA_VERSION,
        "status": "unavailable",
        "reason": str(reason)[:200],
        "source_kind": source_kind,
        "provenance": provenance,
        "background_p50": None,
        "max_score": None,
        "p995_score": None,
        "peak_to_median_ratio": None,
        "exceed_area_ratio": None,
        "threshold_used": None,
        "threshold_source": "unavailable",
        "edge_halo_ratio": None,
        "top_clusters": [],
        "layer_decomposition": {
            "status": "unavailable",
            "shallow_score": None,
            "deep_score": None,
            "shallow_to_deep_ratio": None,
        },
        "cross_frame": {
            "status": "unavailable",
            "consecutive_valid_frames": 0,
            "active_mask_streak": 0,
            "spatial_iou": None,
            "centroid_drift_norm": None,
            "persistence_clue": "unavailable",
        },
    }


def _grid_cell_name(x_norm: float, y_norm: float) -> str:
    col = "left" if x_norm < (1.0 / 3.0) else "center" if x_norm < (2.0 / 3.0) else "right"
    row = "top" if y_norm < (1.0 / 3.0) else "middle" if y_norm < (2.0 / 3.0) else "bottom"
    if row == "middle" and col == "center":
        return "center"
    return f"{row}_{col}"


def _similarity_matrix_from_alignment(
    alignment: dict[str, Any] | None,
    *,
    width: int = 640,
    height: int = 480,
) -> np.ndarray | None:
    """Reconstruct forward similarity transform M (raw -> aligned) from `PoseAligner` evidence."""
    if not isinstance(alignment, dict) or alignment.get("status") != "passed":
        return None
    angle = alignment.get("angle_deg")
    scale = alignment.get("scale")
    shift_x = alignment.get("shift_x")
    shift_y = alignment.get("shift_y")
    if any(
        val is None or not isinstance(val, (int, float)) or not math.isfinite(float(val))
        for val in (angle, scale, shift_x, shift_y)
    ):
        return None
    if float(scale) <= 0.0:
        return None
    # PoseAligner estimates `matrix` mapping current frame -> reference frame:
    # cos_a = matrix[0, 0], sin_a = matrix[1, 0], angle_deg = degrees(atan2(sin, cos)),
    # shift_x = matrix[0, 2], shift_y = matrix[1, 2].
    rad = math.radians(float(angle))
    s = float(scale)
    cos_v = s * math.cos(rad)
    sin_v = s * math.sin(rad)
    # Guard against scale scaling between 640x480 and custom work sizes
    sx = width / 640.0
    sy = height / 480.0
    return np.array(
        [
            [cos_v, -sin_v, float(shift_x) * sx],
            [sin_v, cos_v, float(shift_y) * sy],
        ],
        dtype=np.float32,
    )


def _unwarp_from_aligned_to_frame(
    array_2d: np.ndarray,
    alignment: dict[str, Any] | None,
    *,
    target_w: int,
    target_h: int,
    interpolation: int = cv2.INTER_LINEAR,
    border_value: float = 0.0,
) -> np.ndarray:
    resized = cv2.resize(array_2d, (target_w, target_h), interpolation=interpolation)
    forward = _similarity_matrix_from_alignment(alignment, width=target_w, height=target_h)
    if forward is None:
        return resized
    inverse = cv2.invertAffineTransform(forward)
    return cv2.warpAffine(
        resized,
        inverse,
        (target_w, target_h),
        flags=interpolation,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_value,
    )


def _compute_edge_band(gray_image: np.ndarray | None, *, target_w: int, target_h: int) -> np.ndarray | None:
    if gray_image is None or not isinstance(gray_image, np.ndarray) or gray_image.size == 0:
        return None
    gray = (
        cv2.cvtColor(gray_image, cv2.COLOR_BGR2GRAY)
        if gray_image.ndim == 3
        else gray_image
    )
    small = cv2.resize(gray, (target_w, target_h), interpolation=cv2.INTER_AREA)
    if small.dtype != np.uint8:
        small = np.clip(small, 0, 255).astype(np.uint8)
    blurred = cv2.GaussianBlur(small, (5, 5), 1.0)
    med = float(np.median(blurred))
    low = int(max(12.0, 0.5 * med))
    high = int(max(30.0, min(240.0, 1.25 * med)))
    edges = cv2.Canny(blurred, low, high)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    dilated = cv2.dilate(edges, kernel, iterations=1)
    return dilated > 0


def extract_spatial_evidence(
    anomaly_map: np.ndarray,
    *,
    threshold: float | None = None,
    roi_mask: np.ndarray | None = None,
    reference_gray: np.ndarray | None = None,
    alignment: dict[str, Any] | None = None,
    layer_scores: dict[str, float | None] | None = None,
    source_kind: str = "local_visual",
    provenance: str = "upstream",
) -> tuple[dict[str, Any], np.ndarray | None]:
    """Pure function extracting structured `spatial_evidence` and canonical `(56, 56)` bool mask."""
    if (
        not isinstance(anomaly_map, np.ndarray)
        or anomaly_map.ndim != 2
        or anomaly_map.size == 0
        or not np.all(np.isfinite(anomaly_map))
    ):
        return (
            unavailable_spatial_evidence(
                "invalid_or_non_finite_anomaly_map",
                source_kind=source_kind,
                provenance=provenance,
            ),
            None,
        )

    work_w, work_h = CANONICAL_WORK_SIZE
    raw_map = np.maximum(anomaly_map.astype(np.float32, copy=False), 0.0)

    # Compute summary statistics in model/ROI space before inverse pose warp so scores match model space.
    if roi_mask is not None and isinstance(roi_mask, np.ndarray) and roi_mask.size > 0:
        roi_model = (
            cv2.resize(
                roi_mask.astype(np.uint8),
                (raw_map.shape[1], raw_map.shape[0]),
                interpolation=cv2.INTER_NEAREST,
            )
            > 0
        )
    else:
        roi_model = None

    active_vals = raw_map[roi_model] if (roi_model is not None and np.any(roi_model)) else raw_map.ravel()
    if active_vals.size == 0:
        return (
            unavailable_spatial_evidence(
                "empty_roi_mask",
                source_kind=source_kind,
                provenance=provenance,
            ),
            None,
        )

    bg_p50 = float(np.percentile(active_vals, 50.0))
    max_score = float(np.max(active_vals))
    p995_score = float(np.percentile(active_vals, 99.5))
    if (
        threshold is not None
        and not isinstance(threshold, bool)
        and isinstance(threshold, (int, float))
        and math.isfinite(float(threshold))
        and float(threshold) >= 0.0
    ):
        threshold_used = float(threshold)
        threshold_source = "decision_threshold"
    else:
        mad = float(np.median(np.abs(active_vals - bg_p50)))
        robust_sigma = max(1.4826 * mad, 1e-3)
        p95 = float(np.percentile(active_vals, 95.0))
        threshold_used = float(max(p95, bg_p50 + 3.5 * robust_sigma, 1e-3))
        threshold_source = "statistical_fallback"

    denom_floor = max(bg_p50, 0.05 * max(threshold_used, 1.0), 1e-2)
    peak_to_median = float(min(max_score / denom_floor, 999.0))

    # Map anomaly surface & ROI into canonical frame coordinates (320x240) so bboxes match `current` frame!
    frame_map = _unwarp_from_aligned_to_frame(
        raw_map,
        alignment,
        target_w=work_w,
        target_h=work_h,
        interpolation=cv2.INTER_LINEAR,
        border_value=0.0,
    )
    if roi_model is not None:
        frame_roi = (
            _unwarp_from_aligned_to_frame(
                roi_model.astype(np.uint8),
                alignment,
                target_w=work_w,
                target_h=work_h,
                interpolation=cv2.INTER_NEAREST,
                border_value=0.0,
            )
            > 0
        )
    else:
        frame_roi = np.ones((work_h, work_w), dtype=bool)

    valid_area = max(int(np.count_nonzero(frame_roi)), 1)
    supra_mask = (frame_map > threshold_used) & frame_roi
    supra_count = int(np.count_nonzero(supra_mask))
    exceed_area_ratio = float(supra_count / valid_area)

    # Edge ghosting ratio on structural contour band
    edge_halo_ratio: float | None = None
    if reference_gray is not None:
        ref_edge_aligned = _compute_edge_band(reference_gray, target_w=work_w, target_h=work_h)
        if ref_edge_aligned is not None:
            ref_edge_frame = (
                _unwarp_from_aligned_to_frame(
                    ref_edge_aligned.astype(np.uint8),
                    alignment,
                    target_w=work_w,
                    target_h=work_h,
                    interpolation=cv2.INTER_NEAREST,
                    border_value=0.0,
                )
                > 0
            )
            if supra_count > 0:
                edge_hits = int(np.count_nonzero(supra_mask & ref_edge_frame))
                edge_halo_ratio = round(float(edge_hits / supra_count), 4)
            else:
                edge_halo_ratio = 0.0

    # Connected-component topology (Top-K clusters)
    clusters: list[dict[str, Any]] = []
    if supra_count >= MIN_CLUSTER_PIXELS:
        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
            supra_mask.astype(np.uint8), connectivity=8
        )
        candidates: list[tuple[float, dict[str, Any]]] = []
        total_frame_area = float(work_w * work_h)
        for label_idx in range(1, num_labels):
            area_px = int(stats[label_idx, cv2.CC_STAT_AREA])
            if area_px < MIN_CLUSTER_PIXELS:
                continue
            comp_mask = labels == label_idx
            comp_u8 = comp_mask.astype(np.uint8)
            excess_energy = float(np.sum(np.maximum(frame_map[comp_mask] - threshold_used, 0.0)))
            peak_val = float(np.max(frame_map[comp_mask]))
            cx_px, cy_px = float(centroids[label_idx, 0]), float(centroids[label_idx, 1])
            x_norm = float(np.clip(cx_px / work_w, 0.0, 1.0))
            y_norm = float(np.clip(cy_px / work_h, 0.0, 1.0))

            bx = int(stats[label_idx, cv2.CC_STAT_LEFT])
            by = int(stats[label_idx, cv2.CC_STAT_TOP])
            bw = int(stats[label_idx, cv2.CC_STAT_WIDTH])
            bh = int(stats[label_idx, cv2.CC_STAT_HEIGHT])

            # Second-order central moments for rotation-invariant elongation
            moments = cv2.moments(comp_u8, binaryImage=True)
            m00 = max(float(moments["m00"]), 1.0)
            mu20 = float(moments["mu20"]) / m00
            mu02 = float(moments["mu02"]) / m00
            mu11 = float(moments["mu11"]) / m00
            diff = mu20 - mu02
            root = math.sqrt(max(diff * diff + 4.0 * mu11 * mu11, 0.0))
            # Add 1/12 pixel-variance regularization so 1px-thin lines stay finite and well-scaled
            lam1 = max(0.5 * (mu20 + mu02 + root) + (1.0 / 12.0), 1.0 / 12.0)
            lam2 = max(0.5 * (mu20 + mu02 - root) + (1.0 / 12.0), 1.0 / 12.0)
            elongation = float(min(math.sqrt(lam1 / lam2), 50.0))

            # Contour perimeter for compactness
            contours, _ = cv2.findContours(comp_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            perim = sum(float(cv2.arcLength(c, True)) for c in contours)
            compactness = (
                float(np.clip((4.0 * math.pi * area_px) / max(perim * perim, 1.0), 0.0, 1.0))
                if perim > 0.0
                else 1.0
            )
            in_roi = bool(
                float(np.count_nonzero(comp_mask & frame_roi)) / max(area_px, 1) >= 0.5
            )
            candidates.append(
                (
                    excess_energy,
                    {
                        "grid_cell": _grid_cell_name(x_norm, y_norm),
                        "in_roi": in_roi,
                        "area_ratio": round(float(area_px / total_frame_area), 6),
                        "peak_score": round(peak_val, 6),
                        "centroid_norm": [round(x_norm, 4), round(y_norm, 4)],
                        "bbox_norm": [
                            round(bx / work_w, 4),
                            round(by / work_h, 4),
                            round(bw / work_w, 4),
                            round(bh / work_h, 4),
                        ],
                        "elongation": round(elongation, 3),
                        "compactness": round(compactness, 4),
                    },
                )
            )
        candidates.sort(key=lambda item: (-item[0], -item[1]["peak_score"]))
        for idx, (_, cluster) in enumerate(candidates[:MAX_TOP_CLUSTERS], start=1):
            clusters.append({"rank": idx, **cluster})

    # Canonical (56, 56) mask for constant-memory cross-frame IoU tracking
    # Use float32 area averaging before > 0.0 binarization so sub-cell thin scratches are preserved!
    mask_56 = (
        cv2.resize(
            supra_mask.astype(np.float32),
            MASK_GRID_SIZE,
            interpolation=cv2.INTER_AREA,
        )
        > 0.0
    )

    layer_payload = {
        "status": "unavailable",
        "shallow_score": None,
        "deep_score": None,
        "shallow_to_deep_ratio": None,
    }
    if isinstance(layer_scores, dict):
        s_val = layer_scores.get("shallow_score")
        d_val = layer_scores.get("deep_score")
        if (
            s_val is not None
            and d_val is not None
            and math.isfinite(float(s_val))
            and math.isfinite(float(d_val))
        ):
            s_f = max(float(s_val), 0.0)
            d_f = max(float(d_val), 0.0)
            layer_payload = {
                "status": "ok",
                "shallow_score": round(s_f, 6),
                "deep_score": round(d_f, 6),
                "shallow_to_deep_ratio": round(s_f / max(d_f, 1e-4), 4),
            }

    evidence = {
        "schema_version": SPATIAL_SCHEMA_VERSION,
        "status": "ok",
        "reason": "",
        "source_kind": source_kind,
        "provenance": provenance,
        "background_p50": round(bg_p50, 6),
        "max_score": round(max_score, 6),
        "p995_score": round(p995_score, 6),
        "peak_to_median_ratio": round(peak_to_median, 4),
        "exceed_area_ratio": round(exceed_area_ratio, 6),
        "threshold_used": round(threshold_used, 6),
        "threshold_source": threshold_source,
        "edge_halo_ratio": edge_halo_ratio,
        "top_clusters": clusters,
        "layer_decomposition": layer_payload,
        "cross_frame": {
            "status": "warmup",
            "consecutive_valid_frames": 0,
            "active_mask_streak": 0,
            "spatial_iou": None,
            "centroid_drift_norm": None,
            "persistence_clue": "insufficient_history",
        },
    }
    return evidence, mask_56


def render_heatmap_overlay_png(
    anomaly_map: np.ndarray,
    *,
    threshold: float | None = None,
    roi_mask: np.ndarray | None = None,
    alignment: dict[str, Any] | None = None,
    out_size: tuple[int, int] = (640, 480),
) -> bytes | None:
    """Render a transparent-background 640x480 BGRA PNG heatmap overlay."""
    if (
        not isinstance(anomaly_map, np.ndarray)
        or anomaly_map.ndim != 2
        or anomaly_map.size == 0
        or not np.all(np.isfinite(anomaly_map))
    ):
        return None

    out_w, out_h = out_size
    raw_map = np.maximum(anomaly_map.astype(np.float32, copy=False), 0.0)
    frame_map = _unwarp_from_aligned_to_frame(
        raw_map,
        alignment,
        target_w=out_w,
        target_h=out_h,
        interpolation=cv2.INTER_LINEAR,
        border_value=0.0,
    )
    if roi_mask is not None and isinstance(roi_mask, np.ndarray) and roi_mask.size > 0:
        frame_roi = (
            _unwarp_from_aligned_to_frame(
                roi_mask.astype(np.uint8),
                alignment,
                target_w=out_w,
                target_h=out_h,
                interpolation=cv2.INTER_NEAREST,
                border_value=0.0,
            )
            > 0
        )
        frame_map = np.where(frame_roi, frame_map, 0.0)

    p50 = float(np.percentile(frame_map, 50.0))
    max_v = float(np.max(frame_map))
    thr = (
        float(threshold)
        if (
            threshold is not None
            and not isinstance(threshold, bool)
            and isinstance(threshold, (int, float))
            and math.isfinite(float(threshold))
            and float(threshold) >= 0.0
        )
        else max(float(np.percentile(frame_map, 95.0)), p50 + 1e-3)
    )
    floor_v = min(p50, 0.6 * thr)
    ceil_v = max(max_v, thr * 1.25, floor_v + 1e-3)
    norm = np.clip((frame_map - floor_v) / (ceil_v - floor_v), 0.0, 1.0)

    color_u8 = (norm * 255.0).astype(np.uint8)
    bgr = cv2.applyColorMap(color_u8, cv2.COLORMAP_INFERNO)

    # Transparent below background floor, smooth ramp over elevated & supra-threshold hotspots
    alpha = np.where(
        norm < 0.14,
        0.0,
        np.clip((np.maximum(norm - 0.14, 0.0) / 0.86) ** 0.8 * 205.0, 0.0, 205.0),
    ).astype(np.uint8)

    # Crisp contour highlight around supra-threshold regions
    supra_u8 = (frame_map > thr).astype(np.uint8) * 255
    if np.any(supra_u8):
        contours, _ = cv2.findContours(supra_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(bgr, contours, -1, (80, 245, 255), thickness=1, lineType=cv2.LINE_AA)
        contour_canvas = np.zeros_like(alpha)
        cv2.drawContours(contour_canvas, contours, -1, 240, thickness=1)
        alpha = np.maximum(alpha, contour_canvas)

    bgra = np.dstack([bgr, alpha])
    ok, encoded = cv2.imencode(".png", bgra)
    if not ok:
        return None
    return encoded.tobytes()


class SpatialIoUTracker:
    """Bounded constant-memory tracker for consecutive supra-threshold spatial masks."""

    def __init__(self, window: int = DEFAULT_HISTORY_WINDOW) -> None:
        self.window = max(2, int(window))
        self._history: deque[tuple[np.ndarray, tuple[float, float] | None]] = deque(
            maxlen=self.window
        )
        self._consecutive_valid: int = 0
        self._active_streak: int = 0

    def reset(self) -> None:
        self._history.clear()
        self._consecutive_valid = 0
        self._active_streak = 0

    def reset_streak(self) -> None:
        """Break consecutive mask continuity on timeout/error/missing/alignment failure."""
        self.reset()

    def snapshot_state(self) -> tuple[list[tuple[np.ndarray, tuple[float, float] | None]], int, int]:
        return (
            [(m.copy(), c) for m, c in self._history],
            self._consecutive_valid,
            self._active_streak,
        )

    def restore_state(
        self,
        state: tuple[list[tuple[np.ndarray, tuple[float, float] | None]], int, int],
    ) -> None:
        items, valid_n, active_n = state
        self._history = deque([(m.copy(), c) for m, c in items], maxlen=self.window)
        self._consecutive_valid = int(valid_n)
        self._active_streak = int(active_n)

    @staticmethod
    def _mask_centroid_norm(mask_56: np.ndarray) -> tuple[float, float] | None:
        ys, xs = np.nonzero(mask_56)
        if xs.size == 0:
            return None
        h, w = mask_56.shape
        return (float(np.mean(xs) / max(w, 1)), float(np.mean(ys) / max(h, 1)))

    def observe(
        self,
        mask_56: np.ndarray | None,
        *,
        valid: bool,
        primary_centroid_norm: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        if not valid or mask_56 is None or not isinstance(mask_56, np.ndarray):
            self.reset_streak()
            return {
                "status": "unavailable",
                "consecutive_valid_frames": 0,
                "active_mask_streak": 0,
                "spatial_iou": None,
                "centroid_drift_norm": None,
                "persistence_clue": "unavailable",
            }

        cur_bool = mask_56.astype(bool, copy=True)
        has_active = bool(np.any(cur_bool))
        centroid = (
            primary_centroid_norm
            if primary_centroid_norm is not None
            else self._mask_centroid_norm(cur_bool)
        )

        prev_entries = list(self._history)
        self._consecutive_valid += 1
        self._active_streak = (self._active_streak + 1) if has_active else 0
        self._history.append((cur_bool, centroid))

        if self._consecutive_valid < 2 or not prev_entries:
            return {
                "status": "warmup",
                "consecutive_valid_frames": self._consecutive_valid,
                "active_mask_streak": self._active_streak,
                "spatial_iou": None,
                "centroid_drift_norm": None,
                "persistence_clue": "insufficient_history",
            }

        ious: list[float] = []
        for prev_mask, _ in prev_entries:
            union = int(np.count_nonzero(cur_bool | prev_mask))
            if union == 0:
                ious.append(0.0)
            else:
                inter = int(np.count_nonzero(cur_bool & prev_mask))
                ious.append(float(inter / union))
        mean_iou = round(float(np.mean(ious)), 4)

        prev_centroid = prev_entries[-1][1]
        centroid_drift = (
            round(
                math.hypot(
                    centroid[0] - prev_centroid[0],
                    centroid[1] - prev_centroid[1],
                ),
                4,
            )
            if (centroid is not None and prev_centroid is not None)
            else None
        )

        if not has_active and all(not np.any(pm) for pm, _ in prev_entries):
            clue = "none"
        elif self._active_streak >= 3 and mean_iou >= 0.70:
            clue = "fixed_position_candidate"
        elif self._active_streak >= 2 and mean_iou < 0.35:
            clue = "moving_or_transient"
        else:
            clue = "intermittent_or_partial"

        return {
            "status": "ok",
            "consecutive_valid_frames": self._consecutive_valid,
            "active_mask_streak": self._active_streak,
            "spatial_iou": mean_iou,
            "centroid_drift_norm": centroid_drift,
            "persistence_clue": clue,
        }


def _precompute_padim_subspace_precisions(
    padim_model: Any, channels: np.ndarray
) -> tuple[tuple[np.ndarray, np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray, np.ndarray]] | None:
    """Precompute marginal Mahalanobis precision blocks for shallow (layer1) and deep (layer3) channels."""
    mean = getattr(padim_model, "mean", None)
    precision = getattr(padim_model, "precision", None)
    if (
        not isinstance(mean, np.ndarray)
        or not isinstance(precision, np.ndarray)
        or mean.ndim != 3
        or precision.ndim != 4
    ):
        return None
    shallow_idx = np.flatnonzero(channels < 64)
    deep_idx = np.flatnonzero(channels >= 192)
    if shallow_idx.size < 2 or deep_idx.size < 2:
        return None
    try:
        # Marginal covariance of a subset of variables is the corresponding subblock of Sigma = P^{-1}
        cov = np.linalg.inv(precision.astype(np.float64))
        cov_s = cov[:, :, shallow_idx, :][:, :, :, shallow_idx]
        cov_d = cov[:, :, deep_idx, :][:, :, :, deep_idx]
        prec_s = np.linalg.inv(cov_s + 1e-5 * np.eye(shallow_idx.size)).astype(np.float32)
        prec_d = np.linalg.inv(cov_d + 1e-5 * np.eye(deep_idx.size)).astype(np.float32)
        return (
            (shallow_idx, mean[:, :, shallow_idx].astype(np.float32), prec_s),
            (deep_idx, mean[:, :, deep_idx].astype(np.float32), prec_d),
        )
    except np.linalg.LinAlgError:
        return None


class SpatialModelTap:
    """Non-invasive wrapper capturing `anomaly_map` and multi-scale scores without altering `model.predict(frame)`."""

    def __init__(self, model: Any, *, root: Path | str | None = None) -> None:
        self._model = model
        self.id = model.id
        self.producer = model.producer
        self.recipe = model.recipe
        self._last_embedding: np.ndarray | None = None
        self._last_anomaly_map: np.ndarray | None = None
        self._subspace_blocks: Any = None
        self._reference_gray: np.ndarray | None = self._resolve_frozen_reference(model, root)
        self._install_hooks()

    @staticmethod
    def _resolve_frozen_reference(model: Any, root: Path | str | None) -> np.ndarray | None:
        aligner = getattr(model, "aligner", None)
        if aligner is not None:
            ref = getattr(aligner, "reference", None)
            if isinstance(ref, np.ndarray) and ref.size > 0:
                return ref
        model_ref = getattr(model, "reference", None)
        if isinstance(model_ref, np.ndarray) and model_ref.size > 0:
            return model_ref
        candidate_root = root if root is not None else getattr(model, "root", None)
        if candidate_root is not None:
            ref_path = Path(candidate_root) / "reference.png"
            if ref_path.is_file():
                loaded = cv2.imread(str(ref_path), cv2.IMREAD_GRAYSCALE)
                if loaded is not None and loaded.size > 0:
                    return loaded
        return None

    def _install_hooks(self) -> None:
        if hasattr(self._model, "pop_last_spatial"):
            return
        features_fn = getattr(self._model, "features", None)
        inner_model = getattr(self._model, "model", None)
        if callable(features_fn):
            channels = getattr(features_fn, "channels", None)
            if channels is None:
                channels = getattr(features_fn, "channel_indices", None)
            if isinstance(channels, np.ndarray) and inner_model is not None:
                self._subspace_blocks = _precompute_padim_subspace_precisions(
                    inner_model, channels
                )

            def tapped_features(images: Any) -> Any:
                emb = features_fn(images)
                if isinstance(emb, np.ndarray) and emb.ndim == 4 and emb.shape[0] == 1:
                    self._last_embedding = emb[0]
                return emb

            self._model.features = tapped_features

        if inner_model is not None and hasattr(inner_model, "predict"):
            orig_predict = inner_model.predict

            def tapped_inner_predict(embedding: Any) -> Any:
                score, amap = orig_predict(embedding)
                if isinstance(amap, np.ndarray) and amap.ndim == 2:
                    self._last_anomaly_map = amap
                return score, amap

            inner_model.predict = tapped_inner_predict

    def _compute_layer_scores(self, roi_mask: np.ndarray | None) -> dict[str, float | None] | None:
        emb = self._last_embedding
        if emb is None or self._subspace_blocks is None:
            return None
        (s_idx, s_mean, s_prec), (d_idx, d_mean, d_prec) = self._subspace_blocks
        if emb.shape[:2] != s_mean.shape[:2]:
            return None
        diff_s = emb[:, :, s_idx] - s_mean
        dist_s = np.sqrt(
            np.maximum(0.0, np.einsum("hwc,hwcd,hwd->hw", diff_s, s_prec, diff_s))
        ) / math.sqrt(max(s_idx.size, 1))
        diff_d = emb[:, :, d_idx] - d_mean
        dist_d = np.sqrt(
            np.maximum(0.0, np.einsum("hwc,hwcd,hwd->hw", diff_d, d_prec, diff_d))
        ) / math.sqrt(max(d_idx.size, 1))
        if roi_mask is not None and isinstance(roi_mask, np.ndarray) and roi_mask.size > 0:
            roi_56 = (
                cv2.resize(
                    roi_mask.astype(np.uint8),
                    (dist_s.shape[1], dist_s.shape[0]),
                    interpolation=cv2.INTER_NEAREST,
                )
                > 0
            )
            if np.any(roi_56):
                return {
                    "shallow_score": float(np.percentile(dist_s[roi_56], 99.0)),
                    "deep_score": float(np.percentile(dist_d[roi_56], 99.0)),
                }
        return {
            "shallow_score": float(np.percentile(dist_s, 99.0)),
            "deep_score": float(np.percentile(dist_d, 99.0)),
        }

    def predict_with_spatial(self, frame: np.ndarray) -> tuple[dict[str, Any], dict[str, Any]]:
        self._last_embedding = None
        self._last_anomaly_map = None
        prediction = self._model.predict(frame)

        provenance = str(self.producer.get("provenance") or "upstream")
        if prediction.get("status") != "ok":
            return prediction, {
                "spatial_evidence": unavailable_spatial_evidence(
                    f"detection_{prediction.get('status', 'error')}",
                    source_kind="local_visual",
                    provenance=provenance,
                ),
                "mask_56": None,
                "heatmap_png": None,
            }

        if hasattr(self._model, "pop_last_spatial"):
            custom = self._model.pop_last_spatial(frame, prediction)
            if custom is not None:
                return prediction, custom

        amap = self._last_anomaly_map
        if amap is None:
            return prediction, {
                "spatial_evidence": unavailable_spatial_evidence(
                    "model_did_not_emit_anomaly_map",
                    source_kind="local_visual",
                    provenance=provenance,
                ),
                "mask_56": None,
                "heatmap_png": None,
            }

        roi_mask = getattr(self._model, "mask", None)
        ref_gray = self._reference_gray
        raw_thr = self.recipe.get("decision_threshold")
        threshold = raw_thr if raw_thr is not None else self.producer.get("decision_threshold")
        alignment = prediction.get("alignment")
        layer_scores = self._compute_layer_scores(roi_mask)

        evidence, mask_56 = extract_spatial_evidence(
            amap,
            threshold=threshold,
            roi_mask=roi_mask,
            reference_gray=ref_gray,
            alignment=alignment,
            layer_scores=layer_scores,
            source_kind="local_visual",
            provenance=provenance,
        )
        heatmap_png = render_heatmap_overlay_png(
            amap,
            threshold=evidence.get("threshold_used"),
            roi_mask=roi_mask,
            alignment=alignment,
        )
        return prediction, {
            "spatial_evidence": evidence,
            "mask_56": mask_56,
            "heatmap_png": heatmap_png,
        }


def extract_residual_proxy_spatial(
    frame: np.ndarray,
    baseline_frame: np.ndarray | None,
    registration: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], np.ndarray | None, Callable[[], bytes | None]]:
    """Fast pixel-residual spatial extractor for `reference_residual_demo` mode (lazy PNG render)."""
    if (
        baseline_frame is None
        or not isinstance(frame, np.ndarray)
        or not isinstance(baseline_frame, np.ndarray)
        or frame.shape[:2] != baseline_frame.shape[:2]
    ):
        return (
            unavailable_spatial_evidence(
                "baseline_frame_unavailable",
                source_kind="reference_residual_proxy",
                provenance="synthetic_fixture",
            ),
            None,
            lambda: None,
        )

    cur_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    ref_gray = (
        cv2.cvtColor(baseline_frame, cv2.COLOR_BGR2GRAY)
        if baseline_frame.ndim == 3
        else baseline_frame
    )
    cur_small = cv2.GaussianBlur(
        cv2.resize(cur_gray, CANONICAL_WORK_SIZE, interpolation=cv2.INTER_AREA),
        (5, 5),
        1.0,
    ).astype(np.float32)
    ref_small = cv2.GaussianBlur(
        cv2.resize(ref_gray, CANONICAL_WORK_SIZE, interpolation=cv2.INTER_AREA),
        (5, 5),
        1.0,
    ).astype(np.float32)

    valid_mask = np.ones_like(cur_small, dtype=bool)
    if isinstance(registration, dict) and float(registration.get("response") or 0.0) > 0.25:
        sx = float(registration.get("shift_x") or 0.0) * (CANONICAL_WORK_SIZE[0] / 640.0)
        sy = float(registration.get("shift_y") or 0.0) * (CANONICAL_WORK_SIZE[1] / 480.0)
        if abs(sx) <= 80.0 and abs(sy) <= 60.0 and (abs(sx) >= 0.5 or abs(sy) >= 0.5):
            # Phase correlation shift `(shift_x, shift_y)` describes displacement of `frame` relative to `baseline`
            warp_m = np.array([[1.0, 0.0, sx], [0.0, 1.0, sy]], dtype=np.float32)
            warped_ref = cv2.warpAffine(
                ref_small,
                warp_m,
                CANONICAL_WORK_SIZE,
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
            # Evaluate both +shift and -shift conventions and pick the better-aligned residual
            warp_m_neg = np.array([[1.0, 0.0, -sx], [0.0, 1.0, -sy]], dtype=np.float32)
            warped_ref_neg = cv2.warpAffine(
                ref_small,
                warp_m_neg,
                CANONICAL_WORK_SIZE,
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
            res_pos = np.abs(cur_small - warped_ref)
            res_neg = np.abs(cur_small - warped_ref_neg)
            residual_map = res_pos if float(np.mean(res_pos)) <= float(np.mean(res_neg)) else res_neg
            pad_x = int(math.ceil(abs(sx))) + 2
            pad_y = int(math.ceil(abs(sy))) + 2
            if pad_x < CANONICAL_WORK_SIZE[0] // 3 and pad_y < CANONICAL_WORK_SIZE[1] // 3:
                valid_mask[:pad_y, :] = False
                valid_mask[-pad_y:, :] = False
                valid_mask[:, :pad_x] = False
                valid_mask[:, -pad_x:] = False
        else:
            residual_map = np.abs(cur_small - ref_small)
    else:
        residual_map = np.abs(cur_small - ref_small)

    # Fixed 24.0 gray-level delta threshold for residual proxy anomaly clustering
    evidence, mask_56 = extract_spatial_evidence(
        residual_map,
        threshold=24.0,
        roi_mask=valid_mask,
        reference_gray=ref_gray,
        alignment=None,
        layer_scores=None,
        source_kind="reference_residual_proxy",
        provenance="synthetic_fixture",
    )

    def _lazy_render() -> bytes | None:
        return render_heatmap_overlay_png(
            residual_map,
            threshold=evidence.get("threshold_used"),
            roi_mask=valid_mask,
            alignment=None,
        )

    return evidence, mask_56, _lazy_render
