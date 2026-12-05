"""Wave 6 Slices 31–32 tests: DensePatchMemory runtime asset, immutable adaptation & rollback."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
import hashlib
from pathlib import Path
from fastapi.testclient import TestClient
import cv2
import numpy as np
import pytest

from src.api.app import create_app
from src.datasets import digest, file_digest
from src.inspection.catalog import VisionCatalog
from src.inspection.methods import DensePatchMemory, load_patch_memory
from src.inspection.patch_memory_visual import (
    PATCH_MEMORY_CORE_FILES,
    SOFTWARE_PACKAGES,
    AdaptationConflictError,
    AdaptationQualificationError,
    DensePatchVisionModel,
    apply_memory_adaptation,
    check_patch_memory_dependencies,
    export_patch_memory_asset,
    preview_memory_adaptation,
    validated_patch_memory_asset,
)
from src.inspection.transfer import build_bundle, unpack_bundle


class FastPatchFeatures:
    """Deterministic lightweight 56x56x100 feature map matching ResNet18 100-channel contract."""

    channels = np.linspace(0, 447, num=100, dtype=np.int64)

    def __call__(self, images):
        outputs = []
        for image in images:
            resized = cv2.resize(image, (56, 56), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
            gx = cv2.Sobel(resized, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(resized, cv2.CV_32F, 0, 1, ksize=3)
            base = np.concatenate([resized, gx, gy], axis=2)  # 9 channels
            reps = (100 // 9) + 1
            emb = np.tile(base, (1, 1, reps))[:, :, :100].astype(np.float32)
            outputs.append(emb)
        return np.stack(outputs, axis=0)


def _fixture_software() -> dict[str, str]:
    result: dict[str, str] = {}
    for pkg in SOFTWARE_PACKAGES:
        try:
            result[pkg] = version(pkg)
        except PackageNotFoundError:
            result[pkg] = "fixture-1.0"
    return result


def _build_fixture_patch_memory_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    bank_target_size: int | None = None,
) -> tuple[Path, str, FastPatchFeatures]:
    feat = FastPatchFeatures()
    weights = tmp_path / "fake_weights.pth"
    weights.write_bytes(b"spark-dense-patch-weights-fixture")
    weight_sha = file_digest(weights)
    monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight_sha)

    rng = np.random.default_rng(42)
    ref = np.full((480, 640, 3), 120, dtype=np.uint8)
    cv2.rectangle(ref, (120, 90), (520, 390), (180, 175, 165), thickness=4)
    normals = []
    for _ in range(12):
        noisy = np.clip(ref.astype(np.int16) + rng.integers(-4, 5, size=ref.shape), 0, 255).astype(np.uint8)
        normals.append(feat([noisy])[0])

    memory = DensePatchMemory()
    memory.fit(np.stack(normals, axis=0))
    if bank_target_size is not None:
        reps = (bank_target_size // len(memory.bank)) + 1
        memory.bank = np.tile(memory.bank, (reps, 1))[:bank_target_size].astype(np.float32)

    asset_dir = tmp_path / "dense-memory-source"
    export_patch_memory_asset(
        destination=asset_dir,
        memory=memory,
        reference_bgr=ref,
        weights_path=weights,
        mode="raw",
        decision_threshold=2.5,
        software=_fixture_software(),
    )
    return asset_dir, weight_sha, feat


def test_dense_patch_memory_asset_validation_catalog_and_transfer(tmp_path, monkeypatch):
    assert "src/inspection/patch_memory_visual.py" in PATCH_MEMORY_CORE_FILES
    asset_dir, _, feat = _build_fixture_patch_memory_dir(tmp_path, monkeypatch)
    checked_root, recipe = validated_patch_memory_asset(asset_dir)
    assert checked_root == asset_dir.resolve()
    assert recipe["method"] == "dense-patch-memory-v1"
    assert recipe["schema_version"] == 3

    detector = DensePatchVisionModel(asset_dir, features=feat)
    normal_frame = cv2.imread(str(asset_dir / "reference.png"))
    pred_ok = detector.predict(normal_frame)
    spatial_ok = detector.pop_last_spatial(normal_frame, pred_ok)
    assert pred_ok["status"] == "ok"
    assert pred_ok["is_ng"] is False
    assert spatial_ok is not None
    assert spatial_ok["spatial_evidence"]["source_kind"] == "local_visual"

    anomaly_frame = normal_frame.copy()
    cv2.rectangle(anomaly_frame, (240, 180), (340, 260), (255, 255, 255), thickness=-1)
    pred_ng = detector.predict(anomaly_frame)
    assert pred_ng["status"] == "ok"
    assert pred_ng["anomaly_score"] > pred_ok["anomaly_score"]
    assert pred_ng["is_ng"] is True

    # Catalog registration + Fleet transfer bundle round-trip.
    catalog = VisionCatalog(tmp_path / "catalog.db")
    reg = catalog.register(asset_dir, "PCB Dense Memory v1")
    assert reg["id"] == digest(recipe)
    assert reg["method"] == "dense-patch-memory-v1"

    bundle_zip = tmp_path / "transfer.zip"
    assert build_bundle(catalog.asset_path(reg["id"]), bundle_zip) == reg["id"]
    unpacked = tmp_path / "unpacked"
    assert unpack_bundle(bundle_zip, unpacked) == reg["id"]

    # Tampered memory bank is rejected.
    (unpacked / "memory_bank.npz").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="摘要"):
        validated_patch_memory_asset(unpacked)

    # Software dependency version mismatch is rejected!
    mismatched_recipe = {**recipe, "software": {**recipe["software"], "numpy": "0.0.0-mismatch"}}
    with pytest.raises(ValueError, match="依赖版本不匹配"):
        check_patch_memory_dependencies(mismatched_recipe)

    # Non-100 channel bank is rejected when `features=None` (production ResNet18 path)!
    bad_dim_mem = DensePatchMemory()
    bad_dim_mem.bank = np.zeros((16, 24), dtype=np.float32)
    bad_dim_mem.center = np.zeros((24,), dtype=np.float32)
    bad_dim_mem.scale = np.ones((24,), dtype=np.float32)
    bad_dim_dir = tmp_path / "bad-dim-asset"
    export_patch_memory_asset(
        destination=bad_dim_dir,
        memory=bad_dim_mem,
        reference_bgr=normal_frame,
        weights_path=asset_dir / "weights.pth",
        mode="raw",
        decision_threshold=2.5,
        software=_fixture_software(),
    )
    monkeypatch.setattr("src.inspection.patch_memory_visual.check_patch_memory_dependencies", lambda _r: None)
    with pytest.raises(ValueError, match="100 维"):
        DensePatchVisionModel(bad_dim_dir, features=None)


def test_controlled_false_call_adaptation_immutability_4096_cap_and_rollback(tmp_path, monkeypatch):
    # Start parent bank near ceiling (4090 / 4096) to verify bounded bank cap <= 4096 & <= 2 MiB!
    asset_dir, _, feat = _build_fixture_patch_memory_dir(
        tmp_path, monkeypatch, bank_target_size=4090
    )
    monkeypatch.setattr(
        "src.inspection.patch_memory_visual.ResNetFeatures",
        lambda *_a, **_kw: feat,
    )
    monkeypatch.setattr(
        "src.inspection.patch_memory_visual.check_patch_memory_dependencies",
        lambda _r: None,
    )

    db_path = tmp_path / "adapt_station.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        imported = client.post(
            "/api/vision/models/import",
            json={"path": str(asset_dir), "name": "PCB4 初始稠密记忆库"},
        )
        assert imported.status_code == 200, imported.text
        parent_id = imported.json()["id"]

        station = client.app.state.station
        parent_dir = station.vision_catalog.asset_path(parent_id)
        parent_bytes_before = {
            p.name: p.read_bytes() for p in sorted(parent_dir.iterdir()) if p.is_file()
        }

        # Create an incident in current session with bright localized glare (benign false alarm).
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.9}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session = client.get("/api/state").json()["session"]
        inc_id = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        bundle0 = client.get(f"/api/sessions/{session}/incidents/{inc_id}").json()
        img_sha = bundle0["current_image_sha256"]

        # 1. Rejects adaptation when incident is confirmed defect (product_verdict='ng')!
        client.post(
            f"/api/sessions/{session}/incidents/{inc_id}/assessment",
            json={
                "outcome": "confirmed_change",
                "note": "真实表面缺陷，严禁写入正常记忆库",
                "product_verdict": "ng",
                "drift_verdict": "no_drift",
            },
        )
        aid_ng = client.get(f"/api/sessions/{session}/incidents/{inc_id}").json()["assessments"][-1]["id"]
        bad_prev = client.post(
            f"/api/vision/models/{parent_id}/adapt-preview",
            json={
                "session": session,
                "incident_id": inc_id,
                "assessment_id": aid_ng,
                "image_sha256": img_sha,
                "max_new_patches": 24,
            },
        )
        assert bad_prev.status_code == 422

        # 2. Record benign false_alarm + product_verdict='ok'.
        client.post(
            f"/api/sessions/{session}/incidents/{inc_id}/assessment",
            json={
                "outcome": "false_alarm",
                "note": "新批次拉丝铝基板正常局部反光，人工显微镜复核确认产品良品",
                "product_verdict": "ok",
                "drift_verdict": "no_drift",
            },
        )
        aid_ok = client.get(f"/api/sessions/{session}/incidents/{inc_id}").json()["assessments"][-1]["id"]

        # Stale assessment_id returns 409.
        assert (
            client.post(
                f"/api/vision/models/{parent_id}/adapt-preview",
                json={
                    "session": session,
                    "incident_id": inc_id,
                    "assessment_id": aid_ng,
                    "image_sha256": img_sha,
                },
            ).status_code
            == 409
        )

        # Valid preview reduces anomaly score without mutating catalog!
        prev_resp = client.post(
            f"/api/vision/models/{parent_id}/adapt-preview",
            json={
                "session": session,
                "incident_id": inc_id,
                "assessment_id": aid_ok,
                "image_sha256": img_sha,
                "max_new_patches": 24,
            },
        )
        assert prev_resp.status_code == 200, prev_resp.text
        preview = prev_resp.json()
        assert preview["score_after"] < preview["score_before"]
        assert preview["bank_size_before"] == 4090
        assert preview["bank_size_after"] == 4096
        assert len(client.get("/api/vision/models").json()["assets"]) == 1

        # Tampered preview_token returns 409.
        assert (
            client.post(
                f"/api/vision/models/{parent_id}/adapt-apply",
                json={
                    "name": "PCB4 消误报候选 v2",
                    "session": session,
                    "incident_id": inc_id,
                    "assessment_id": aid_ok,
                    "image_sha256": img_sha,
                    "preview_token": "0" * 64,
                    "max_new_patches": 24,
                },
            ).status_code
            == 409
        )

        # Simulate concurrent assessment change between _compute_adaptation_plan and begin_maintenance!
        import src.inspection.patch_memory_visual as pmv_mod

        real_plan = pmv_mod._compute_adaptation_plan
        injected_race = {"done": False}

        def plan_with_concurrent_retraction(*a, **kw):
            res = real_plan(*a, **kw)
            if not injected_race["done"]:
                injected_race["done"] = True
                station.monitor.record_incident_assessment(
                    session,
                    inc_id,
                    "confirmed_change",
                    "并发复检推翻为真实缺陷 NG",
                    product_verdict="ng",
                    drift_verdict="no_drift",
                )
            return res

        monkeypatch.setattr(pmv_mod, "_compute_adaptation_plan", plan_with_concurrent_retraction)
        raced_resp = client.post(
            f"/api/vision/models/{parent_id}/adapt-apply",
            json={
                "name": "PCB4 并发竞态拦截验证",
                "session": session,
                "incident_id": inc_id,
                "assessment_id": aid_ok,
                "image_sha256": img_sha,
                "preview_token": preview["preview_token"],
                "max_new_patches": 24,
            },
        )
        assert raced_resp.status_code == 409
        assert len(client.get("/api/vision/models").json()["assets"]) == 1
        monkeypatch.setattr(pmv_mod, "_compute_adaptation_plan", real_plan)

        # Re-affirm benign false_alarm + ok and generate fresh preview token.
        client.post(
            f"/api/sessions/{session}/incidents/{inc_id}/assessment",
            json={
                "outcome": "false_alarm",
                "note": "再次确认为良性反光",
                "product_verdict": "ok",
                "drift_verdict": "no_drift",
            },
        )
        aid_ok = client.get(f"/api/sessions/{session}/incidents/{inc_id}").json()["assessments"][-1]["id"]
        preview = client.post(
            f"/api/vision/models/{parent_id}/adapt-preview",
            json={
                "session": session,
                "incident_id": inc_id,
                "assessment_id": aid_ok,
                "image_sha256": img_sha,
                "max_new_patches": 24,
            },
        ).json()

        # Apply registers a brand-new immutable version with parent_model_id!
        apply_resp = client.post(
            f"/api/vision/models/{parent_id}/adapt-apply",
            json={
                "name": "PCB4 消误报候选 v2",
                "session": session,
                "incident_id": inc_id,
                "assessment_id": aid_ok,
                "image_sha256": img_sha,
                "preview_token": preview["preview_token"],
                "max_new_patches": 24,
                "note": "消除拉丝反光误报",
            },
        )
        assert apply_resp.status_code == 200, apply_resp.text
        applied = apply_resp.json()
        new_id = applied["asset"]["id"]
        assert new_id != parent_id
        assert applied["asset"]["parent_model_id"] == parent_id
        assert applied["rollback_target_model_id"] == parent_id

        # Parent asset directory is 100% byte-identical!
        parent_bytes_after = {
            p.name: p.read_bytes() for p in sorted(parent_dir.iterdir()) if p.is_file()
        }
        assert parent_bytes_after == parent_bytes_before

        # New asset passes full NPZ <= 2 MiB & <= 4096 verification and records audit event.
        new_dir = station.vision_catalog.asset_path(new_id)
        loaded_mem = load_patch_memory(new_dir / "memory_bank.npz", dense=True)
        assert len(loaded_mem.bank) == 4096
        adapted_events = station.monitor.store.all_events(session, kind="vision_memory_adapted")
        assert len(adapted_events) == 1
        assert adapted_events[0]["payload"]["new_model_id"] == new_id

        # One-click rollback switches runtime back to parent_model_id!
        class StubRuntime:
            def __init__(self, root, timeout):
                self.id = digest(validated_patch_memory_asset(root)[1])
                self.producer = {
                    "name": "DensePatchMemory ResNet18",
                    "version": self.id,
                    "provenance": "upstream",
                    "score_semantics": "anomaly_score",
                    "decision_threshold": 2.5,
                }
                self.timeout = timeout

            def state(self):
                return {
                    "status": "ready",
                    "model_id": self.id,
                    "pending": False,
                    "error": "",
                    "timeout_seconds": self.timeout,
                }

            def close(self):
                pass

        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", StubRuntime)
        assert (
            client.post(
                "/api/vision/connect",
                json={"model_id": new_id, "timeout_seconds": 2.0},
            ).status_code
            == 200
        )
        assert client.get("/api/state").json()["vision_runtime"]["model_id"] == new_id

        rb = client.post(
            f"/api/vision/models/{new_id}/rollback",
            json={"timeout_seconds": 2.0},
        )
        assert rb.status_code == 200, rb.text
        assert rb.json()["active_model_id"] == parent_id
        assert client.get("/api/state").json()["vision_runtime"]["model_id"] == parent_id
