"""Wave 6 Slices 29–30 tests: Spark v2 spatial+forecast+CBR recipe, evidence guard & fault_cases."""

from __future__ import annotations

import json
from fastapi.testclient import TestClient
import pytest

from compatibility_fixtures import IDENTITIES
from src.api.app import create_app
from src.evidence_migration import migrate_evidence
from src.fault_cases import compute_fault_fingerprint, retrieve_similar_fault_cases
from src.llm import prompt_builder, recipes, review_v2
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft
from src.sqlite_store import SCHEMA_VERSION, connect


def _record_v2_assessment(
    client: TestClient,
    session: str,
    incident_id: int,
    *,
    outcome: str = "confirmed_change",
    product_verdict: str = "ok",
    drift_verdict: str = "drift",
    action: str = "clean_optics",
    recovery: str = "recovered",
    note: str = "人工擦拭镜头油污后连续观察清晰度恢复至基线水平。",
) -> int:
    resp = client.post(
        f"/api/sessions/{session}/incidents/{incident_id}/assessment",
        json={
            "outcome": outcome,
            "note": note,
            "product_verdict": product_verdict,
            "drift_verdict": drift_verdict,
            "disposition_action": {
                "action": action,
                "note": "无尘布清洁前保护镜片",
                "performed_at": "2026-12-05T12:00:00+08:00",
            },
            "recovery_observation": {
                "status": recovery,
                "note": "后续连续 10 帧清晰度与残差恢复正常",
                "observed_at": "2026-12-05T12:03:00+08:00",
                "evidence": [],
            },
        },
    )
    assert resp.status_code == 200, resp.text
    bundle = client.get(f"/api/sessions/{session}/incidents/{incident_id}").json()
    return int(bundle["assessments"][-1]["id"])


def test_sqlite_schema_v6_fault_cases_and_offline_migration_equivalence(tmp_path):
    db_path = tmp_path / "cbr_station.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        with connect(db_path, readonly=True) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 6
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.85}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session = client.get("/api/state").json()["session"]
        inc_id = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        aid = _record_v2_assessment(client, session, inc_id)
        pub = client.post(
            f"/api/sessions/{session}/incidents/{inc_id}/fault-case",
            json={"assessment_id": aid},
        )
        assert pub.status_code == 200, pub.text
        case_id = pub.json()["case_id"]

    migrated_db = tmp_path / "migrated" / "cbr_station.db"
    receipt = migrate_evidence(db_path, migrated_db)
    assert receipt["destination"] == str(migrated_db.resolve())
    assert receipt["source_preserved"] is True
    with connect(migrated_db, readonly=True) as db:
        rows = db.execute("SELECT case_id, active, origin, disposition_action FROM fault_cases").fetchall()
    assert rows == [(case_id, 1, "synthetic", "clean_optics")]


def test_fault_case_qualification_gates_idempotency_and_provenance_isolation(tmp_path):
    db_path = tmp_path / "cbr_gates.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.9}).status_code == 200
        for _ in range(3):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session = client.get("/api/state").json()["session"]
        inc1 = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]

        # 1. Rejects when no assessment exists.
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc1}/fault-case",
                json={"assessment_id": 1},
            ).status_code
            == 422
        )

        # 2. Rejects false_alarm or unrecovered assessment.
        aid_false = _record_v2_assessment(
            client, session, inc1, outcome="false_alarm", recovery="recovered"
        )
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc1}/fault-case",
                json={"assessment_id": aid_false},
            ).status_code
            == 422
        )

        aid_unrec = _record_v2_assessment(
            client, session, inc1, outcome="confirmed_change", recovery="observing"
        )
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc1}/fault-case",
                json={"assessment_id": aid_unrec},
            ).status_code
            == 422
        )

        # 3. Qualified confirmed_change + clean_optics + recovered succeeds & is idempotent.
        aid_ok = _record_v2_assessment(
            client, session, inc1, outcome="confirmed_change", recovery="recovered"
        )
        # Stale assessment_id gets 409 Conflict.
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc1}/fault-case",
                json={"assessment_id": aid_false},
            ).status_code
            == 409
        )
        first_pub = client.post(
            f"/api/sessions/{session}/incidents/{inc1}/fault-case",
            json={"assessment_id": aid_ok},
        )
        assert first_pub.status_code == 200, first_pub.text
        assert first_pub.json()["already_published"] is False
        second_pub = client.post(
            f"/api/sessions/{session}/incidents/{inc1}/fault-case",
            json={"assessment_id": aid_ok},
        )
        assert second_pub.status_code == 200
        assert second_pub.json()["already_published"] is True
        assert second_pub.json()["case_id"] == first_pub.json()["case_id"]

        # 4. Second similar synthetic incident retrieves inc1's case, never self.
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        inc2 = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        bundle2 = client.get(f"/api/sessions/{session}/incidents/{inc2}").json()
        assert len(bundle2["similar_cases"]) == 1
        assert bundle2["similar_cases"][0]["case_id"] == first_pub.json()["case_id"]
        assert bundle2["similar_cases"][0]["origin"] == "synthetic"

        # 5. Strict real vs synthetic provenance boundary: real camera snapshot NEVER retrieves synthetic case!
        real_snapshot = {
            **bundle2["event"]["payload"]["snapshot"],
            "source": "camera",
            "synthetic": False,
            "inspection_source": {"kind": "local_visual", "provenance": "upstream"},
        }
        assert (
            retrieve_similar_fault_cases(
                client.app.state.station.monitor.store,
                real_snapshot,
            )
            == []
        )
        assert len(client.get("/api/fault-cases?origin=real").json()["items"]) == 0
        assert len(client.get("/api/fault-cases?origin=synthetic").json()["items"]) == 1

        # 6. Superseding inc1's assessment with false_alarm immediately excludes the obsolete case from CBR & active list,
        # AND archiving that historical session NEVER resurrects the retracted case!
        _record_v2_assessment(
            client, session, inc1, outcome="false_alarm", product_verdict="ok", drift_verdict="no_drift"
        )
        b1_sup = client.get(f"/api/sessions/{session}/incidents/{inc1}").json()
        assert b1_sup["fault_case"]["status"] == "superseded_assessment"
        b2_after_sup = client.get(f"/api/sessions/{session}/incidents/{inc2}").json()
        assert b2_after_sup["similar_cases"] == []
        assert client.get("/api/fault-cases?origin=synthetic").json()["items"] == []

        # Reopen workstation on same DB so `session` becomes a historical session, then archive `session` and verify retracted case stays inactive!
    with TestClient(create_app(db_path, serve_frontend=False)) as client2:
        new_session = client2.get("/api/state").json()["session"]
        assert new_session != session
        future_cutoff = 1e12
        prev_ret = client2.post(
            "/api/maintenance/retention-preview",
            json={"before": future_cutoff, "keep_latest": 1},
        ).json()
        arch = client2.post(
            "/api/maintenance/archive",
            json={"before": future_cutoff, "keep_latest": 1, "token": prev_ret["token"]},
        )
        assert arch.status_code == 200, arch.text
        assert client2.get("/api/fault-cases?origin=synthetic").json()["items"] == []

        # 7. When `observed_at` is omitted and no `incident_recovered` event exists, `recovery_seconds` stays None (not assessment delay).
        assert client2.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.9}).status_code == 200
        assert client2.post("/api/capture", json={"action": "sample"}).status_code == 200
        inc_no_ts = client2.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        assert (
            client2.post(
                f"/api/sessions/{new_session}/incidents/{inc_no_ts}/assessment",
                json={
                    "outcome": "confirmed_change",
                    "note": "次日补录：已清洁镜头恢复，但未记录精确恢复时刻",
                    "product_verdict": "ok",
                    "drift_verdict": "drift",
                    "disposition_action": {"action": "clean_optics", "note": "清洁镜头"},
                    "recovery_observation": {"status": "recovered", "note": "补录恢复", "observed_at": None, "evidence": []},
                },
            ).status_code
            == 200
        )
        aid_no_ts = client2.get(f"/api/sessions/{new_session}/incidents/{inc_no_ts}").json()["assessments"][-1]["id"]
        pub_no_ts = client2.post(
            f"/api/sessions/{new_session}/incidents/{inc_no_ts}/fault-case",
            json={"assessment_id": aid_no_ts},
        )
        assert pub_no_ts.status_code == 200
        assert pub_no_ts.json()["summary"]["recovery_seconds"] is None


def test_spark_v2_recipe_end_to_end_review_and_evidence_guard(tmp_path, monkeypatch):
    # Frozen default v1 recipe stays intact for historical callers.
    assert prompt_builder.prompt_recipe_sha256() == IDENTITIES["current_prompt"]
    prod_recipe = recipes.get_production_review_recipe()
    assert prod_recipe.id == "spark-spatial-cbr-v2"

    db_path = tmp_path / "review_v2.db"
    captured_prompts: list[str] = []

    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "camera_dirty", "intensity": 0.85}).status_code == 200
        for _ in range(4):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session = client.get("/api/state").json()["session"]
        inc1 = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        aid1 = _record_v2_assessment(client, session, inc1)
        case_id = client.post(
            f"/api/sessions/{session}/incidents/{inc1}/fault-case",
            json={"assessment_id": aid1},
        ).json()["case_id"]

        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        inc2 = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        frozen_before = client.get(f"/api/sessions/{session}/incidents/{inc2}").json()["event"]

        class FakeSparkClient:
            def __init__(self, model_path="spark-drift:1.7b-q4", device="auto", base_url="http://127.0.0.1:11435", policy=None):
                self.model_name = model_path
                self.base_url = base_url
                self.policy = policy or {}
                self.details = {"family": "spark", "weight_sha256": "a" * 64}
                self.last_error = ""
                self.last_response = ""
                self.last_metrics = {"backend": "ollama", "model": model_path}

            def initialize(self) -> bool:
                return True

            def generate(self, prompt: str, **kwargs) -> str:
                captured_prompts.append(prompt)
                assert "response_schema" in kwargs
                text = json.dumps(
                    {
                        "confidence_score": 68,
                        "drift_detected": True,
                        "drift_type": "optical",
                        "root_cause": "跨帧同位异常簇持续重叠且清晰度下降，优先怀疑镜头固定污染。",
                        "disambiguation_summary": f"对比历史案例 {case_id}，跨帧高重叠排除随机来料划痕。",
                        "referenced_case_ids": [case_id, "fc-nonexistent999"],
                        "evidence": ["清晰度显著下降且跨帧空间重叠高", "即将越限"],
                        "recommendations": ["人工检查并擦拭前保护镜片"],
                        "urgency": "medium",
                        "alternative_causes": ["工装固定位置反光"],
                        "verification_steps": ["清洁镜片后单帧采样核对热力图是否消失"],
                        "requires_human_review": True,
                    },
                    ensure_ascii=False,
                )
                self.last_response = text
                return text

        monkeypatch.setattr("src.pipeline.SparkXClient", FakeSparkClient)
        station = client.app.state.station
        monkeypatch.setattr(
            station.models,
            "review_gate",
            lambda: {
                "operation": None,
                "connected": True,
                "name": "spark-drift:1.7b-q4",
                "endpoint": "http://127.0.0.1:11435",
                "validation": {"status": "passed"},
                "policy": station.models.policy,
            },
        )
        rev_resp = client.post(
            f"/api/sessions/{session}/incidents/{inc2}/review",
            json={"context": "夜班巡检发现镜片外侧有轻微水雾"},
        )
        assert rev_resp.status_code == 200, rev_resp.text

        # Wait for worker pool completion and poll into durable store.
        if station.monitor.pending is not None:
            station.monitor.pending.result(timeout=5)
        with station.lock:
            station.monitor.poll_review()

        bundle_after = client.get(f"/api/sessions/{session}/incidents/{inc2}").json()
        # Frozen incident snapshot MUST remain 100% unmutated!
        assert bundle_after["event"] == frozen_before
        review_payload = bundle_after["reviews"][-1]["payload"]
        assert review_payload["snapshot"] == frozen_before["payload"]["snapshot"]
        assert review_payload["review_recipe"]["id"] == "spark-spatial-cbr-v2"
        assert review_payload["similar_cases"][0]["case_id"] == case_id
        assert "空间语义证据" in captured_prompts[0]
        assert case_id in captured_prompts[0]
        # Evidence guard flags hallucinated case ID `fc-nonexistent999` and null TTD claim without altering answer!
        warnings = review_payload["evidence_warnings"]
        assert any("fc-nonexistent999" in w for w in warnings)
        assert any("min_ttd_seconds" in w for w in warnings)


def test_fault_case_remote_rbac_viewer_blocked_operator_allowed(tmp_path):
    accounts_db = tmp_path / "accounts.db"
    remote = RemoteAccess("k" * 48, "http://testserver", "alpha", accounts_db)
    remote.identity.save_user(
        UserDraft(username="viewer1", password="viewer-password-123", role="viewer", enabled=True)
    )
    remote.identity.save_user(
        UserDraft(username="op1", password="operator-password-123", role="operator", enabled=True)
    )
    app = create_app(tmp_path / "rbac.db", serve_frontend=False, remote=remote)
    with TestClient(app) as client:
        login_op = client.post(
            "/api/access/login",
            json={"username": "op1", "password": "operator-password-123"},
        )
        assert login_op.status_code == 200
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        session = client.get("/api/state").json()["session"]
        inc = client.post("/api/capture", json={"action": "bookmark"}).json()["id"]
        aid = _record_v2_assessment(client, session, inc)

        # Switch to viewer: GET allowed, POST fault-case forbidden (403).
        client.post("/api/access/logout")
        assert (
            client.post(
                "/api/access/login",
                json={"username": "viewer1", "password": "viewer-password-123"},
            ).status_code
            == 200
        )
        assert client.get("/api/fault-cases").status_code == 200
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc}/fault-case",
                json={"assessment_id": aid},
            ).status_code
            == 403
        )

        # Switch back to operator: POST fault-case succeeds (200).
        client.post("/api/access/logout")
        client.post(
            "/api/access/login",
            json={"username": "op1", "password": "operator-password-123"},
        )
        assert (
            client.post(
                f"/api/sessions/{session}/incidents/{inc}/fault-case",
                json={"assessment_id": aid},
            ).status_code
            == 200
        )


def test_review_v2_issue37_required_schema_compact_prompt_and_spatial_optical_guard():
    # 1. Frozen v1 prompt identity stays untouched.
    assert prompt_builder.prompt_recipe_sha256() == IDENTITIES["current_prompt"]

    # 2. ANALYSIS_SCHEMA_V2 strictly requires disambiguation_summary and referenced_case_ids.
    assert "disambiguation_summary" in review_v2.ANALYSIS_SCHEMA_V2["required"]
    assert "referenced_case_ids" in review_v2.ANALYSIS_SCHEMA_V2["required"]

    valid_answer = {
        "confidence_score": 70,
        "drift_detected": True,
        "drift_type": "optical",
        "root_cause": "跨帧固定热点持续重叠，优先排查镜头局部污渍。",
        "disambiguation_summary": "依据 spatial_iou=0.84 且连续 4 帧固定位置排除随机产品缺陷。",
        "referenced_case_ids": [],
        "evidence": ["spatial_iou=0.84", "active_mask_streak=4"],
        "recommendations": ["停机检查并清洁镜头前保护镜片"],
        "urgency": "medium",
        "alternative_causes": ["工装固定位置反光"],
        "verification_steps": ["清洁镜片后复拍确认热点是否消失"],
        "requires_human_review": True,
    }
    parsed = review_v2.ResponseParserV2.parse_drift_analysis(json.dumps(valid_answer, ensure_ascii=False))
    assert parsed["referenced_case_ids"] == []

    for missing_key in ("disambiguation_summary", "referenced_case_ids"):
        broken = {k: v for k, v in valid_answer.items() if k != missing_key}
        with pytest.raises(ValueError, match="Invalid model answer"):
            review_v2.ResponseParserV2.parse_drift_analysis(json.dumps(broken, ensure_ascii=False))

    # 3. Spatial persistence (spatial_iou >= 0.72 and streak >= 3) suppresses v1 optical false-positive warning.
    base_snapshot = {
        "frame": 42,
        "warmup": False,
        "window_count": 30,
        "current_metrics": {
            "image_quality": {"sharpness": 115.0, "brightness": 122.0, "contrast": 42.0, "noise_level": 4.0},
            "relative_changes": {"sharpness_change": -0.05, "brightness_change": 0.01, "contrast_change": 0.0, "noise_change": 0.1},
            "registration": {"shift_x": 0.4, "shift_y": -0.3, "response": 0.96},
            "consistency": {"ng_rate": 0.35, "confidence_mean": None},
        },
        "baseline": {
            "image_quality": {"sharpness": 121.0, "brightness": 121.0, "contrast": 42.0, "noise_level": 3.6},
            "consistency": {"ng_rate": 0.02, "confidence_mean": None},
        },
        "detection": {"status": "ok"},
        "detection_availability": {"unavailable": 0},
        "inspection_source": {"kind": "local_visual", "score_semantics": "anomaly_score"},
        "spatial_evidence": {
            "status": "ok",
            "source_kind": "padim",
            "background_p50": 5.2,
            "peak_to_median_ratio": 4.8,
            "exceed_area_ratio": 0.025,
            "edge_halo_ratio": 0.12,
            "top_clusters": [{"grid_cell": "top_left", "in_roi": True, "area_ratio": 0.025, "peak_score": 25.0, "elongation": 1.2}],
            "layer_decomposition": {"shallow_score": None, "deep_score": None, "shallow_to_deep_ratio": None},
            "cross_frame": {"spatial_iou": 0.84, "centroid_drift_norm": 0.01, "active_mask_streak": 4, "persistence_clue": "fixed_location_high_overlap"},
        },
        "forecasting": {"status": "warming_up", "series": {}, "distribution_shift": {"status": "warming_up", "metrics": {}}},
    }
    warnings_supported = review_v2.evidence_warnings(base_snapshot, valid_answer)
    assert not any("单一光学解释缺少观测支持" in w for w in warnings_supported)

    # Without sustained spatial overlap, v1 optical warning still fires.
    weak_spatial_snapshot = {
        **base_snapshot,
        "spatial_evidence": {
            **base_snapshot["spatial_evidence"],
            "cross_frame": {"spatial_iou": 0.20, "centroid_drift_norm": 0.35, "active_mask_streak": 1, "persistence_clue": "shifting"},
        },
    }
    warnings_unsupported = review_v2.evidence_warnings(weak_spatial_snapshot, valid_answer)
    assert any("单一光学解释缺少观测支持" in w for w in warnings_unsupported)

    # 4. Compact prompt trims null/inactive fields and marks detection.status != 'ok' as unavailable.
    prompt_text = review_v2.build_review_prompt(base_snapshot, "巡检无异常")
    compact_payload = review_v2.review_input_measurements(base_snapshot)
    assert len(prompt_text) < 1800
    assert "特征解耦" not in compact_payload["空间语义证据"]  # All-None layer_decomposition pruned
    assert "相似历史故障案例" not in compact_payload  # Empty cases pruned

    unavail_snapshot = {**base_snapshot, "detection": {"status": "unavailable"}, "detection_availability": {"unavailable": 0}}
    checks = review_v2.review_input_measurements(unavail_snapshot)["数值核对"]
    assert checks["检测不可用"] is True
    assert checks["NG可用"] is False
    assert checks["NG高于基线"] is None

