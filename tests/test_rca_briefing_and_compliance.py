"""Wave 7 Slices 36, 38 & 39: bounded read-only Agentic RCA tools, shift briefing & compliance audit ZIP."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import time
import zipfile

from fastapi.testclient import TestClient
import pytest

from compatibility_fixtures import OPERATOR_CONTEXT, SNAPSHOTS
from src.api.app import create_app
from src.compliance_audit import verify_compliance_audit_package
from src.llm import rca_tools, review_v2
from src.review_runtime import execute_review_snapshot


def test_rca_tools_whitelist_multimodal_pluggable_stub_and_review_v2_prompt_freeze(tmp_path: Path):
    with TestClient(create_app(tmp_path / "rca.db", False)) as client:
        # Trigger an optical incident so we have a real session + incident + frozen attachments
        assert client.post("/api/scenario", json={"scenario": "focus_change", "intensity": 0.9}).status_code == 200
        for _ in range(5):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200

        state = client.get("/api/state").json()
        session = state["session"]
        incidents = client.get(f"/api/sessions/{session}/incidents").json()
        assert len(incidents) >= 1
        inc_id = incidents[0]["id"]

        # 1. Default bounded RCA pack runs cleanly via GET
        resp = client.get(f"/api/sessions/{session}/incidents/{inc_id}/rca-tools?window_hours=12")
        assert resp.status_code == 200, resp.text
        pack = resp.json()
        assert pack["schema_version"] == "spark-rca-tools-v1"
        assert pack["read_only"] is True
        assert pack["incident_id"] == inc_id
        by_tool = {item["tool"]: item for item in pack["tool_results"]}
        trends = by_tool["query_recent_metric_trends"]
        assert trends["status"] == "ok"
        assert trends["sampled_frames"] >= 5
        assert trends["metrics"]["shift_pixels"]["status"] == "ok"
        # Reference residual demo produces confidence, NEVER misclassified as anomaly_score!
        assert trends["metrics"]["detection_confidence"]["status"] == "ok"
        assert trends["metrics"]["anomaly_score"]["status"] == "empty"
        assert by_tool["query_station_change_context"]["status"] == "ok"
        assert by_tool["inspect_crop_multimodal"]["status"] == "unavailable"
        assert by_tool["inspect_crop_multimodal"]["connected"] is False

        # Append a frame with real visual `metadata.result.anomaly_score` and verify it populates `anomaly_score`
        store = client.app.state.station.monitor.store
        store.append(
            session,
            "frame",
            time.time(),
            {
                "rule_report": {
                    "metrics": {
                        "image_quality": {"sharpness": 300.0, "brightness": 100.0},
                        "consistency": {"ng_rate": 0.1},
                        "image_drift": {"registration": {"shift_x": 3.0, "shift_y": 4.0, "response": 0.8}},
                    }
                },
                "inspection_source": {
                    "kind": "local_visual",
                    "producer": {"score_semantics": "anomaly_score"},
                },
                "detection": {
                    "status": "ok",
                    "confidence": None,
                    "metadata": {
                        "producer": {"score_semantics": "anomaly_score"},
                        "result": {"anomaly_score": 14.25},
                    },
                },
            },
        )
        trends_after = rca_tools.query_recent_metric_trends(store, session, window_hours=12)
        assert trends_after["metrics"]["anomaly_score"]["status"] == "ok"
        assert trends_after["metrics"]["anomaly_score"]["latest"] == 14.25
        assert trends_after["metrics"]["shift_pixels"]["latest"] == 5.0

        # A baseline reset occurring 0.5s AFTER the incident MUST NOT be reported as pre-incident change!
        ev_inc = store.event(session, inc_id)
        post_base_id = store.append(session, "baseline", ev_inc["created"] + 0.5, {"generation": 99, "note": "事后基线"})
        chg_ctx = rca_tools.query_station_change_context(
            store,
            session,
            before_utc=ev_inc["created"],
            before_event_id=inc_id,
        )
        assert all(c["event_id"] != post_base_id for c in chg_ctx["recent_changes"])

        # 2. Unauthorized tool name is rejected with HTTP 422
        bad = client.get(
            f"/api/sessions/{session}/incidents/{inc_id}/rca-tools?tools=run_shell_command"
        )
        assert bad.status_code == 422

        # 3. Pluggable MultimodalCropInspector protocol works when injected
        class _DummyInspector:
            name = "compact-edge-vlm-fixture"

            def inspect_crop(self, *, crop_spec: dict, session: str, incident_id: int) -> dict:
                return {"summary": "局部焊盘表面高反光候选", "crop_w": crop_spec["crop_rect_px"][2]}

        store = client.app.state.station.monitor.store
        ev = store.event(session, inc_id)
        plugged = rca_tools.execute_bounded_rca_tools(
            store,
            ev["payload"]["snapshot"],
            session=session,
            incident_id=inc_id,
            requested_tools=["inspect_crop_multimodal"],
            multimodal_inspector=_DummyInspector(),
        )
        assert plugged["tool_results"][0]["status"] == "ok"
        assert plugged["tool_results"][0]["provider"] == "compact-edge-vlm-fixture"

        # 4. `spark-spatial-cbr-v2` prompt bytes stay 100% unchanged when `execute_review_snapshot` attaches `rca_tools`
        snap = deepcopy(SNAPSHOTS["external"])
        expected_prompt = review_v2.build_review_prompt(snap, OPERATOR_CONTEXT, similar_cases=[])

        class _FakeClient:
            def __init__(self, model, base_url=None, policy=None):
                self.policy = policy or {}
                self.last_response = ""
                self.last_metrics = {"elapsed_ms": 12.0}

            def generate(self, prompt, **kwargs):
                assert prompt == expected_prompt
                return json.dumps(
                    {
                        "drift_detected": True,
                        "drift_type": "optical",
                        "confidence_score": 68,
                        "urgency": "medium",
                        "requires_human_review": True,
                        "root_cause": "镜头局部污染或轻微失焦候选",
                        "disambiguation_summary": "依据清晰度下降与跨帧趋势消歧。",
                        "referenced_case_ids": [],
                        "alternative_causes": ["环境振动"],
                        "evidence": ["清晰度显著下降"],
                        "verification_steps": ["检查镜头表面"],
                        "recommendations": ["清洁镜头后复测"],
                    },
                    ensure_ascii=False,
                )

        import threading

        from src.review_runtime import _stash_review_aux

        _stash_review_aux(snap, [], pack)
        review_res = execute_review_snapshot(
            snap,
            OPERATOR_CONTEXT,
            "spark-drift:1.7b-q4",
            "http://127.0.0.1:11434",
            client_cls=_FakeClient,
            lock=threading.Lock(),
            failure_cls=RuntimeError,
        )
        assert review_res["rca_tools"]["schema_version"] == "spark-rca-tools-v1"
        assert review_res["prompt"] == expected_prompt


def test_shift_briefing_episode_clustering_barriers_and_compliance_audit_tamper_detection(
    tmp_path: Path,
):
    with TestClient(create_app(tmp_path / "compliance.db", False)) as client:
        # Episode 1: optical drift under baseline B1
        assert client.post("/api/scenario", json={"scenario": "focus_change", "intensity": 0.9}).status_code == 200
        for _ in range(5):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200

        state1 = client.get("/api/state").json()
        session = state1["session"]
        inc_list_1 = client.get(f"/api/sessions/{session}/incidents").json()
        inc1_id = inc_list_1[0]["id"]

        # Record structured human assessment on incident 1
        ass_resp = client.post(
            f"/api/sessions/{session}/incidents/{inc1_id}/assessment",
            json={
                "outcome": "confirmed_change",
                "note": "核实镜头表面微尘，已擦拭清洁",
                "product_verdict": "ok",
                "drift_verdict": "drift",
                "disposition_action": {
                    "action": "clean_optics",
                    "note": "无尘布清洁前组镜片",
                    "performed_at": "2026-12-05T08:00:00Z",
                },
                "recovery_observation": {
                    "status": "recovered",
                    "note": "清晰度恢复正常",
                    "observed_at": "2026-12-05T08:05:00Z",
                    "evidence": [],
                },
            },
        )
        assert ass_resp.status_code == 200

        # Trigger simulated manual line stop & reset so `line_commands` chain is populated
        assert client.post("/api/line-control/stop", json={"reason": "班次点检模拟停线验证"}).status_code == 200
        assert client.post("/api/line-control/reset", json={"note": "点检完成恢复模拟运行"}).status_code == 200

        # Clear scenario, rebuild baseline B2 (context barrier!), then trigger a new optical incident
        assert client.post("/api/scenario", json={"scenario": "none", "intensity": 0.0}).status_code == 200
        assert client.post("/api/baseline", json={"count": 12, "note": "擦镜后重建基线"}).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "focus_change", "intensity": 0.85}).status_code == 200
        for _ in range(5):
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200

        # 1. Verify Shift Handover Briefing separates episodes across baseline barrier!
        briefing_resp = client.get(f"/api/shift-briefing?session={session}&hours=8")
        assert briefing_resp.status_code == 200, briefing_resp.text
        briefing = briefing_resp.json()
        assert briefing["totals"]["incidents"] == 2
        assert briefing["totals"]["episodes"] == 2  # Never merged across B1 -> B2 baseline reset!
        assert briefing["totals"]["assessed"] == 1
        assert briefing["totals"]["pending_assessment"] == 1
        assert briefing["totals"]["line_commands_total"] >= 2
        assert briefing["provenance_summary"]["contains_synthetic"] is True
        assert len(briefing["briefing_sha256"]) == 64
        assert any(t["kind"] == "pending_human_assessment" for t in briefing["handoff_todos"])

        # 2. Download full-session Compliance Audit Package ZIP and verify cryptographic integrity
        audit_resp = client.get(f"/api/sessions/{session}/audit-package")
        assert audit_resp.status_code == 200
        assert audit_resp.headers["content-type"] == "application/zip"
        full_zip = tmp_path / "full-audit.zip"
        full_zip.write_bytes(audit_resp.content)

        manifest = verify_compliance_audit_package(full_zip)
        assert manifest["format"] == "spark-compliance-audit-v1"
        assert manifest["counts"]["incidents"] == 2
        assert manifest["counts"]["human_records"] >= 1
        assert manifest["counts"]["line_commands"] >= 2
        assert manifest["counts"]["attachment_blobs"] >= 3
        assert manifest["compliance_boundaries"]["simulated_line_control_only"] is True
        assert manifest["compliance_boundaries"]["physical_plc_connected"] is False

        # 3. Single-incident filtered Compliance Audit Package also verifies cleanly
        single_resp = client.get(f"/api/sessions/{session}/audit-package?incident_id={inc1_id}")
        assert single_resp.status_code == 200
        single_zip = tmp_path / "single-audit.zip"
        single_zip.write_bytes(single_resp.content)
        single_manifest = verify_compliance_audit_package(single_zip)
        assert single_manifest["incident_filter"] == inc1_id
        assert single_manifest["counts"]["incidents"] == 1

        # 5. Synthetic dataset replay (`source='dataset'`, `synthetic=True`, `injected=False`) MUST be flagged synthetic in both briefing & audit!
        store = client.app.state.station.monitor.store
        synth_replay_session = "synth-dataset-replay-1"
        base_ev = store.events(session, kind="incident")[0]
        replay_payload = {
            **deepcopy(base_ev["payload"]),
            "source": "dataset",
            "synthetic": True,
            "injected": False,
            "sample": {"id": "s-01", "origin": "synthetic", "perturbation": "none"},
        }
        store.append(synth_replay_session, "incident", time.time(), replay_payload)
        replay_brief = client.get(f"/api/shift-briefing?session={synth_replay_session}&hours=8").json()
        assert replay_brief["provenance_summary"]["contains_synthetic"] is True
        assert replay_brief["provenance_summary"]["synthetic_incidents"] == 1
        assert replay_brief["episodes"][0]["provenance_domain"] == "synthetic"

        replay_audit_zip = tmp_path / "replay-audit.zip"
        replay_audit_zip.write_bytes(
            client.get(f"/api/sessions/{synth_replay_session}/audit-package").content
        )
        replay_manifest = verify_compliance_audit_package(replay_audit_zip)
        assert replay_manifest["provenance_summary"]["contains_synthetic"] is True
        assert replay_manifest["provenance_summary"]["synthetic_or_perturbed_incidents"] == 1

        # 6. Cross-shift carryover (>10h old unresolved incident & unconfirmed line command) stays in `handoff_todos`
        #    AND `briefing_sha256` changes when line command status changes from `pending` to `unknown`!
        carry_sess = "carryover-shift-test"
        now_ts = time.time()
        old_inc_id = store.append(
            carry_sess,
            "incident",
            now_ts - 10 * 3600,
            {**deepcopy(base_ev["payload"]), "source": "camera", "synthetic": False, "injected": False},
        )
        with store.connect() as db:
            db.execute(
                "INSERT INTO line_commands(id,created,session,command,result,error) VALUES(?,?,?,?,?,?)",
                ("cmd-old-1", now_ts - 10 * 3600, carry_sess, json.dumps({"action": "stop", "trigger": "manual"}), "pending", ""),
            )
            db.execute(
                "INSERT INTO line_commands(id,created,session,command,result,error) VALUES(?,?,?,?,?,?)",
                ("cmd-win-1", now_ts - 3600, carry_sess, json.dumps({"action": "stop", "trigger": "auto"}), "pending", ""),
            )
        b_before = client.get(
            f"/api/shift-briefing?session={carry_sess}&start_utc={now_ts - 8 * 3600}&end_utc={now_ts}"
        ).json()
        assert any(t.get("carryover") and t.get("incident_id") == old_inc_id for t in b_before["handoff_todos"])
        assert any(t.get("carryover") and t.get("command_id") == "cmd-old-1" for t in b_before["handoff_todos"])

        with store.connect() as db:
            db.execute("UPDATE line_commands SET result='unknown', error='timeout' WHERE id='cmd-win-1'")
        b_after = client.get(
            f"/api/shift-briefing?session={carry_sess}&start_utc={now_ts - 8 * 3600}&end_utc={now_ts}"
        ).json()
        assert b_after["briefing_sha256"] != b_before["briefing_sha256"]

        # 6b. >100 pre-window carryover open incidents and >50 carryover line commands are NEVER silently truncated!
        large_carry_sess = "carryover-no-truncation-test"
        for idx in range(105):
            store.append(
                large_carry_sess,
                "incident",
                now_ts - 12 * 3600 + idx,
                {**deepcopy(base_ev["payload"]), "frame": idx + 1, "source": "camera", "synthetic": False, "injected": False},
            )
        with store.connect() as db:
            for idx in range(55):
                db.execute(
                    "INSERT INTO line_commands(id,created,session,command,result,error) VALUES(?,?,?,?,?,?)",
                    (f"carry-cmd-{idx:03d}", now_ts - 11 * 3600 + idx, large_carry_sess, json.dumps({"action": "stop", "trigger": "auto"}), "unknown", ""),
                )
        b_large = client.get(
            f"/api/shift-briefing?session={large_carry_sess}&start_utc={now_ts - 8 * 3600}&end_utc={now_ts}"
        ).json()
        pending_ass_todos = [t for t in b_large["handoff_todos"] if t["kind"] == "pending_human_assessment" and t.get("carryover")]
        carry_cmd_todos = [t for t in b_large["handoff_todos"] if t["kind"] == "unconfirmed_line_command" and t.get("carryover")]
        assert len(pending_ass_todos) == 105
        assert len(carry_cmd_todos) == 55
        assert b_large["totals"]["handoff_todo_count"] == len(b_large["handoff_todos"])

        # 7. Retired adapted visual catalog asset preserves lineage in `models-and-adaptations.json`!
        cat = client.app.state.station.vision_catalog
        cat.retired["ret-001"] = {
            "retirement_id": "ret-001",
            "removed": now_ts - 100,
            "files_present": False,
            "asset": {
                "id": "e" * 64,
                "name": "已回收派生记忆库",
                "method": "dense-patch-memory-v1",
                "method_sha256": "f" * 64,
                "mode": "raw",
                "file_status": "missing",
                "parent_model_id": "d" * 64,
                "adaptation": {"incident_id": 1, "added_patches": 12},
            },
        }
        ret_zip = tmp_path / "retired-lineage-audit.zip"
        ret_zip.write_bytes(client.get(f"/api/sessions/{session}/audit-package").content)
        verify_compliance_audit_package(ret_zip)
        with zipfile.ZipFile(ret_zip, "r") as zf:
            models_doc = json.loads(zf.read("models-and-adaptations.json").decode("utf-8"))
        retired_items = [x for x in models_doc["vision_catalog_lineage"] if x.get("lifecycle_state") == "retired"]
        assert len(retired_items) == 1
        assert retired_items[0]["id"] == "e" * 64
        assert retired_items[0]["parent_model_id"] == "d" * 64

        # 4. Tampering with any file inside the audit ZIP is immediately caught by `verify_compliance_audit_package`!
        tampered_zip = tmp_path / "tampered-audit.zip"
        with zipfile.ZipFile(full_zip, "r") as src_zf, zipfile.ZipFile(tampered_zip, "w") as dst_zf:
            for item in src_zf.infolist():
                raw = src_zf.read(item.filename)
                if item.filename == "human-assessments-and-signatures.json":
                    raw = raw + b" "
                dst_zf.writestr(item.filename, raw)
        with pytest.raises(ValueError, match="字节数不匹配|SHA-256"):
            verify_compliance_audit_package(tampered_zip)

        # Adding an undeclared extra file inside the ZIP is also rejected
        extra_zip = tmp_path / "extra-audit.zip"
        with zipfile.ZipFile(full_zip, "r") as src_zf, zipfile.ZipFile(extra_zip, "w") as dst_zf:
            for item in src_zf.infolist():
                dst_zf.writestr(item.filename, src_zf.read(item.filename))
            dst_zf.writestr("undeclared.txt", b"injected")
        with pytest.raises(ValueError, match="未声明文件"):
            verify_compliance_audit_package(extra_zip)
