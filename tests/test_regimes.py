"""Slice 24 regression suite: SQLite v4 multi-regime bundles, 4-stage safe activation, and restore."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
import uuid

from fastapi.testclient import TestClient
import pytest

from src.api.app import create_app
from src.datasets import digest
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft
from src.storage import restore_evidence
from src.workspace import backup_workspace, restore_workspace
from test_datasets import dataset_manifest
from test_model_assets import fixture_recipe


def _ctx(client: TestClient) -> dict:
    c = client.get("/api/state").json()["context"]
    return {
        "session": c["session"],
        "baseline_generation": c["baseline_generation"],
        "context_epoch": c["context_epoch"],
    }


def test_regime_creation_idempotency_historical_baseline_rejection_and_suggestions(
    tmp_path, dataset_manifest
):
    db_path = tmp_path / "prod.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        rid_a = str(uuid.uuid4())
        ctx = _ctx(client)

        # 1. Create regime from current calibrated baseline -> 201, idempotent on exact retry, 409 on conflict.
        cmd_a = {
            "regime_id": rid_a,
            "metadata": {
                "recipe_code": "PCB-A100",
                "name": "A100 标准环光",
                "description": "首版标定参考",
            },
            "reference_source": {"kind": "current_baseline"},
            "expected_context": ctx,
        }
        created = client.post("/api/regimes", json=cmd_a)
        assert created.status_code == 201, created.text
        assert created.json()["created"] is True
        v1_id = created.json()["versions"][0]["version_id"]

        idem = client.post("/api/regimes", json=cmd_a)
        assert idem.status_code == 201, idem.text
        assert idem.json()["created"] is False
        assert idem.json()["versions"][0]["version_id"] == v1_id

        conflict = client.post(
            "/api/regimes",
            json={
                **cmd_a,
                "metadata": {**cmd_a["metadata"], "recipe_code": "PCB-DIFF"},
            },
        )
        assert conflict.status_code == 409

        # 2. Create second regime from published dataset baseline partition + append v2 to first regime.
        imported = client.post("/api/datasets/import", json={"path": str(dataset_manifest)})
        assert imported.status_code == 200, imported.text
        dataset_id = imported.json()["id"]

        rid_b = str(uuid.uuid4())
        created_b = client.post(
            "/api/regimes",
            json={
                "regime_id": rid_b,
                "metadata": {"recipe_code": "PCB-B200", "name": "B200 数据集基线"},
                "reference_source": {"kind": "published_dataset", "dataset_id": dataset_id},
            },
        )
        assert created_b.status_code == 201, created_b.text

        v2 = client.post(
            f"/api/regimes/{rid_a}/versions",
            json={
                "metadata": {"recipe_code": "PCB-A100-V2", "name": "A100 修订版"},
                "reference_source": {"kind": "published_dataset", "dataset_id": dataset_id},
            },
        )
        assert v2.status_code == 200, v2.text
        assert v2.json()["created"] is True
        assert len(v2.json()["version"]["version_id"]) == 64

        # 3. Simulate historical baseline without `calibrated_reference` -> cannot promote to regime!
        station = client.app.state.station
        with station.lock:
            station.monitor.calibrated_reference = None
        assert client.get("/api/state").json()["context"]["can_save_current_baseline"] is False
        no_ref = client.post(
            "/api/regimes",
            json={
                "regime_id": str(uuid.uuid4()),
                "metadata": {"recipe_code": "HIST-ONLY", "name": "无完整参考"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert no_ref.status_code == 409

        # 4. Deterministic best-match suggestions (no camera reads, <= 3 items).
        sug = client.get("/api/regime-suggestions")
        assert sug.status_code == 200
        assert sug.json()["status"] == "ok"
        assert 1 <= len(sug.json()["suggestions"]) <= 3


def test_four_stage_activation_nonblocking_token_races_resets_and_latches(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "switch.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        station = client.app.state.station
        rid = str(uuid.uuid4())
        created = client.post(
            "/api/regimes",
            json={
                "regime_id": rid,
                "metadata": {"recipe_code": "SWITCH-01", "name": "切换验证工况"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert created.status_code == 201
        version_id = created.json()["versions"][0]["version_id"]

        # 1. Slow Stage-2 preparation must NOT block GET /api/state, and competing activation gets 409.
        entered = threading.Event()
        release = threading.Event()
        orig_prepare = station.regimes.prepare_activation

        def slow_prepare(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return orig_prepare(*args, **kwargs)

        monkeypatch.setattr(station.regimes, "prepare_activation", slow_prepare)
        act_ctx = _ctx(client)
        with ThreadPoolExecutor(3) as pool:
            fut = pool.submit(
                client.post,
                f"/api/regimes/{rid}/activate",
                json={"version_id": version_id, "expected_context": act_ctx, "note": "并发预备测试"},
            )
            assert entered.wait(timeout=5)
            # State read completes immediately without waiting for slow_prepare!
            state_resp = pool.submit(client.get, "/api/state").result(timeout=2)
            assert state_resp.status_code == 200
            # Competing reservation rejected with 409 without stealing winner's token!
            competing = pool.submit(
                client.post,
                f"/api/regimes/{rid}/activate",
                json={"version_id": version_id, "expected_context": act_ctx, "note": "竞争请求"},
            ).result(timeout=2)
            assert competing.status_code == 409
            release.set()
            winner = fut.result(timeout=5)
        assert winner.status_code == 200, winner.text
        monkeypatch.setattr(station.regimes, "prepare_activation", orig_prepare)

        # Right after switch: no frames yet -> suggestions return insufficient_data!
        assert client.get("/api/regime-suggestions").json()["status"] == "insufficient_data"

        # 2. Stale token check: if context mutates during Stage 2, Stage 3 rejects and preserves state.
        def mutating_prepare(*args, **kwargs):
            res = orig_prepare(*args, **kwargs)
            with station.lock:
                station.monitor.context_epoch += 1
            return res

        monkeypatch.setattr(station.regimes, "prepare_activation", mutating_prepare)
        gen_before = station.monitor.baseline_generation
        stale = client.post(
            f"/api/regimes/{rid}/activate",
            json={"version_id": version_id, "expected_context": _ctx(client), "note": "过期token"},
        )
        assert stale.status_code == 409
        assert station.monitor.baseline_generation == gen_before
        monkeypatch.setattr(station.regimes, "prepare_activation", orig_prepare)

        # 3. Full state reset + active alert closure (`regime_changed`) + line-control disarm & stop-latch preservation!
        # First arm auto-stop, trigger drift frames to open an active alert & build streak, then activate regime.
        assert client.post(
            "/api/line-control/policy",
            json={"enabled": True, "consecutive_frames": 10, "rule_types": ["optical", "illumination", "mechanical", "product"]},
        ).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "light_fade", "intensity": 0.95}).status_code == 200
        for _ in range(14):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        assert client.post("/api/acquisition/preview").status_code == 200
        assert station.preview is not None
        assert station.monitor.alerts.active is True
        active_incident_id = station.monitor.alerts.episode["incident_id"]
        assert station.line_control.snapshot()["streak"] > 0

        # Also test that a DB failure in Stage 3 rolls back EVERYTHING cleanly:
        saved_ctx = _ctx(client)
        orig_connect = station.monitor.store.connect

        def failing_connect():
            raise sqlite3.OperationalError("simulated tx failure")

        monkeypatch.setattr(station.monitor.store, "connect", failing_connect)
        tx_fail = client.post(
            f"/api/regimes/{rid}/activate",
            json={"version_id": version_id, "expected_context": saved_ctx, "note": "事务失败回滚"},
        )
        assert tx_fail.status_code == 503
        monkeypatch.setattr(station.monitor.store, "connect", orig_connect)
        assert station.monitor.alerts.active is True
        assert station.line_control.snapshot()["policy"]["enabled"] is True
        assert station.line_control.snapshot()["streak"] > 0

        # Now manually stop the line to verify stopped latch is preserved across regime switch while streak & policy reset!
        assert client.post("/api/line-control/stop").status_code == 200
        assert station.line_control.snapshot()["state"] == "stopped"
        with station.line_control.lock:
            station.line_control.value["streak"] = 2
            station.line_control.value["policy"]["enabled"] = True

        switched = client.post(
            f"/api/regimes/{rid}/activate",
            json={"version_id": version_id, "expected_context": _ctx(client), "note": "换线并验证全量重置"},
        )
        assert switched.status_code == 200, switched.text
        st = client.get("/api/state").json()
        assert st["running"] is False
        assert st["latest"] is None
        assert st["history"] == []
        assert st["alert"]["active"] is False
        assert st["acquisition"]["preview"] is None
        assert len(station.monitor.detector.consistency_tracker.records) == 0
        lc = st["line_control"]
        assert lc["state"] == "stopped"  # Stop latch preserved!
        assert lc["streak"] == 0
        assert lc["policy"]["enabled"] is False  # Auto-stop disarmed on new regime!
        assert station.line_control.last_frame is None
        assert station.line_control.context is None

        # Verify `incident_closed` with `reason == 'regime_changed'` was durably recorded!
        bundle = client.get(f"/api/sessions/{st['session']}/incidents/{active_incident_id}").json()
        assert bundle["lifecycle"]["state"] == "closed"
        assert bundle["lifecycle"]["reason"] == "regime_changed"

    # 4. Restarting workstation keeps `recent_selection` as preference only, NOT `active_regime`!
    with TestClient(create_app(db_path, serve_frontend=False)) as client2:
        listing = client2.get("/api/regimes").json()
        assert listing["active_regime"] is None
        assert listing["recent_selection"]["regime_id"] == rid


def test_corrupted_second_reference_image_stats_mismatch_visual_binding_and_cleanup_error(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "integrity.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        station = client.app.state.station

        # 1. Second reference image (`references/0001.png`) corruption rejected on activation!
        rid_corrupt = str(uuid.uuid4())
        res = client.post(
            "/api/regimes",
            json={
                "regime_id": rid_corrupt,
                "metadata": {"recipe_code": "CORRUPT-IMG2", "name": "第二参考图篡改测试"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert res.status_code == 201
        vid_corrupt = res.json()["versions"][0]["version_id"]
        second_img = station.regimes.version_dir(vid_corrupt) / "references" / "0001.png"
        original_img_bytes = second_img.read_bytes()
        second_img.write_bytes(original_img_bytes[:-4] + b"\x00\x00\x00\x00")
        bad_act = client.post(
            f"/api/regimes/{rid_corrupt}/activate",
            json={"version_id": vid_corrupt, "expected_context": _ctx(client), "note": "损坏图激活"},
        )
        assert bad_act.status_code in (400, 503)
        second_img.write_bytes(original_img_bytes)

        # 2. Tampering frozen statistics inside both DB and disk manifest (with re-signed manifest_sha256!)
        # still fails because `verify_bundle` recomputes statistics via the frozen detector!
        rid_stats = str(uuid.uuid4())
        res_s = client.post(
            "/api/regimes",
            json={
                "regime_id": rid_stats,
                "metadata": {"recipe_code": "BAD-STATS", "name": "统计篡改测试"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert res_s.status_code == 201
        vid_stats = res_s.json()["versions"][0]["version_id"]
        vdir_s = station.regimes.version_dir(vid_stats)
        tampered_manifest = json.loads((vdir_s / "manifest.json").read_bytes())
        tampered_manifest["baseline_statistics"]["image_quality"]["brightness"] += 5.0
        new_sha = digest(tampered_manifest)
        new_bundle_sha = digest(
            {"manifest_sha256": new_sha, "files": tampered_manifest["reference_images"]}
        )
        new_vdir = station.regimes.version_dir(new_sha)
        shutil.copytree(vdir_s, new_vdir)
        (new_vdir / "manifest.json").write_text(json.dumps(tampered_manifest), encoding="utf-8")
        (new_vdir / "bundle.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "version_id": new_sha,
                    "regime_id": rid_stats,
                    "manifest_sha256": new_sha,
                    "bundle_sha256": new_bundle_sha,
                    "files": tampered_manifest["reference_images"],
                }
            ),
            encoding="utf-8",
        )
        with station.monitor.store.connect() as db:
            db.execute(
                "UPDATE regime_versions SET version_id=?, manifest_json=?, manifest_sha256=?, bundle_sha256=? "
                "WHERE version_id=?",
                (new_sha, json.dumps(tampered_manifest), new_sha, new_bundle_sha, vid_stats),
            )
        shutil.rmtree(vdir_s)
        stats_act = client.post(
            f"/api/regimes/{rid_stats}/activate",
            json={"version_id": new_sha, "expected_context": _ctx(client), "note": "篡改统计激活"},
        )
        assert stats_act.status_code == 400
        assert "统计" in stats_act.json()["detail"]

        # 3. Stage 4 post-commit old vision cleanup failure reports explicit message while new regime IS active!
        class BrokenOldVision:
            id = "f" * 64

            def state(self):
                return {"status": "ready", "pending": False, "error": ""}

            def close(self):
                raise RuntimeError("broken child process pipe")

        with station.lock:
            station.monitor.vision = BrokenOldVision()
        cleanup_res = client.post(
            f"/api/regimes/{rid_corrupt}/activate",
            json={"version_id": vid_corrupt, "expected_context": _ctx(client), "note": "旧资源清理失败测试"},
        )
        assert cleanup_res.status_code == 409
        assert "新工况已生效" in cleanup_res.json()["detail"]
        assert client.get("/api/state").json()["context"]["active_regime"]["version_id"] == vid_corrupt

        # 4. Registered visual binding & retirement check.
        recipe_dir, _, weight_sha = fixture_recipe(tmp_path)
        monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight_sha)
        imported_vis = client.post(
            "/api/vision/models/import",
            json={"path": str(recipe_dir), "name": "PaDiM Fixture"},
        )
        assert imported_vis.status_code == 200, imported_vis.text
        model_id = imported_vis.json()["id"]

        class StubVisionRuntime:
            def __init__(self, root: Path, timeout_seconds: float):
                self.id = model_id
                self.producer = {
                    "name": "padim-fixture",
                    "version": model_id,
                    "provenance": "upstream",
                    "score_semantics": "anomaly_score",
                    "decision_threshold": 0.5,
                }

            def infer(self, frame):
                from src.monitoring import DetectionRecord

                return DetectionRecord(
                    timestamp=time.time(),
                    detected=False,
                    confidence=None,
                    is_ng=False,
                    metadata={"producer": self.producer, "anomaly_score": 0.12},
                    status="ok",
                )

            def state(self):
                return {"status": "ready", "model_id": self.id, "pending": False, "error": ""}

            def close(self):
                pass

        import src.inspection.runtime as vis_rt

        monkeypatch.setattr(vis_rt, "VisionRuntime", StubVisionRuntime)
        assert (
            client.post("/api/vision/connect", json={"model_id": model_id, "timeout_seconds": 2.0}).status_code
            == 200
        )
        assert client.post("/api/baseline", json={"count": 10, "note": "visual cal"}).status_code == 200
        rid_vis = str(uuid.uuid4())
        vis_reg = client.post(
            "/api/regimes",
            json={
                "regime_id": rid_vis,
                "metadata": {"recipe_code": "VIS-01", "name": "视觉绑定工况"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert vis_reg.status_code == 201, vis_reg.text
        vid_vis = vis_reg.json()["versions"][0]["version_id"]

        # Disconnect vision and retire the asset -> regime version shows `asset_missing` and cannot activate!
        assert client.delete("/api/vision").status_code == 200
        rem_prev = client.get(f"/api/vision/models/{model_id}/removal-preview").json()
        assert (
            client.post(f"/api/vision/models/{model_id}/remove", json={"token": rem_prev["token"]}).status_code
            == 200
        )
        detail = client.get(f"/api/regimes/{rid_vis}").json()
        assert detail["versions"][0]["visual_binding_status"]["status"] == "asset_missing"
        assert detail["versions"][0]["activatable"] is False
        assert (
            client.post(
                f"/api/regimes/{rid_vis}/activate",
                json={"version_id": vid_vis, "expected_context": _ctx(client), "note": "已卸载模型"},
            ).status_code
            == 409
        )


def test_workspace_zip_restore_single_sqlite_restore_and_rbac_boundaries(tmp_path):
    access = RemoteAccess("k" * 48, "http://testserver", "alpha", tmp_path / "accounts.db")
    access.identity.save_user(UserDraft(username="admin1", password="admin-password-123", role="admin"))
    access.identity.save_user(UserDraft(username="op1", password="operator-password-123", role="operator"))
    access.identity.save_user(UserDraft(username="view1", password="viewer-password-123", role="viewer"))

    prod_db = tmp_path / "source" / "prod.db"
    zip_path = tmp_path / "workspace.zip"
    snap_path = tmp_path / "snapshot.sqlite"

    with TestClient(create_app(prod_db, serve_frontend=False, remote=access)) as client:
        assert client.post(
            "/api/access/login",
            json={"username": "admin1", "password": "admin-password-123"},
        ).status_code == 200
        # Lab has ZERO regime routes!
        assert client.get("/api/lab/regimes").status_code == 404
        assert client.post("/api/lab/regimes", json={}).status_code == 404

        rid = str(uuid.uuid4())
        created = client.post(
            "/api/regimes",
            json={
                "regime_id": rid,
                "metadata": {"recipe_code": "PORTABLE-01", "name": "可移植工况"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": _ctx(client),
            },
        )
        assert created.status_code == 201
        vid = created.json()["versions"][0]["version_id"]

        # Operator cannot create regimes (403) but CAN activate registered regimes (200)!
        assert client.post(
            "/api/access/login",
            json={"username": "op1", "password": "operator-password-123"},
        ).status_code == 200
        assert client.post("/api/regimes", json={}).status_code == 403
        assert (
            client.post(
                f"/api/regimes/{rid}/activate",
                json={"version_id": vid, "expected_context": _ctx(client), "note": "operator switch"},
            ).status_code
            == 200
        )

        # Viewer can list/get regimes (200) but cannot activate (403)!
        assert client.post(
            "/api/access/login",
            json={"username": "view1", "password": "viewer-password-123"},
        ).status_code == 200
        assert client.get("/api/regimes").status_code == 200
        assert (
            client.post(
                f"/api/regimes/{rid}/activate",
                json={"version_id": vid, "expected_context": _ctx(client), "note": "viewer denied"},
            ).status_code
            == 403
        )

        # Take both a single-SQLite snapshot and a full workspace ZIP backup.
        store = client.app.state.station.monitor.store
        store.backup(snap_path)
        backup_workspace(store, zip_path)

    # 1. Single-SQLite restore preserves metadata, marks `assets_missing`, and forbids activation!
    sqlite_restored_db = tmp_path / "sqlite-only" / "prod.db"
    restore_evidence(snap_path, sqlite_restored_db)
    with TestClient(create_app(sqlite_restored_db, serve_frontend=False)) as c_sqlite:
        reg_list = c_sqlite.get("/api/regimes").json()
        assert reg_list["total"] == 1
        assert reg_list["items"][0]["latest_version"]["asset_status"] == "assets_missing"
        assert (
            c_sqlite.post(
                f"/api/regimes/{rid}/activate",
                json={"version_id": vid, "expected_context": _ctx(c_sqlite), "note": "missing bundle"},
            ).status_code
            == 409
        )

    # 2. Full workspace ZIP restore to a new directory verifies bundle closure, stays inactive, and allows activation!
    zip_dest = tmp_path / "zip-restored"
    report = restore_workspace(zip_path, zip_dest)
    assert not (zip_dest / "prod-lab" / "lab.db").exists()
    with TestClient(create_app(Path(report["database"]), serve_frontend=False)) as c_zip:
        reg_list2 = c_zip.get("/api/regimes").json()
        assert reg_list2["active_regime"] is None  # Never auto-activated on restore!
        assert reg_list2["items"][0]["latest_version"]["asset_status"] == "ready"
        act_ok = c_zip.post(
            f"/api/regimes/{rid}/activate",
            json={"version_id": vid, "expected_context": _ctx(c_zip), "note": "restored workspace switch"},
        )
        assert act_ok.status_code == 200, act_ok.text

    # 3. Restoring onto a workstation with a different `window_size` verifies sealed bundle integrity
    # instead of failing restore; live activation then marks it incompatible until settings match!
    from src.config import load_settings

    base_cfg = load_settings()
    altered_cfg = {
        **base_cfg,
        "monitoring": {**base_cfg["monitoring"], "window_size": base_cfg["monitoring"]["window_size"] + 25},
    }
    diff_dest = tmp_path / "zip-restored-diff-window"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.config.load_settings", lambda: altered_cfg)
        mp.setattr("src.pipeline.load_settings", lambda: altered_cfg)
        mp.setattr("src.regimes.load_settings", lambda: altered_cfg, raising=False)
        rep_diff = restore_workspace(zip_path, diff_dest)
        with TestClient(create_app(Path(rep_diff["database"]), serve_frontend=False)) as c_diff:
            reg_diff = c_diff.get("/api/regimes").json()
            assert reg_diff["total"] == 1
            assert reg_diff["items"][0]["latest_version"]["activatable"] is False
            assert (
                c_diff.post(
                    f"/api/regimes/{rid}/activate",
                    json={"version_id": vid, "expected_context": _ctx(c_diff), "note": "mismatch"},
                ).status_code
                in (400, 409)
            )
