"""Wave 7 Slices 33 & 34: geometric ROI crop (`rect`/`polygon`) and `stratified-shrinkage-padim-v1`."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import zipfile

import cv2
import numpy as np
import pytest

from src.acquisition import write_json
from src.datasets import digest, file_digest
from src.inspection import advanced_visual, registry, results, vision_model
from src.inspection.catalog import VisionCatalog
from src.inspection.spatial_evidence import SpatialModelTap
from src.inspection.transfer import build_bundle, unpack_bundle


def _textured_pcb_frame(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    canvas = np.full((480, 640, 3), 42, dtype=np.uint8)
    cv2.rectangle(canvas, (70, 60), (570, 420), (55, 118, 65), thickness=-1)
    # Rich deterministicfiducial corners & IC packages across the board so ORB PoseAligner has >100 inliers
    for gx in range(90, 550, 48):
        for gy in range(80, 400, 44):
            w_box = 14 + ((gx * 7 + gy * 3) % 12)
            h_box = 10 + ((gx * 5 + gy * 11) % 10)
            color = (
                int(120 + ((gx * 13 + gy) % 110)),
                int(140 + ((gx + gy * 17) % 100)),
                int(90 + ((gx * 3 + gy * 5) % 120)),
            )
            cv2.rectangle(canvas, (gx, gy), (gx + w_box, gy + h_box), color, thickness=-1)
            cv2.circle(canvas, (gx + 4, gy + 4), 2, (25, 25, 25), thickness=-1)
    noise = rng.integers(-2, 3, size=canvas.shape, dtype=np.int16)
    return np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)


class _DeterministicPatchFeatures:
    """Fast CPU-only 100-channel spatial extractor on `(56, 56)` preserving local pixel detail."""

    def __init__(self) -> None:
        self.channels = advanced_visual.stratified_channel_indices()

    def __call__(self, frames: list[np.ndarray]) -> np.ndarray:
        out: list[np.ndarray] = []
        for frame in frames:
            resized = cv2.resize(frame, (56, 56), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
            gray = cv2.cvtColor((resized * 255).astype(np.uint8), cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
            gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
            lap = cv2.Laplacian(gray, cv2.CV_32F, ksize=3)
            base6 = np.dstack([resized, gx, gy, lap])  # (56, 56, 6)
            reps = [base6[:, :, i % 6] * (1.0 + 0.02 * (i // 6)) for i in range(100)]
            out.append(np.stack(reps, axis=-1).astype(np.float32))
        return np.stack(out, axis=0)


def _setup_weights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    weights = tmp_path / "weights.pth"
    weights.write_bytes(b"controlled-resnet18-weights-wave7")
    monkeypatch.setattr(vision_model, "WEIGHTS_SHA256", file_digest(weights))
    return weights


def test_stratified_channel_indices_cover_all_three_layers_deterministically():
    idx = advanced_visual.stratified_channel_indices()
    assert idx.shape == (100,)
    assert len(set(idx.tolist())) == 100
    assert int(np.sum(idx < 64)) == 24
    assert int(np.sum((idx >= 64) & (idx < 192))) == 36
    assert int(np.sum(idx >= 192)) == 40
    assert np.array_equal(idx, advanced_visual.stratified_channel_indices())


def test_geometric_roi_validation_rejects_out_of_bounds_tiny_and_degenerate_shapes():
    rect = advanced_visual.GeometricRoiSpec(kind="rect", rect=(200, 140, 160, 120))
    assert rect.bounding_box() == (200, 140, 160, 120)
    assert rect.crop_mask_224().all()

    poly = advanced_visual.GeometricRoiSpec(
        kind="polygon",
        polygon=[(220, 150), (360, 150), (380, 270), (200, 270)],
    )
    assert poly.bounding_box() == (200, 150, 180, 120)
    mask_224 = poly.crop_mask_224()
    assert mask_224.shape == (224, 224) and mask_224.any() and not mask_224.all()

    for bad in [
        {"kind": "rect", "rect": (-1, 10, 64, 64)},
        {"kind": "rect", "rect": (600, 10, 64, 64)},
        {"kind": "rect", "rect": (10, 10, 24, 64)},
        {"kind": "rect", "rect": (10, 10, 64, 64), "polygon": [(0, 0), (64, 0), (64, 64)]},
        {"kind": "polygon", "polygon": [(10, 10), (20, 10), (20, 20)]},  # bbox < 32x32
        {"kind": "polygon", "polygon": [(10, 10), (100, 10), (101, 11)]},  # collinear / tiny area
    ]:
        with pytest.raises(ValueError):
            advanced_visual.GeometricRoiSpec.model_validate(bad)


def test_roi_crop_preserves_tiny_defect_and_projects_coordinates_back_to_640x480(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    weights = _setup_weights(tmp_path, monkeypatch)
    features = _DeterministicPatchFeatures()
    normal_frames = [_textured_pcb_frame(seed=i) for i in range(10)]
    calib_frames = [_textured_pcb_frame(seed=100 + i) for i in range(4)]

    # Place a small defect inside bottom-right solder pad region (420..520, 280..380)
    roi_spec = {"kind": "rect", "rect": (400, 260, 140, 130)}
    asset_dir = tmp_path / "stratified_roi_asset"
    recipe = advanced_visual.fit_and_export_stratified_visual_asset(
        normal_frames,
        calib_frames,
        weights,
        asset_dir,
        mode="roi_crop",
        geometric_roi=roi_spec,
        illumination_norm="roi_luma",
        feature_norm="l2",
        shrinkage_mode="auto",
        aggregation="p995",
        features=features,
        software_override={pkg: "test-1.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
    )
    assert recipe["schema_version"] == 4
    assert recipe["method"] == "stratified-shrinkage-padim-v1"
    assert recipe["mode"] == "roi_crop"

    model = registry.load_visual_asset(asset_dir, features)
    tap = SpatialModelTap(model, root=asset_dir)

    clean_pred, clean_sp = tap.predict_with_spatial(_textured_pcb_frame(seed=205))
    assert clean_pred["status"] == "ok"
    assert clean_sp["spatial_evidence"]["status"] == "ok"

    defective = _textured_pcb_frame(seed=206)
    cv2.rectangle(defective, (455, 315), (475, 335), (250, 250, 250), thickness=-1)
    ng_pred, ng_sp = tap.predict_with_spatial(defective)
    assert ng_pred["status"] == "ok"
    assert ng_pred["anomaly_score"] > clean_pred["anomaly_score"] * 2.0
    assert ng_pred["is_ng"] is True
    assert ng_pred["detected"] is True
    assert ng_pred["confidence"] is None
    assert "decision" not in ng_pred

    # Validate v2 ResultPackage wire compatibility (exact check used by VisionRuntime.poll)
    pkg = results.ResultPackage.model_validate(
        {
            "schema_version": 2,
            "dataset_id": "0" * 64,
            "producer": model.producer,
            "results": [
                {"sample_id": "s-clean", "image_sha256": "a" * 64, **clean_pred},
                {"sample_id": "s-ng", "image_sha256": "b" * 64, **ng_pred},
            ],
        }
    )
    assert len(pkg.results) == 2

    ev = ng_sp["spatial_evidence"]
    assert ev["status"] == "ok"
    assert ev["layer_decomposition"]["status"] == "ok"
    assert ev["layer_decomposition"]["shallow_score"] is not None
    assert ev["layer_decomposition"]["deep_score"] is not None
    assert len(ev["top_clusters"]) >= 1
    top_cluster = ev["top_clusters"][0]
    cx, cy = top_cluster["centroid_norm"]
    # Defect center is around (465/640=0.726, 325/480=0.677) in full 640x480 frame coordinates!
    assert 0.62 <= cx <= 0.84
    assert 0.56 <= cy <= 0.80
    assert top_cluster["in_roi"] is True

    heatmap = cv2.imdecode(np.frombuffer(ng_sp["heatmap_png"], dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    assert heatmap is not None and heatmap.shape == (480, 640, 4)
    # Pixels outside the geometric ROI (e.g. top-left 0..150, 0..150) stay transparent
    assert int(heatmap[:150, :150, 3].max()) == 0
    assert int(heatmap[260:390, 400:540, 3].max()) > 100


def test_polygon_aligned_roi_crop_threshold_zero_catalog_and_bundle_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    weights = _setup_weights(tmp_path, monkeypatch)
    features = _DeterministicPatchFeatures()
    normals = [_textured_pcb_frame(seed=10 + i) for i in range(8)]
    calibs = [_textured_pcb_frame(seed=30 + i) for i in range(3)]

    poly_spec = {
        "kind": "polygon",
        "polygon": [(180, 120), (460, 120), (480, 350), (160, 350)],
    }
    asset_dir = tmp_path / "poly_asset"
    recipe = advanced_visual.fit_and_export_stratified_visual_asset(
        normals,
        calibs,
        weights,
        asset_dir,
        mode="aligned_roi_crop",
        geometric_roi=poly_spec,
        illumination_norm="clahe_luma",
        shrinkage_mode="fixed",
        shrinkage_alpha=0.25,
        aggregation="topk_mean",
        topk_fraction=0.02,
        features=features,
        software_override={pkg: "test-1.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
    )

    # Verify decision_threshold == 0.0 is valid (`>= 0.0`)
    zero_dir = tmp_path / "zero_thr_asset"
    zero_dir.mkdir()
    for name in registry.visual_asset_files(recipe):
        if name != "recipe.json":
            (zero_dir / name).write_bytes((asset_dir / name).read_bytes())
    zero_recipe = {**deepcopy(recipe), "decision_threshold": 0.0}
    write_json(zero_dir / "recipe.json", zero_recipe)
    zero_model = registry.load_visual_asset(zero_dir, features)
    assert zero_model.producer["decision_threshold"] == 0.0
    res = zero_model.predict(_textured_pcb_frame(seed=55))
    assert res["status"] == "ok" and res["is_ng"] is (res["anomaly_score"] > 0.0)

    # Reject overlapping train and calibration frames (or overlapping sample IDs)
    with pytest.raises(ValueError, match="相同图像|隔离"):
        advanced_visual.fit_and_export_stratified_visual_asset(
            normals,
            normals[:2],
            weights,
            tmp_path / "leaked_calib",
            mode="raw",
            features=features,
            software_override={pkg: "test-1.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
        )
    with pytest.raises(ValueError, match="根样本身份重叠"):
        advanced_visual.fit_and_export_stratified_visual_asset(
            normals,
            calibs,
            weights,
            tmp_path / "leaked_ids",
            mode="raw",
            train_sample_ids=[f"id-{i}" for i in range(len(normals))],
            calibration_sample_ids=["id-0", "cal-1", "cal-2"],
            features=features,
            software_override={pkg: "test-1.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
        )

    # Register in VisionCatalog and verify transfer ZIP round-trip
    catalog = VisionCatalog(tmp_path / "station.db")
    reg_entry = catalog.register(asset_dir, "PCB 多边形裁剪分层配方")
    assert reg_entry["method"] == "stratified-shrinkage-padim-v1"
    assert reg_entry["mode"] == "aligned_roi_crop"

    bundle = tmp_path / "transfer.zip"
    assert build_bundle(catalog.asset_path(reg_entry["id"]), bundle) == digest(recipe)
    unpacked = tmp_path / "unpacked"
    assert unpack_bundle(bundle, unpacked) == digest(recipe)
    assert registry.checked_visual_asset(unpacked)[1] == recipe


def test_production_load_checks_software_versions_and_100_channel_statistics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    weights = _setup_weights(tmp_path, monkeypatch)
    features = _DeterministicPatchFeatures()
    normals = [_textured_pcb_frame(seed=i) for i in range(8)]
    calibs = [_textured_pcb_frame(seed=20 + i) for i in range(2)]
    asset_dir = tmp_path / "dep_check_asset"
    recipe = advanced_visual.fit_and_export_stratified_visual_asset(
        normals,
        calibs,
        weights,
        asset_dir,
        mode="raw",
        features=features,
        software_override={pkg: "99.99.99" for pkg in advanced_visual.SOFTWARE_PACKAGES},
    )
    # Without injected `features`, mismatched software versions MUST fail before loading backbone
    with pytest.raises(ValueError, match="依赖版本不匹配"):
        registry.load_visual_asset(asset_dir)

    # Matching software versions but non-100 channel statistics MUST fail when `features is None`
    bad_dir = tmp_path / "bad_ch_asset"
    bad_dir.mkdir()
    small = advanced_visual.ShrinkagePaDiM()
    small.fit_shrunk(np.ones((8, 4, 4, 8), dtype=np.float32) + np.random.default_rng(1).normal(0, 0.1, (8, 4, 4, 8)).astype(np.float32))
    small.save(bad_dir / "statistics.npz")
    (bad_dir / "weights.pth").write_bytes(weights.read_bytes())
    (bad_dir / "reference.png").write_bytes((asset_dir / "reference.png").read_bytes())
    monkeypatch.setattr(advanced_visual, "version", lambda pkg: "1.0.0")
    bad_recipe = {
        **deepcopy(recipe),
        "files": {
            "weights.pth": file_digest(bad_dir / "weights.pth"),
            "statistics.npz": file_digest(bad_dir / "statistics.npz"),
            "reference.png": file_digest(bad_dir / "reference.png"),
        },
        "software": {pkg: "1.0.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
    }
    write_json(bad_dir / "recipe.json", bad_recipe)
    with pytest.raises(ValueError, match="100 维"):
        registry.load_visual_asset(bad_dir)

    # Exporting onto an already-existing asset directory MUST raise `FileExistsError` without overwriting files!
    orig_recipe_bytes = (asset_dir / "recipe.json").read_bytes()
    orig_stats_bytes = (asset_dir / "statistics.npz").read_bytes()
    with pytest.raises(FileExistsError, match="已存在"):
        advanced_visual.fit_and_export_stratified_visual_asset(
            normals,
            calibs,
            weights,
            asset_dir,
            mode="raw",
            features=features,
            software_override={pkg: "1.0.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
        )
    assert (asset_dir / "recipe.json").read_bytes() == orig_recipe_bytes
    assert (asset_dir / "statistics.npz").read_bytes() == orig_stats_bytes
