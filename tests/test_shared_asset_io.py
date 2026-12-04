"""Slice 14: shared asset I/O ownership, preview reservation and cross-instance backup freeze."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from src.api import profiles
from src.api.app import create_app
from src.api.routers import maintenance
from src.workspace import restore_workspace
from test_datasets import dataset_manifest
from test_review_study import pack


def test_preview_save_releases_workstation_lock_while_guarding_invalidation_and_duplicate_token(
    tmp_path, monkeypatch
):
    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        assert station.shared_assets is lab.shared_assets

        batch = client.post("/api/acquisition/batches", json={"name": "batch-one"}).json()
        batch_id = batch["id"]
        assert station.acquisition_revision == lab.acquisition_revision == 1

        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        preview = client.post("/api/acquisition/preview").json()
        payload = {
            "token": preview["token"],
            "origin": "synthetic",
            "split": "evaluation",
            "conditions": {},
            "label": {"defect": "unknown", "cause": "unknown", "note": ""},
        }

        entered, release = threading.Event(), threading.Event()
        original_save = station.acquisition.save

        def blocked_save(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return original_save(*args, **kwargs)

        monkeypatch.setattr(station.acquisition, "save", blocked_save)
        with ThreadPoolExecutor(max_workers=3) as pool:
            save_future = pool.submit(client.post, f"/api/acquisition/batches/{batch_id}/samples", json=payload)
            try:
                assert entered.wait(5)
                # Workstation lock must NOT be held while pixels are written to disk.
                acquired = station.lock.acquire(blocking=False)
                assert acquired, "save_preview must release station.lock before disk I/O"
                station.lock.release()
                assert station.preview_saving == 1
                assert client.get("/api/state").status_code == 200

                # Operations that would invalidate the preview while saving must fail cleanly with 409.
                for method, url, body in [
                    ("POST", "/api/capture", {"action": "sample"}),
                    ("POST", "/api/capture", {"action": "start"}),
                    ("POST", "/api/baseline", {"count": 10}),
                    ("DELETE", "/api/baseline", None),
                    ("POST", "/api/source", {"mode": "synthetic", "device": 0, "video": ""}),
                    ("POST", "/api/acquisition/preview", None),
                    ("POST", "/api/maintenance/compact", None),
                ]:
                    conflict = pool.submit(client.request, method, url, json=body).result(timeout=5)
                    assert conflict.status_code == 409, (method, url, conflict.text)
            finally:
                release.set()
            saved = save_future.result(timeout=5)
            assert saved.status_code == 200, saved.text
        assert station.preview_saving == 0
        assert station.acquisition_revision == lab.acquisition_revision == 2

        monkeypatch.setattr(station.acquisition, "save", original_save)

        # Duplicate concurrent token save must publish at most one sample and bump revision once.
        preview2 = client.post("/api/acquisition/preview").json()
        dup_payload = {**payload, "token": preview2["token"]}
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = [
                f.result(timeout=5)
                for f in (
                    pool.submit(client.post, f"/api/acquisition/batches/{batch_id}/samples", json=dup_payload),
                    pool.submit(client.post, f"/api/acquisition/batches/{batch_id}/samples", json=dup_payload),
                )
            ]
        codes = sorted(resp.status_code for resp in outcomes)
        assert codes == [200, 400]
        loaded = client.get(f"/api/acquisition/batches/{batch_id}").json()
        assert [item["sequence"] for item in loaded["samples"]] == [1, 2]
        assert station.acquisition_revision == lab.acquisition_revision == 3


def test_cross_instance_composition_and_annotation_share_lock_and_revision(tmp_path, dataset_manifest):
    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        imported = client.post("/api/lab/datasets/import", json={"path": str(dataset_manifest)}).json()
        manifest = client.get(f"/api/lab/datasets/{imported['id']}").json()

        batch = client.post("/api/acquisition/batches", json={"name": "draft"}).json()
        preview = client.post("/api/acquisition/preview").json()
        sample = client.post(
            f"/api/acquisition/batches/{batch['id']}/samples",
            json={"token": preview["token"], "origin": "synthetic", "split": "evaluation"},
        ).json()
        rev_before = station.acquisition_revision
        assert lab.acquisition_revision == rev_before

        comp_cmd = {
            "name": "Lab composed",
            "selections": [
                {"kind": "dataset", "source_id": imported["id"], "sample_id": s["id"], "split": s["split"]}
                for s in manifest["samples"]
            ],
        }
        checked = client.post("/api/lab/composition/preflight", json=comp_cmd).json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_annotate = pool.submit(
                client.patch,
                f"/api/acquisition/batches/{batch['id']}/samples/{sample['id']}",
                json={"split": "evaluation", "conditions": {"shift": "day"}, "label": {"defect": "normal", "cause": "none", "note": "ok"}},
            )
            f_publish = pool.submit(
                client.post,
                "/api/lab/composition/publish",
                json={**comp_cmd, "checked_sha256": checked["checked_sha256"]},
            )
            assert f_annotate.result(timeout=5).status_code == 200
            assert f_publish.result(timeout=5).status_code == 200

        assert station.acquisition_revision == lab.acquisition_revision == rev_before + 2
        assert client.get("/api/state").json()["acquisition"]["revision"] == rev_before + 2
        assert client.get("/api/lab/state").json()["acquisition"]["revision"] == rev_before + 2


@pytest.mark.parametrize("backup_fails", [False, True])
def test_workspace_backup_coordinates_with_lab_shared_writes_and_recovers_on_error(
    tmp_path, dataset_manifest, pack, monkeypatch, backup_fails
):
    study_path = tmp_path / "study.json"
    study_path.write_text(json.dumps(pack), encoding="utf-8")

    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200

        # 1. Active Lab shared-asset import blocks Production workspace-backup with 409 immediately.
        import_entered, import_release = threading.Event(), threading.Event()
        original_import = lab.datasets.import_manifest

        def slow_import(path, **kwargs):
            import_entered.set()
            assert import_release.wait(5)
            return original_import(path, **kwargs)

        monkeypatch.setattr(lab.datasets, "import_manifest", slow_import)
        with ThreadPoolExecutor(max_workers=2) as pool:
            imp_future = pool.submit(client.post, "/api/lab/datasets/import", json={"path": str(dataset_manifest)})
            try:
                assert import_entered.wait(5)
                assert station.shared_assets.active_write_count() == 1
                busy_backup = pool.submit(client.post, "/api/maintenance/workspace-backup").result(timeout=5)
                assert busy_backup.status_code == 409
            finally:
                import_release.set()
            imported = imp_future.result(timeout=5)
            assert imported.status_code == 200
            dataset_id = imported.json()["id"]

        monkeypatch.setattr(lab.datasets, "import_manifest", original_import)

        # 2. Active Production workspace-backup blocks Lab shared-asset writes, while Lab private studies stay writable.
        backup_entered, backup_release = threading.Event(), threading.Event()
        original_backup = maintenance.backup_workspace

        def controlled_backup(store, destination):
            backup_entered.set()
            assert backup_release.wait(5)
            if backup_fails:
                raise RuntimeError("backup fixture failure")
            return original_backup(store, destination)

        monkeypatch.setattr(maintenance, "backup_workspace", controlled_backup)
        with ThreadPoolExecutor(max_workers=2) as pool:
            bkp_future = pool.submit(client.post, "/api/maintenance/workspace-backup")
            try:
                assert backup_entered.wait(5)
                assert station.shared_assets.is_frozen()
                for path, body in [
                    ("/api/lab/datasets/import", {"path": str(dataset_manifest)}),
                    ("/api/lab/inspection-results/import", {"path": str(study_path)}),
                    ("/api/lab/composition/publish", {"name": "blocked", "selections": [], "checked_sha256": "a" * 64}),
                ]:
                    blocked = pool.submit(client.post, path, json=body).result(timeout=5)
                    assert blocked.status_code == 409, (path, blocked.text)
                    assert blocked.json() == {"detail": "存储维护进行中，请等待完成后再操作"}
                with pytest.raises(RuntimeError, match="存储维护进行中"):
                    lab.shared_assets.begin_write()

                # Lab private review-studies do not touch Production backup directories and remain writable.
                private_study = pool.submit(
                    client.post, "/api/lab/review-studies/import", json={"path": str(study_path)}
                ).result(timeout=5)
                assert private_study.status_code == 200, private_study.text
            finally:
                backup_release.set()
            bkp_resp = bkp_future.result(timeout=5)

        assert bkp_resp.status_code == (409 if backup_fails else 200)
        assert not station.maintenance_busy
        assert not station.shared_assets.is_frozen()
        # Shared asset writes work again after completion or failure.
        assert client.post("/api/lab/datasets/import", json={"path": str(dataset_manifest)}).status_code == 200
        assert client.get(f"/api/datasets/{dataset_id}").status_code == 200


@pytest.mark.parametrize("use_default_layout", [False, True])
def test_workspace_backup_preserves_production_studies_and_excludes_lab_private_domain(
    tmp_path, dataset_manifest, pack, monkeypatch, use_default_layout
):
    if use_default_layout:
        prod_db = tmp_path / "data/db/drift_monitor.db"
        lab_db = tmp_path / "data/lab/lab.db"
        monkeypatch.setattr(profiles, "DEFAULT_DATABASE", prod_db)
        monkeypatch.setattr(profiles, "LAB_DATABASE", lab_db)
        configured_db = None
    else:
        prod_db = tmp_path / "custom.db"
        configured_db = prod_db

    study_path = tmp_path / "study.json"
    study_path.write_text(json.dumps(pack), encoding="utf-8")

    with TestClient(create_app(configured_db, serve_frontend=False)) as client:
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        prod_study = client.post("/api/review-studies/import", json={"path": str(study_path)}).json()
        assert client.post("/api/lab/datasets/import", json={"path": str(dataset_manifest)}).status_code == 200
        assert client.post("/api/lab/review-studies/import", json={"path": str(study_path)}).status_code == 200
        # Also record a Lab replay session so lab.db + WAL contain real Lab rows.
        dataset_id = client.get("/api/lab/datasets").json()[0]["id"]
        assert client.post("/api/lab/replay", json={"dataset_id": dataset_id}).status_code == 200
        assert client.post("/api/lab/replay/step").status_code == 200

        backup_resp = client.post("/api/maintenance/workspace-backup")
        assert backup_resp.status_code == 200, backup_resp.text

    bundle_path = tmp_path / "workspace-export.zip"
    bundle_path.write_bytes(backup_resp.content)
    with ZipFile(bundle_path) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        assert any("lab.db" in item for item in manifest["excluded"])
        assert f"workspace/review-studies/{prod_study['report_sha256']}/input.json" in names
        assert not any("lab.db" in name or "-lab/" in name or "/lab/" in name for name in names)

    restored_dir = tmp_path / "restored-workspace"
    restored = restore_workspace(bundle_path, restored_dir)
    assert Path(restored["database"]).is_file()
    assert (restored_dir / "review-studies" / prod_study["report_sha256"] / "input.json").is_file()
    assert not any(p.name == "lab.db" for p in restored_dir.rglob("*"))


def test_workspace_backup_tempdir_failure_releases_maintenance_and_shared_write_freeze(
    tmp_path, dataset_manifest, monkeypatch
):
    with TestClient(create_app(tmp_path / "tempfail.db", serve_frontend=False)) as client:
        station = client.app.state.station
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        monkeypatch.setattr(
            maintenance.tempfile,
            "TemporaryDirectory",
            lambda *a, **kw: (_ for _ in ()).throw(OSError("no space left for tempdir")),
        )
        resp = client.post("/api/maintenance/workspace-backup")
        assert resp.status_code == 400
        assert not station.maintenance_busy
        assert not station.shared_assets.is_frozen()
        monkeypatch.undo()
        assert client.post("/api/lab/datasets/import", json={"path": str(dataset_manifest)}).status_code == 200
