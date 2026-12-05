"""Slice 23 regression suite: 4D human facts, dual-format lossless hard cases, and Lab lineage."""

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import shutil
import sqlite3
import threading
import time

from fastapi.testclient import TestClient
import pytest

from src.api.app import create_app
from src.frame_evidence import incident_payload
from src.hard_cases import enroll_incident_hard_case
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft
from src.workspace import archive_sessions, retention_preview
from test_datasets import dataset_manifest


def _create_bookmark_incident(client: TestClient) -> tuple[str, int, str]:
    state = client.get("/api/state").json()
    session = state["session"]
    resp = client.post("/api/capture", json={"action": "bookmark"})
    assert resp.status_code == 200, resp.text
    incidents = client.get(f"/api/sessions/{session}/incidents").json()
    incident_id = incidents[0]["id"]
    bundle = client.get(f"/api/sessions/{session}/incidents/{incident_id}").json()
    return session, incident_id, bundle["current_image_sha256"]


def test_legacy_assessment_and_four_dimensional_facts_preserve_boundaries(tmp_path):
    with TestClient(create_app(tmp_path / "facts.db", serve_frontend=False)) as client:
        station = client.app.state.station
        session, incident_id, _ = _create_bookmark_incident(client)
        base = f"/api/sessions/{session}/incidents/{incident_id}"

        # 1. Legacy payload: only `outcome` + `note` (plus ignored unknown top-level field).
        for legacy_outcome in ("false_alarm", "confirmed_change"):
            res = client.post(
                f"{base}/assessment",
                json={"outcome": legacy_outcome, "note": f"legacy {legacy_outcome}", "extra_legacy": 1},
            )
            assert res.status_code == 200, res.text
            aid = res.json()["id"]
            # Raw stored payload has NO `assessment_version` and NO inferred product verdict.
            raw_events = station.monitor.store.all_events(
                session, kind="incident_assessment", incident_id=incident_id
            )
            raw_latest = next(e for e in raw_events if e["id"] == aid)["payload"]
            assert "assessment_version" not in raw_latest
            assert "product_verdict" not in raw_latest

            # Domain read projection reports v1 + `not_assessed` (never false_alarm->ok or confirmed_change->ng).
            bundle = client.get(base).json()
            projected = bundle["assessments"][-1]["payload"]
            assert projected["assessment_version"] == 1
            assert projected["outcome"] == legacy_outcome
            assert projected["product_verdict"] == "not_assessed"
            assert projected["drift_verdict"] == "not_assessed"
            assert projected["disposition_action"] is None
            assert projected["recovery_observation"] is None

        # Session export bytes keep raw v1 payload unmutated.
        exported = json.loads(client.get("/api/export").content)
        exported_assessments = [e for e in exported["events"] if e["kind"] == "incident_assessment"]
        assert all("assessment_version" not in e["payload"] for e in exported_assessments)

        # 2. Orthogonal 4D combinations (OK + drift, NG + no_drift, clean_optics + recovered observation).
        assert client.post("/api/line-control/stop").status_code == 200
        assert station.line_control.snapshot()["state"] == "stopped"

        inc_payload = client.get(base).json()["event"]["payload"]
        inc_gen = inc_payload["baseline_generation"]
        inc_frame = inc_payload["frame"]

        v2_res = client.post(
            f"{base}/assessment",
            json={
                "outcome": "confirmed_change",
                "note": "产品合格但环境光照发生漂移，已清洁镜头并继续观察",
                "product_verdict": "ok",
                "drift_verdict": "drift",
                "disposition_action": {
                    "action": "clean_optics",
                    "note": "擦拭前镜片",
                    "performed_at": "2026-12-04T09:00:00+08:00",
                },
                "recovery_observation": {
                    "status": "recovered",
                    "note": "人工目视认为亮度稳定",
                    "observed_at": "2026-12-04T09:05:00+08:00",
                    "evidence": [
                        {
                            "session": session,
                            "baseline_generation": inc_gen,
                            "frame": inc_frame,
                        },
                        {
                            "session": session,
                            "baseline_generation": inc_gen,
                            "frame": inc_frame,
                            "event_id": incident_id,
                        },
                    ],
                },
            },
        )
        assert v2_res.status_code == 200, v2_res.text

        # Human "recovered" observation NEVER writes `incident_recovered` or unlocks line_control!
        assert station.monitor.store.all_events(session, kind="incident_recovered", incident_id=incident_id) == []
        assert station.line_control.snapshot()["state"] == "stopped"

        # 3. Subsequent partial v2 submission does NOT inherit prior dimensions.
        next_res = client.post(
            f"{base}/assessment",
            json={
                "outcome": "false_alarm",
                "note": "复测发现产品本身存在划痕，无工况漂移",
                "product_verdict": "ng",
            },
        )
        assert next_res.status_code == 200, next_res.text
        bundle = client.get(base).json()
        latest = bundle["assessments"][-1]["payload"]
        assert latest["assessment_version"] == 2
        assert latest["actor"] == "local-operator"
        assert latest["product_verdict"] == "ng"
        assert latest["drift_verdict"] == "not_assessed"
        assert latest["disposition_action"] is None
        assert latest["recovery_observation"] is None

        # 4. Strict validation of nested structured models and evidence references.
        assert (
            client.post(
                f"{base}/assessment",
                json={
                    "outcome": "confirmed_change",
                    "note": "naive timestamp",
                    "disposition_action": {
                        "action": "inspect",
                        "performed_at": "2026-12-04T09:00:00",
                    },
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"{base}/assessment",
                json={
                    "outcome": "confirmed_change",
                    "note": "extra nested key",
                    "disposition_action": {"action": "inspect", "unexpected": True},
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"{base}/assessment",
                json={
                    "outcome": "confirmed_change",
                    "note": "bad ref generation",
                    "recovery_observation": {
                        "status": "observing",
                        "evidence": [{"session": session, "baseline_generation": 99, "frame": 12}],
                    },
                },
            ).status_code
            == 400
        )


def test_hard_case_admission_dual_format_lossless_and_corruption_codes(tmp_path):
    with TestClient(create_app(tmp_path / "hardcase.db", serve_frontend=False)) as client:
        station = client.app.state.station
        store = station.monitor.store
        session, ext_id, ext_sha = _create_bookmark_incident(client)

        # Also append a legacy inline-base64 incident with exact known PNG bytes.
        raw_inline_payload = incident_payload(station.monitor, "operator_bookmark", externalize=False)
        inline_png = base64.b64decode(raw_inline_payload["images"]["current"].encode("ascii"))
        inline_sha = hashlib.sha256(inline_png).hexdigest()
        inline_id = store.append(session, "incident", time.time(), raw_inline_payload)

        # Append a video-sourced incident without sample origin declaration -> 409 insufficient_origin.
        video_payload = {
            **raw_inline_payload,
            "source": "video",
            "synthetic": False,
        }
        video_payload.pop("sample", None)
        video_id = store.append(session, "incident", time.time(), video_payload)
        vid_aid = client.post(
            f"/api/sessions/{session}/incidents/{video_id}/assessment",
            json={"outcome": "confirmed_change", "note": "video ng", "product_verdict": "ng"},
        ).json()["id"]
        vid_enroll = client.post(
            f"/api/sessions/{session}/incidents/{video_id}/hard-case",
            json={"assessment_id": vid_aid, "image_sha256": inline_sha},
        )
        assert vid_enroll.status_code == 409
        assert "insufficient_origin" in vid_enroll.json()["detail"]

        # Non-existent or frame event -> 404.
        frame_event_id = store.events(session, limit=1, kind="frame")[0]["id"]
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{frame_event_id}/hard-case",
                json={"assessment_id": 1, "image_sha256": ext_sha},
            ).status_code
            == 404
        )

        # Assessment without OK/NG -> 409.
        insuff_aid = client.post(
            f"/api/sessions/{session}/incidents/{ext_id}/assessment",
            json={
                "outcome": "insufficient_evidence",
                "note": "not sure yet",
                "product_verdict": "insufficient_evidence",
            },
        ).json()["id"]
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{ext_id}/hard-case",
                json={"assessment_id": insuff_aid, "image_sha256": ext_sha},
            ).status_code
            == 409
        )

        # Save OK on externalized incident and NG on inline incident; superseded assessment rejected (409).
        ext_aid = client.post(
            f"/api/sessions/{session}/incidents/{ext_id}/assessment",
            json={"outcome": "false_alarm", "note": "confirmed ok", "product_verdict": "ok"},
        ).json()["id"]
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{ext_id}/hard-case",
                json={"assessment_id": insuff_aid, "image_sha256": ext_sha},
            ).status_code
            == 409
        )
        # Digest mismatch -> 409.
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{ext_id}/hard-case",
                json={"assessment_id": ext_aid, "image_sha256": "0" * 64},
            ).status_code
            == 409
        )

        # Enroll externalized incident -> exact raw PNG bytes & st_nlink == 1.
        ext_blob_bytes = store.attachments.blob_path(ext_sha).read_bytes()
        ext_enrolled = client.post(
            f"/api/sessions/{session}/incidents/{ext_id}/hard-case",
            json={"assessment_id": ext_aid, "image_sha256": ext_sha},
        )
        assert ext_enrolled.status_code == 200, ext_enrolled.text
        ext_body = ext_enrolled.json()
        assert ext_body["created"] is True
        assert ext_body["label"]["defect"] == "normal"
        assert ext_body["label"]["cause"] == "unknown"
        ext_asset_path = (
            station.acquisition.directory(ext_body["batch_id"]) / ext_body["sample_id"] / "image.png"
        )
        assert ext_asset_path.read_bytes() == ext_blob_bytes
        assert ext_asset_path.stat().st_nlink == 1

        # Enroll legacy inline incident -> exact raw PNG bytes & independent sample identity even if same PNG!
        inline_aid = client.post(
            f"/api/sessions/{session}/incidents/{inline_id}/assessment",
            json={"outcome": "confirmed_change", "note": "inline ng", "product_verdict": "ng"},
        ).json()["id"]
        in_enrolled = client.post(
            f"/api/sessions/{session}/incidents/{inline_id}/hard-case",
            json={"assessment_id": inline_aid, "image_sha256": inline_sha},
        )
        assert in_enrolled.status_code == 200, in_enrolled.text
        in_body = in_enrolled.json()
        assert in_body["sample_id"] != ext_body["sample_id"]
        assert in_body["label"]["defect"] == "defect"
        in_asset_path = (
            station.acquisition.directory(in_body["batch_id"]) / in_body["sample_id"] / "image.png"
        )
        assert in_asset_path.read_bytes() == inline_png

        # Subsequent new assessment does NOT overwrite enrolled sample; re-enroll returns 409 with existing ref.
        newer_aid = client.post(
            f"/api/sessions/{session}/incidents/{ext_id}/assessment",
            json={"outcome": "confirmed_change", "note": "re-evaluated ng", "product_verdict": "ng"},
        ).json()["id"]
        conflict = client.post(
            f"/api/sessions/{session}/incidents/{ext_id}/hard-case",
            json={"assessment_id": newer_aid, "image_sha256": ext_sha},
        )
        assert conflict.status_code == 409
        assert conflict.json()["existing"]["sample_id"] == ext_body["sample_id"]
        assert station.acquisition.record(ext_body["batch_id"], ext_body["sample_id"])["label"]["defect"] == "normal"
        bundle_after = client.get(f"/api/sessions/{session}/incidents/{ext_id}").json()
        assert bundle_after["hard_case"]["status"] == "enrolled"
        assert bundle_after["hard_case"]["matches_latest_assessment"] is False

        # Missing externalized attachment returns 503 (never 404 or live camera frame).
        _, broken_id, broken_sha = _create_bookmark_incident(client)
        broken_aid = client.post(
            f"/api/sessions/{session}/incidents/{broken_id}/assessment",
            json={"outcome": "confirmed_change", "note": "broken blob", "product_verdict": "ng"},
        ).json()["id"]
        store.attachments.blob_path(broken_sha).unlink()
        broken_res = client.post(
            f"/api/sessions/{session}/incidents/{broken_id}/hard-case",
            json={"assessment_id": broken_aid, "image_sha256": broken_sha},
        )
        assert broken_res.status_code == 503


def test_concurrent_idempotency_partial_db_failure_backup_barrier_and_archive_survival(
    tmp_path, monkeypatch
):
    with TestClient(create_app(tmp_path / "concurrency.db", serve_frontend=False)) as client:
        station = client.app.state.station
        store = station.monitor.store
        session, incident_id, sha = _create_bookmark_incident(client)
        aid = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/assessment",
            json={"outcome": "confirmed_change", "note": "concurrent ng", "product_verdict": "ng"},
        ).json()["id"]

        # 1. Concurrent duplicate enrollment bumps SharedAssets revision ONCE.
        rev_before = station.acquisition_revision
        barrier = threading.Barrier(4)

        def worker():
            barrier.wait(timeout=5)
            return enroll_incident_hard_case(
                station,
                session=session,
                incident_id=incident_id,
                assessment_id=aid,
                image_sha256=sha,
                actor="concurrent-op",
            )

        with ThreadPoolExecutor(4) as pool:
            results = [f.result(timeout=10) for f in [pool.submit(worker) for _ in range(4)]]
        assert sum(1 for r in results if r["created"]) == 1
        assert len({r["sample_id"] for r in results}) == 1
        assert station.acquisition_revision == rev_before + 1

        # 2. Step 7 partial failure: file published, DB completion event fails -> 503, retry repairs without bump.
        _, partial_id, partial_sha = _create_bookmark_incident(client)
        partial_aid = client.post(
            f"/api/sessions/{session}/incidents/{partial_id}/assessment",
            json={"outcome": "confirmed_change", "note": "partial test", "product_verdict": "ng"},
        ).json()["id"]
        original_append = store.append
        fail_enrolled = True

        def flaky_append(sess, kind, created, payload, **kw):
            if fail_enrolled and kind == "hard_case_enrolled":
                raise sqlite3.OperationalError("simulated completion write failure")
            return original_append(sess, kind, created, payload, **kw)

        monkeypatch.setattr(store, "append", flaky_append)
        rev_mid = station.acquisition_revision
        partial_res = client.post(
            f"/api/sessions/{session}/incidents/{partial_id}/hard-case",
            json={"assessment_id": partial_aid, "image_sha256": partial_sha},
        )
        assert partial_res.status_code == 503
        partial_body = partial_res.json()
        assert partial_body["status"] == "verification_required"
        assert station.acquisition_revision == rev_mid + 1
        assert (
            station.acquisition.directory(partial_body["batch_id"])
            / partial_body["sample_id"]
            / "image.png"
        ).is_file()
        assert (
            client.get(f"/api/sessions/{session}/incidents/{partial_id}").json()["hard_case"]["status"]
            == "verification_required"
        )

        # Retry after DB recovers repairs ONLY the completion record without bumping revision.
        fail_enrolled = False
        repaired = client.post(
            f"/api/sessions/{session}/incidents/{partial_id}/hard-case",
            json={"assessment_id": partial_aid, "image_sha256": partial_sha},
        )
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()["created"] is False
        assert station.acquisition_revision == rev_mid + 1
        assert (
            client.get(f"/api/sessions/{session}/incidents/{partial_id}").json()["hard_case"]["status"]
            == "enrolled"
        )
        monkeypatch.setattr(store, "append", original_append)

        # 3. Mutual workspace-backup freeze barrier.
        freeze = station.shared_assets.freeze_writes()
        try:
            frozen_res = client.post(
                f"/api/sessions/{session}/incidents/{incident_id}/hard-case",
                json={"assessment_id": aid, "image_sha256": sha},
            )
            assert frozen_res.status_code == 409
        finally:
            station.shared_assets.thaw_writes(freeze)

        active_token = station.shared_assets.begin_write()
        try:
            assert client.post("/api/maintenance/workspace-backup").status_code == 409
        finally:
            station.shared_assets.end_write(active_token)

        batch_id = results[0]["batch_id"]
        sample_id = results[0]["sample_id"]

    # 4. Restart into a fresh session, archive the previous production session (+ attachment GC),
    # and verify SharedAssets hard-case pixels survive untouched for Lab!
    with TestClient(create_app(tmp_path / "concurrency.db", serve_frontend=False)) as client2:
        store2 = client2.app.state.station.monitor.store
        new_session = client2.get("/api/state").json()["session"]
        assert new_session != session
        preview = retention_preview(store2, new_session, time.time() + 10, keep_latest=1)
        assert [s["session"] for s in preview["sessions"]] == [session]
        archive_sessions(store2, preview)
        assert client2.get(f"/api/lab/acquisition/batches/{batch_id}/samples/{sample_id}/image").status_code == 200


def test_rbac_lab_readonly_and_composition_root_lineage_preservation(tmp_path, dataset_manifest):
    access = RemoteAccess("k" * 48, "http://testserver", "alpha", tmp_path / "accounts.db")
    access.identity.save_user(UserDraft(username="admin1", password="admin-password-123", role="admin"))
    access.identity.save_user(UserDraft(username="op1", password="operator-password-123", role="operator"))
    access.identity.save_user(UserDraft(username="view1", password="viewer-password-123", role="viewer"))

    managed_input = tmp_path / "imports" / "fixture"
    shutil.copytree(dataset_manifest.parent, managed_input)
    managed_manifest = managed_input / dataset_manifest.name

    with TestClient(create_app(tmp_path / "prod.db", serve_frontend=False, remote=access)) as client:
        # Login as admin to import a dataset with real origin + software perturbation.
        assert client.post(
            "/api/access/login",
            json={"username": "admin1", "password": "admin-password-123"},
        ).status_code == 200

        imported = client.post("/api/lab/datasets/import", json={"path": str(managed_manifest)})
        assert imported.status_code == 200, imported.text
        dataset_id = imported.json()["id"]
        manifest = client.get(f"/api/lab/datasets/{dataset_id}").json()
        eval_sample = next(s for s in manifest["samples"] if s["split"] == "evaluation")

        # Prepare dataset replay in production so we get a dataset-backed incident!
        assert client.post("/api/replay", json={"dataset_id": dataset_id}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session, incident_id, sha = _create_bookmark_incident(client)

        # Lab events are read-only: neither `/assessment` nor `/hard-case` exists on `/api/lab/*`.
        assert client.post(f"/api/lab/sessions/{session}/incidents/{incident_id}/assessment", json={}).status_code in (404, 405)
        assert client.post(f"/api/lab/sessions/{session}/incidents/{incident_id}/hard-case", json={}).status_code in (404, 405)

        # Viewer cannot assess or enroll (403).
        assert client.post(
            "/api/access/login",
            json={"username": "view1", "password": "viewer-password-123"},
        ).status_code == 200
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{incident_id}/hard-case",
                json={"assessment_id": 1, "image_sha256": sha},
            ).status_code
            == 403
        )

        # Operator CAN assess and enroll hard cases!
        assert client.post(
            "/api/access/login",
            json={"username": "op1", "password": "operator-password-123"},
        ).status_code == 200
        aid = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/assessment",
            json={"outcome": "confirmed_change", "note": "operator found defect", "product_verdict": "ng"},
        ).json()["id"]
        enrolled = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/hard-case",
            json={"assessment_id": aid, "image_sha256": sha},
        )
        assert enrolled.status_code == 200, enrolled.text
        hc = enrolled.json()
        record = client.app.state.station.acquisition.record(hc["batch_id"], hc["sample_id"])
        assert record["enrolled_by"] == "op1"
        assert record["origin"] == eval_sample["origin"]
        assert record["perturbation"] == eval_sample["perturbation"]
        assert record["root_lineage"]["source_id"] == dataset_id
        assert record["root_lineage"]["sample_id"] == eval_sample["id"]

        # Switch back to admin for Lab Composition:
        assert client.post(
            "/api/access/login",
            json={"username": "admin1", "password": "admin-password-123"},
        ).status_code == 200
        baselines = [
            {"kind": "dataset", "source_id": dataset_id, "sample_id": s["id"], "split": "baseline"}
            for s in manifest["samples"]
            if s["split"] == "baseline"
        ]

        # Selecting BOTH the root dataset sample AND its enrolled hard-case copy fails lineage dedup!
        duplicate_lineage_cmd = {
            "name": "Duplicate root check",
            "selections": baselines
            + [
                {"kind": "dataset", "source_id": dataset_id, "sample_id": eval_sample["id"], "split": "evaluation"},
                {"kind": "capture", "source_id": hc["batch_id"], "sample_id": hc["sample_id"], "split": "evaluation"},
            ],
        }
        assert client.post("/api/lab/composition/preflight", json=duplicate_lineage_cmd).status_code == 400

        # Composing baselines + the enrolled hard case succeeds and preserves root dataset lineage!
        valid_cmd = {
            "name": "Composed with hard case",
            "selections": baselines
            + [{"kind": "capture", "source_id": hc["batch_id"], "sample_id": hc["sample_id"], "split": "evaluation"}],
        }
        preflight = client.post("/api/lab/composition/preflight", json=valid_cmd)
        assert preflight.status_code == 200, preflight.text
        composed = client.post(
            "/api/lab/composition/publish",
            json={**valid_cmd, "checked_sha256": preflight.json()["checked_sha256"]},
        )
        assert composed.status_code == 200, composed.text
        composed_manifest = client.get(f"/api/lab/datasets/{composed.json()['id']}").json()
        composed_eval = next(s for s in composed_manifest["samples"] if s["split"] == "evaluation")
        assert composed_eval["lineage"] == record["root_lineage"]
        assert composed_eval["origin"] == eval_sample["origin"]
        assert composed_eval["perturbation"] == eval_sample["perturbation"]


def test_partial_failure_hard_case_remains_repairable_after_newer_assessment(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / "repair_newer.db", serve_frontend=False)) as client:
        session, incident_id, sha = _create_bookmark_incident(client)
        aid_first = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/assessment",
            json={"outcome": "confirmed_change", "note": "first ng", "product_verdict": "ng"},
        ).json()["id"]

        store = client.app.state.station.monitor.store
        orig_append = store.append

        def fail_completion(sess, kind, created, payload, connection=None):
            if kind == "hard_case_enrolled":
                raise sqlite3.OperationalError("simulated completion write failure")
            return orig_append(sess, kind, created, payload, connection=connection)

        with monkeypatch.context() as mp:
            mp.setattr(store, "append", fail_completion)
            partial = client.post(
                f"/api/sessions/{session}/incidents/{incident_id}/hard-case",
                json={"assessment_id": aid_first, "image_sha256": sha},
            )
            assert partial.status_code == 503
            assert partial.json()["status"] == "verification_required"

        # Operator saves a newer assessment BEFORE repairing `hard_case_enrolled`.
        aid_second = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/assessment",
            json={"outcome": "false_alarm", "note": "updated review", "product_verdict": "ok"},
        ).json()["id"]
        assert aid_second > aid_first

        # Repair succeeds cleanly using the bound `aid_first` (or `aid_second` while unrepaired),
        # recording completion for `aid_first` and surfacing `matches_latest_assessment == False`!
        repaired = client.post(
            f"/api/sessions/{session}/incidents/{incident_id}/hard-case",
            json={"assessment_id": aid_first, "image_sha256": sha},
        )
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()["assessment_id"] == aid_first
        bundle = client.get(f"/api/sessions/{session}/incidents/{incident_id}").json()
        assert bundle["hard_case"]["status"] == "enrolled"
        assert bundle["hard_case"]["assessment_id"] == aid_first
        assert bundle["hard_case"]["matches_latest_assessment"] is False
