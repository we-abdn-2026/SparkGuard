"""Wave 6 Slices 27–28 tests: SpatialEvidenceExtractor, SpatialIoUTracker & externalized heatmaps."""

from __future__ import annotations

import base64
import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.acquisition import write_json
from src.api.app import create_app
from src.datasets import file_digest
from src.evidence_attachments import verify_png_bytes
from src.inspection.padim import PaDiM
from src.inspection.spatial_evidence import (
    SpatialIoUTracker,
    SpatialModelTap,
    extract_spatial_evidence,
    render_heatmap_overlay_png,
)
from src.inspection.vision_model import VisionModel, method_digest


def test_spatial_evidence_extractor_geometry_elongation_roi_and_halo():
    # 0. Valid zero decision_threshold=0.0 is preserved (never replaced by statistical fallback).
    pos_map = np.full((224, 224), 0.2, dtype=np.float32)
    res_zero, _ = extract_spatial_evidence(pos_map, threshold=0.0)
    assert res_zero["threshold_used"] == 0.0
    assert res_zero["threshold_source"] == "decision_threshold"
    assert res_zero["exceed_area_ratio"] == 1.0
    zero_png = render_heatmap_overlay_png(pos_map, threshold=0.0)
    assert zero_png is not None

    # 1. Below-threshold map produces clean zero-cluster summary.
    calm = np.full((224, 224), 0.4, dtype=np.float32)
    res_calm, mask_calm = extract_spatial_evidence(calm, threshold=2.0)
    assert res_calm["status"] == "ok"
    assert res_calm["exceed_area_ratio"] == 0.0
    assert res_calm["top_clusters"] == []
    assert mask_calm is not None and not np.any(mask_calm)

    # 2. Elongated horizontal scratch in top-left vs compact blob in bottom-right.
    heat = np.full((224, 224), 0.5, dtype=np.float32)
    heat[20:24, 15:65] = 6.0  # elongated line in top-left
    heat[170:190, 170:190] = 4.5  # compact square in bottom-right
    roi = np.ones((224, 224), dtype=bool)
    roi[160:, 160:] = False  # bottom-right is outside ROI

    res, mask_56 = extract_spatial_evidence(
        heat,
        threshold=2.0,
        roi_mask=roi,
        layer_scores={"shallow_score": 5.4, "deep_score": 1.8},
        source_kind="local_visual",
        provenance="upstream",
    )
    assert res["status"] == "ok"
    assert mask_56 is not None and np.any(mask_56)
    assert res["exceed_area_ratio"] > 0.0
    assert res["peak_to_median_ratio"] > 5.0
    assert res["layer_decomposition"] == {
        "status": "ok",
        "shallow_score": 5.4,
        "deep_score": 1.8,
        "shallow_to_deep_ratio": 3.0,
    }
    clusters = res["top_clusters"]
    # Note: extract_spatial_evidence masks out regions outside `roi_mask` from `supra_mask`.
    assert len(clusters) == 1
    assert clusters[0]["grid_cell"] == "top_left"
    assert clusters[0]["elongation"] > 4.0
    assert clusters[0]["in_roi"] is True

    # Without ROI mask, both clusters appear with distinct elongation.
    res_both, _ = extract_spatial_evidence(heat, threshold=2.0)
    by_cell = {c["grid_cell"]: c for c in res_both["top_clusters"]}
    assert by_cell["top_left"]["elongation"] > 4.0
    assert by_cell["bottom_right"]["elongation"] < 1.5

    # 2b. Thin 1x100 scratch on 320x240 map retains non-empty mask_56 across 3 frames (`active_mask_streak == 3`).
    thin_map = np.full((240, 320), 0.1, dtype=np.float32)
    thin_map[80:81, 40:140] = 5.0
    thin_ev, thin_mask_56 = extract_spatial_evidence(thin_map, threshold=2.0)
    assert len(thin_ev["top_clusters"]) == 1
    assert thin_mask_56 is not None and np.any(thin_mask_56)
    thin_tracker = SpatialIoUTracker(window=5)
    for _ in range(3):
        cf = thin_tracker.observe(thin_mask_56, valid=True)
    assert cf["active_mask_streak"] == 3
    assert cf["persistence_clue"] == "fixed_position_candidate"

    # 3. Edge halo detection on strong contour vs interior smooth region.
    ref_img = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.rectangle(ref_img, (160, 120), (480, 360), (240, 240, 240), thickness=-1)
    halo_map = np.full((224, 224), 0.2, dtype=np.float32)
    # Map rectangle top border y=120/480*224 = 56
    halo_map[54:58, 60:160] = 5.0
    halo_ev, _ = extract_spatial_evidence(
        halo_map,
        threshold=2.0,
        reference_gray=ref_img,
    )
    assert halo_ev["edge_halo_ratio"] is not None
    assert halo_ev["edge_halo_ratio"] >= 0.60


def test_heatmap_png_rendering_and_pose_unwarp():
    heat = np.full((224, 224), 0.3, dtype=np.float32)
    heat[90:130, 100:140] = 4.2
    alignment = {
        "status": "passed",
        "angle_deg": 3.5,
        "shift_x": 10.0,
        "shift_y": -6.0,
        "scale": 1.01,
        "inliers": 42,
        "error": "",
    }
    png_bytes = render_heatmap_overlay_png(
        heat,
        threshold=2.0,
        alignment=alignment,
    )
    assert png_bytes is not None
    verify_png_bytes(png_bytes)
    decoded = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded is not None
    assert decoded.shape == (480, 640, 4)
    assert int(decoded[0, 0, 3]) == 0
    assert int(decoded[:, :, 3].max()) > 120


def test_spatial_iou_tracker_constant_memory_streak_reset_and_rollback():
    tracker = SpatialIoUTracker(window=5)
    static_mask = np.zeros((56, 56), dtype=bool)
    static_mask[10:20, 10:20] = True

    p1 = tracker.observe(static_mask, valid=True)
    assert p1["persistence_clue"] == "insufficient_history"
    p2 = tracker.observe(static_mask, valid=True)
    p3 = tracker.observe(static_mask, valid=True)
    assert p2["spatial_iou"] == 1.0
    assert p3["spatial_iou"] == 1.0
    assert p3["active_mask_streak"] == 3
    assert p3["persistence_clue"] == "fixed_position_candidate"

    saved = tracker.snapshot_state()
    shifted_mask = np.zeros((56, 56), dtype=bool)
    shifted_mask[38:48, 38:48] = True
    p_shift = tracker.observe(shifted_mask, valid=True)
    assert p_shift["spatial_iou"] == 0.0
    assert p_shift["persistence_clue"] == "moving_or_transient"

    # Rollback restores exact pre-failure tracker state.
    tracker.restore_state(saved)
    p_restored = tracker.observe(static_mask, valid=True)
    assert p_restored["active_mask_streak"] == 4
    assert p_restored["persistence_clue"] == "fixed_position_candidate"

    # Failed/invalid frame breaks consecutive streak; full reset clears history.
    p_inv = tracker.observe(None, valid=False)
    assert p_inv["status"] == "unavailable"
    after_gap = tracker.observe(static_mask, valid=True)
    assert after_gap["active_mask_streak"] == 1
    assert after_gap["consecutive_valid_frames"] == 1


def test_spatial_model_tap_is_100_percent_score_preserving(tmp_path, monkeypatch):
    root = tmp_path / "padim-asset"
    root.mkdir()
    weights = root / "weights.pth"
    weights.write_bytes(b"padim-weights-fixture")
    weight_sha = file_digest(weights)
    monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight_sha)

    class DeterministicFeatures:
        channel_indices = np.linspace(0, 447, num=100, dtype=np.int64)

        def __call__(self, images):
            out = []
            for img in images:
                small = cv2.resize(img, (56, 56)).astype(np.float32) / 255.0
                base = np.repeat(small[:, :, :1], 100, axis=2)
                out.append(base)
            return np.stack(out, axis=0)

    feat = DeterministicFeatures()
    rng = np.random.default_rng(11)
    ref = np.full((480, 640, 3), 120, dtype=np.uint8)
    cv2.imwrite(str(root / "reference.png"), ref)
    normals = []
    for _ in range(10):
        noisy = np.clip(ref.astype(np.int16) + rng.integers(-6, 7, size=ref.shape), 0, 255).astype(np.uint8)
        normals.append(feat([noisy])[0] + rng.normal(0, 0.02, size=(56, 56, 100)).astype(np.float32))
    padim = PaDiM()
    padim.fit(np.stack(normals, axis=0))
    padim.save(root / "statistics.npz")

    recipe = {
        "schema_version": 1,
        "method": "padim-resnet18-v1",
        "method_sha256": method_digest(),
        "weights_sha256": weight_sha,
        "statistics_sha256": file_digest(root / "statistics.npz"),
        "reference_sha256": file_digest(root / "reference.png"),
        "experiment_sha256": "a" * 64,
        "mode": "raw",
        "decision_threshold": 5.0,
        "dataset_id": "b" * 64,
        "fit_ids": [f"fit-{i}" for i in range(10)],
        "calibration_ids": [f"cal-{i}" for i in range(20)],
    }
    write_json(root / "recipe.json", recipe)

    det_plain = VisionModel(root, features=DeterministicFeatures())
    det_tapped = SpatialModelTap(VisionModel(root, features=DeterministicFeatures()), root=root)

    test_frame = ref.copy()
    cv2.rectangle(test_frame, (180, 140), (280, 240), (250, 250, 250), thickness=-1)
    pred_plain = det_plain.predict(test_frame)
    pred_tapped, spatial = det_tapped.predict_with_spatial(test_frame)

    assert pred_tapped == pred_plain
    assert spatial is not None
    assert spatial["spatial_evidence"]["status"] == "ok"
    # Blank frozen reference.png has no edges, so raw-mode edge_halo_ratio must NOT treat the new defect's own border as reference halo!
    assert spatial["spatial_evidence"]["edge_halo_ratio"] == 0.0
    assert spatial["spatial_evidence"]["layer_decomposition"]["shallow_score"] is not None
    assert spatial["spatial_evidence"]["layer_decomposition"]["deep_score"] is not None
    verify_png_bytes(spatial["heatmap_png"])


def test_incident_externalizes_heatmap_attachment_and_rolls_back_tracker_on_db_error(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "spatial_incident.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.9}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        state = client.get("/api/state").json()
        assert state["latest"]["spatial_evidence"]["status"] == "ok"

        inc = client.post("/api/capture", json={"action": "bookmark"}).json()
        bundle = client.get(f"/api/sessions/{state['session']}/incidents/{inc['id']}").json()
        images = bundle["event"]["payload"]["images"]
        assert isinstance(images.get("heatmap"), str) and len(images["heatmap"]) > 100
        raw_heatmap = base64.b64decode(images["heatmap"])
        verify_png_bytes(raw_heatmap)
        assert (
            bundle["event"]["payload"]["snapshot"]["spatial_evidence"]["status"]
            == "ok"
        )

        # Verify DB failure rolls back SpatialIoUTracker state alongside AlertTracker.
        station = client.app.state.station
        before_tracker = station.monitor.spatial_tracker.snapshot_state()

        def fail_append(*_a, **_kw):
            raise OSError("simulated disk write failure")

        monkeypatch.setattr(station.monitor.store, "append_many", fail_append)
        resp = client.post("/api/capture", json={"action": "sample"})
        assert resp.status_code in (409, 503)
        after_tracker = station.monitor.spatial_tracker.snapshot_state()
        # Failed frame write must never advance consecutive streak; it resets streak to (0, 0).
        assert after_tracker[1:] == (0, 0)
