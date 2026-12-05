"""Wave 7 Slices 35 & 37: Fleet cross-station differential diagnostics and canary rollout orchestration."""

from __future__ import annotations

import json
from pathlib import Path
import time

import cv2
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from src.fleet import create_fleet
from src.fleet_diagnostics import compute_differential_observations, summarize_station_telemetry
from src.inspection import advanced_visual, vision_model
from src.datasets import file_digest
from src.remote_access import RemoteAccess
from src.remote_identity import IdentityStore, UserDraft


def _make_station_state(
    station_id: str,
    *,
    source: str = "camera",
    synthetic: bool = False,
    injected: bool = False,
    has_baseline: bool = True,
    alert_active: bool = False,
    drift_type: str = "none",
    sharpness_cur: float = 500.0,
    sharpness_base: float = 500.0,
    shift_x: float = 0.3,
    shift_y: float = 0.2,
    reg_response: float = 0.85,
    ng_rate_cur: float = 0.02,
    ng_rate_base: float = 0.02,
    capture_error: str = "",
    line_state: str = "running",
    model_name: str = "spark-drift:1.7b-q4",
    model_connected: bool = True,
) -> dict:
    return {
        "station": {"id": station_id},
        "source": source,
        "frame_count": 42,
        "capture_error": capture_error,
        "context": {"regime_id": "pcb-standard"},
        "baseline": (
            {
                "generation": 1,
                "image_quality": {"sharpness": sharpness_base, "brightness": 110.0},
                "consistency": {"ng_rate": ng_rate_base},
            }
            if has_baseline
            else None
        ),
        "alert": {
            "active": alert_active,
            "episode": {"drift_types": [drift_type]} if alert_active else None,
        },
        "latest": {
            "synthetic": synthetic,
            "injected": injected,
            "rule_report": {
                "drift_type": drift_type,
                "drift_detected": alert_active,
                "metrics": {
                    "image_quality": {"sharpness": sharpness_cur, "brightness": 110.0},
                    "consistency": {"ng_rate": ng_rate_cur},
                    "image_drift": {
                        "drift_detected": drift_type in ("optical", "illumination", "mechanical"),
                        "registration": {"shift_x": shift_x, "shift_y": shift_y, "response": reg_response},
                    },
                },
            },
        },
        "vision_runtime": {"status": "ready", "model_id": "a" * 64, "error": ""},
        "line_control": {"state": line_state},
        "model": {"name": model_name, "connected": model_connected},
    }


def test_differential_distinguishes_single_station_local_fault_from_synchronized_batch_shift():
    # Case 1: Station A has optical blur while B and C are clean -> single_station_local_anomaly
    st_a = summarize_station_telemetry(
        {"id": "a", "name": "工位 A", "enabled": True},
        state=_make_station_state("a", alert_active=True, drift_type="optical", sharpness_cur=120.0),
        forecasting=None,
    )
    st_b = summarize_station_telemetry(
        {"id": "b", "name": "工位 B", "enabled": True},
        state=_make_station_state("b"),
        forecasting=None,
    )
    st_c = summarize_station_telemetry(
        {"id": "c", "name": "工位 C", "enabled": True},
        state=_make_station_state("c"),
        forecasting=None,
    )
    res_local = compute_differential_observations([st_a, st_b, st_c])
    kinds_local = {o["kind"] for o in res_local["observations"]}
    assert "single_station_local_anomaly" in kinds_local
    assert "synchronized_upstream_or_batch_shift" not in kinds_local
    assert all(o["is_observational_clue"] is True for o in res_local["observations"])

    # Case 2: Stations A and B both have clean physical imaging, NG rate unchanged, but real nested `anomaly_score.psi` rises!
    st_a_batch = summarize_station_telemetry(
        {"id": "a", "name": "工位 A", "enabled": True},
        state=_make_station_state("a", alert_active=False, drift_type="none", ng_rate_cur=0.03),
        forecasting={"distribution_shift": {"metrics": {"anomaly_score": {"psi": 0.42, "mmd2": 0.08}}}},
    )
    st_b_batch = summarize_station_telemetry(
        {"id": "b", "name": "工位 B", "enabled": True},
        state=_make_station_state("b", alert_active=False, drift_type="none", ng_rate_cur=0.03),
        forecasting={"distribution_shift": {"metrics": {"anomaly_score": {"psi": 0.31, "mmd2": 0.06}}}},
    )
    res_batch = compute_differential_observations([st_a_batch, st_b_batch, st_c])
    batch_obs = next(
        o for o in res_batch["observations"] if o["kind"] == "synchronized_upstream_or_batch_shift"
    )
    assert batch_obs["affected_stations"] == ["a", "b"]
    assert batch_obs["peer_stations"] == ["c"]

    # Case 3: Registration `shift_x`/`shift_y` + `response` triggers single-station imaging anomaly
    st_shift = summarize_station_telemetry(
        {"id": "a", "name": "工位 A", "enabled": True},
        state=_make_station_state("a", shift_x=5.0, shift_y=4.5, reg_response=0.65),
        forecasting={"series": {"sharpness": {"envelope": {"time_to_threshold": {"T_mid_seconds": 180.0}}}}},
    )
    assert st_shift["imaging"]["degraded"] is True
    assert st_shift["imaging"]["shift_pixels"] == pytest.approx(6.727, rel=1e-2)
    assert st_shift["imaging"]["min_ttd_seconds"] == 180.0


def test_differential_excludes_offline_and_isolates_synthetic_vs_real_cohorts():
    real_only_one = summarize_station_telemetry(
        {"id": "r1", "name": "真实工位 1", "enabled": True},
        state=_make_station_state("r1", source="camera", alert_active=True, drift_type="product", ng_rate_cur=0.35),
        forecasting=None,
    )
    synth_dataset_replay = summarize_station_telemetry(
        {"id": "s1", "name": "合成数据集回放", "enabled": True},
        state=_make_station_state(
            "s1",
            source="dataset",
            synthetic=True,
            alert_active=True,
            drift_type="product",
            ng_rate_cur=0.35,
        ),
        forecasting=None,
    )
    perturbed_camera = summarize_station_telemetry(
        {"id": "p1", "name": "叠加软件扰动相机", "enabled": True},
        state=_make_station_state("p1", source="camera", injected=True),
        forecasting=None,
    )
    assert synth_dataset_replay["provenance_cohort"] == "synthetic_demo"
    assert perturbed_camera["provenance_cohort"] == "synthetic_demo"

    # Synthetic station must read `synthetic_or_perturbed` override rate, NEVER masked by historical 0% `production`!
    mixed_history_synth = summarize_station_telemetry(
        {"id": "s2", "name": "切换合成回放工位", "enabled": True},
        state=_make_station_state("s2", source="dataset", synthetic=True),
        forecasting={
            "override_stats": {
                "production": {"paired_count": 50, "override_rate": 0.0, "scope_count": 50},
                "cohorts": {
                    "synthetic_or_perturbed": {"paired_count": 3, "override_rate": 1.0, "scope_count": 3},
                    "demo_proxy": {"paired_count": 0, "override_rate": None, "scope_count": 0},
                },
            }
        },
    )
    assert mixed_history_synth["detection"]["override_rate"] == 1.0
    assert mixed_history_synth["detection"]["evaluated_incidents"] == 3
    offline_st = summarize_station_telemetry(
        {"id": "off", "name": "离线工位", "enabled": True},
        state=None,
        forecasting=None,
    )
    res = compute_differential_observations([real_only_one, synth_dataset_replay, offline_st])
    assert res["coverage"]["offline_stations"] == 1
    assert res["coverage"]["calibrated_online_stations"] == 2
    kinds = [o["kind"] for o in res["observations"]]
    assert "partial_station_coverage" in kinds
    # Even though 2 stations are online, 1 is real and 1 is synthetic -> NEVER merged into a 2-station batch shift!
    assert "synchronized_upstream_or_batch_shift" not in kinds
    assert kinds.count("insufficient_peer_denominator") == 2


def test_fleet_canary_rollout_advance_halt_restart_pause_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for sid in ("a", "b", "c"):
        (tmp_path / f"{sid}.key").write_text(sid * 48, encoding="utf-8")
    config = tmp_path / "fleet.json"
    config.write_text(
        json.dumps(
            {
                "stations": [
                    {"id": sid, "name": f"工位 {sid.upper()}", "endpoint": f"http://{sid}", "token_file": f"{sid}.key"}
                    for sid in ("a", "b", "c")
                ]
            }
        ),
        encoding="utf-8",
    )
    accounts = IdentityStore(tmp_path / "accounts.sqlite")
    pw = "CorrectHorseBattery99!"
    accounts.save_user(UserDraft(username="admin", password=pw, role="admin"))
    accounts.save_user(UserDraft(username="viewer", password=pw, role="viewer"))

    # Mock edge stateful responses for a, b, c
    edge_models = {"a": "spark-drift:1.7b-q4", "b": "spark-drift:1.7b-q4", "c": "spark-drift:1.7b-q4"}
    edge_tasks: dict[str, dict] = {}
    edge_override: dict[str, float] = {"a": 0.05, "b": 0.05, "c": 0.05}
    edge_capture_err: dict[str, str] = {"a": "", "b": "", "c": ""}
    forecasting_503_on: set[str] = set()
    seen_override_since: list[str] = []
    fail_switch_on: set[str] = set()

    def transport(request: httpx.Request) -> httpx.Response:
        sid = request.url.host
        hdrs = {"x-spark-station-id": sid, "x-spark-protocol": "1"}
        path = request.url.path
        if path == "/api/health":
            return httpx.Response(200, headers=hdrs, json={"status": "ok", "protocol": "1", "station_id": sid})
        if path == "/api/state":
            return httpx.Response(
                200,
                headers=hdrs,
                json=_make_station_state(
                    sid,
                    capture_error=edge_capture_err[sid],
                    model_name=edge_models[sid],
                    model_connected=True,
                ),
            )
        if path == "/api/forecasting":
            if sid in forecasting_503_on:
                return httpx.Response(503, headers=hdrs, json={"detail": "forecasting unavailable"})
            since_param = request.url.params.get("override_since_utc")
            if since_param is not None:
                seen_override_since.append(sid)
            return httpx.Response(
                200,
                headers=hdrs,
                json={
                    "status": "ok",
                    "override_stats": {
                        "window_start_utc": float(since_param) if since_param is not None else None,
                        "production": {
                            "override_rate": edge_override[sid],
                            "paired_count": 4,
                            "unreviewed_count": 0,
                        },
                        "cohorts": {},
                    },
                },
            )
        if path.startswith("/api/model/tasks/"):
            tid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, headers=hdrs, json=edge_tasks[tid])
        if path in ("/api/model/switch", "/api/model/rollback"):
            action = path.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode("utf-8") or "{}")
            target = body.get("name")
            tid = (sid + "0" * 32)[:32]
            if sid in fail_switch_on and action == "switch":
                edge_tasks[tid] = {
                    "id": tid,
                    "action": action,
                    "target": target,
                    "status": "failed",
                    "error": "推理自检未通过",
                    "finished": time.time(),
                }
            else:
                edge_models[sid] = target or "spark-drift:1.7b-q4"
                edge_tasks[tid] = {
                    "id": tid,
                    "action": action,
                    "target": target,
                    "status": "succeeded",
                    "stage": "switched",
                    "finished": time.time(),
                }
            return httpx.Response(202, headers=hdrs, json={"task_id": tid})
        return httpx.Response(404, headers=hdrs, json={"detail": "not found"})

    def make_gateway():
        access = RemoteAccess("g" * 48, "http://testserver", identity_path=tmp_path / "accounts.sqlite")
        return create_fleet(config, access, httpx.MockTransport(transport))

    # 1. Viewer can read `/api/fleet/diagnostics` but is forbidden from `/api/fleet/canary`
    with TestClient(make_gateway()) as viewer_hub:
        assert viewer_hub.post("/api/access/login", json={"username": "viewer", "password": pw}).status_code == 200
        assert viewer_hub.get("/api/fleet/diagnostics").status_code == 200
        assert viewer_hub.get("/api/fleet/canary").status_code == 403
        assert viewer_hub.post("/api/fleet/canary", json={}).status_code == 403

    # 2. Admin runs full canary rollout: Stage 0 (a) -> evaluate -> advance Stage 1 (b, c) -> evaluate -> succeeded
    with TestClient(make_gateway()) as hub:
        assert hub.post("/api/access/login", json={"username": "admin", "password": pw}).status_code == 200
        created = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:4b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b", "c"],
                "batch_size": 2,
                "rollback_target": "spark-drift:1.7b-q4",
            },
        )
        assert created.status_code == 200, created.text
        rid = created.json()["id"]
        assert edge_models["b"] == "spark-drift:1.7b-q4"  # Not touched before canary gate!

        # Cannot advance before evaluate passes
        assert hub.post(f"/api/fleet/canary/{rid}/advance", json={}).status_code == 409

        # Wait briefly for background worker on TestClient loop and evaluate Stage 0
        # First verify that 503 on `/api/forecasting` blocks `canary_ready` (`waiting_for_telemetry`)!
        forecasting_503_on.add("a")
        time.sleep(0.1)
        eval_503 = hub.post(f"/api/fleet/canary/{rid}/evaluate", json={}).json()
        assert eval_503["status"] == "canary_running"
        assert eval_503["stages"][0]["evaluation"]["gate"] == "waiting_for_telemetry"
        assert hub.post(f"/api/fleet/canary/{rid}/advance", json={}).status_code == 409
        forecasting_503_on.discard("a")

        eval0 = hub.post(f"/api/fleet/canary/{rid}/evaluate", json={}).json()
        assert eval0["status"] == "canary_ready"
        assert "a" in seen_override_since

        adv = hub.post(f"/api/fleet/canary/{rid}/advance", json={}).json()
        assert adv["status"] == "batch_running"
        assert adv["current_stage"] == 1
        time.sleep(0.1)
        eval1 = hub.post(f"/api/fleet/canary/{rid}/evaluate", json={}).json()
        assert eval1["status"] == "succeeded"
        assert edge_models == {"a": "spark-drift:4b-q4", "b": "spark-drift:4b-q4", "c": "spark-drift:4b-q4"}

        # 3. Override-rate spike on canary station automatically halts rollout (`halted_attention`) and allows 1-click rollback
        edge_override["a"] = 0.65
        created2 = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:1.7b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b", "c"],
                "batch_size": 1,
                "rollback_target": "spark-drift:4b-q4",
                "max_override_rate": 0.35,
            },
        ).json()
        rid2 = created2["id"]
        time.sleep(0.1)
        halted = hub.post(f"/api/fleet/canary/{rid2}/evaluate", json={}).json()
        assert halted["status"] == "halted_attention"
        assert halted["stages"][1]["status"] == "blocked"
        assert hub.post(f"/api/fleet/canary/{rid2}/advance", json={}).status_code == 409

        rolled = hub.post(f"/api/fleet/canary/{rid2}/rollback", json={"note": "推翻率超限回滚"}).json()
        assert rolled["status"] == "rolled_back"
        assert rolled["rollback"]["dispatched_stations"] == ["a"]
        time.sleep(0.1)
        assert edge_models["a"] == "spark-drift:4b-q4"

        # 3b. Station registration revision change blocks rollback from silently targeting a new endpoint!
        edge_override["a"] = 0.70
        created_rev = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:1.7b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b"],
                "batch_size": 1,
                "rollback_target": "spark-drift:4b-q4",
            },
        ).json()
        rid_rev = created_rev["id"]
        time.sleep(0.1)
        assert hub.post(f"/api/fleet/canary/{rid_rev}/evaluate", json={}).json()["status"] == "halted_attention"

        # Admin edits station A (bumping revision 1 -> 2)
        reg_a = next(s for s in hub.get("/api/fleet/registry").json()["stations"] if s["id"] == "a")
        assert (
            hub.put("/api/fleet/stations/a", json={**reg_a, "name": "工位 A 新登记"}).status_code == 200
        )
        rolled_rev = hub.post(f"/api/fleet/canary/{rid_rev}/rollback", json={}).json()
        assert rolled_rev["rollback"]["dispatched_stations"] == []
        assert rolled_rev["rollback"]["skipped_attention_stations"][0]["station_id"] == "a"
        assert "登记版本已变更" in rolled_rev["rollback"]["skipped_attention_stations"][0]["reason"]

        # 3c. Concurrent `abort` cannot be overwritten by a stale `save_if_revision`!
        from src.fleet_canary import CanaryStateConflict

        store = hub.app.state.fleet_canary
        edge_override["a"] = 0.05
        created_race = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:4b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b"],
                "batch_size": 1,
            },
        ).json()
        rid_race = created_race["id"]
        time.sleep(0.1)
        stale_snapshot = store.get(rid_race)
        assert hub.post(f"/api/fleet/canary/{rid_race}/abort", json={"note": "并发终止"}).status_code == 200
        stale_snapshot["status"] = "canary_ready"
        with pytest.raises(CanaryStateConflict):
            store.transition_with_jobs(
                rid_race,
                expected_revision=stale_snapshot["revision"],
                expected_status="canary_running",
                station_ids=["b"],
                action="switch",
                target="spark-drift:4b-q4",
                actor="admin",
                apply_fn=lambda rec, jobs_created: rec,
            )
        # Ensure zero orphaned queued jobs were left behind for station B!
        b_jobs = [j for j in hub.get("/api/fleet/jobs").json()["items"] if j["station_id"] == "b" and j["status"] == "queued"]
        assert b_jobs == []
        assert store.get(rid_race)["status"] == "aborted"

        # 3d. Post-verification fault on Stage 0 canary blocks `advance` and halts rollout!
        created_deg = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:4b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b"],
                "batch_size": 1,
            },
        ).json()
        rid_deg = created_deg["id"]
        time.sleep(0.1)
        assert hub.post(f"/api/fleet/canary/{rid_deg}/evaluate", json={}).json()["status"] == "canary_ready"
        edge_capture_err["a"] = "相机断流超时"
        assert hub.post(f"/api/fleet/canary/{rid_deg}/advance", json={}).status_code == 409
        assert store.get(rid_deg)["status"] == "halted_attention"
        edge_capture_err["a"] = ""

        # 4. Start an active rollout, close gateway, reopen -> paused_interrupted without auto-resending!
        edge_override["a"] = 0.05
        created3 = hub.post(
            "/api/fleet/canary",
            json={
                "action": "switch",
                "target": "spark-drift:1.7b-q4",
                "canary_station_id": "a",
                "remaining_stations": ["b"],
                "batch_size": 1,
            },
        ).json()
        rid3 = created3["id"]
        time.sleep(0.1)
        assert hub.post(f"/api/fleet/canary/{rid3}/evaluate", json={}).json()["status"] == "canary_ready"

    # Gateway restarts while `rid3` was `canary_ready`: must become `paused_interrupted` and never touch `b`!
    with TestClient(make_gateway()) as hub_after_restart:
        assert hub_after_restart.post("/api/access/login", json={"username": "admin", "password": pw}).status_code == 200
        items = hub_after_restart.get("/api/fleet/canary").json()["items"]
        restarted = next(x for x in items if x["id"] == rid3)
        assert restarted["status"] == "paused_interrupted"
        assert edge_models["b"] == "spark-drift:4b-q4"


def test_differential_missing_latest_observation_and_canary_strict_evidence_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Stations right after baseline establishment (`baseline` present, `latest=None`) MUST report insufficient observation, NOT nominal!
    empty_a = summarize_station_telemetry(
        {"id": "a", "name": "工位 A", "enabled": True},
        state={**_make_station_state("a"), "latest": None},
        forecasting=None,
    )
    empty_b = summarize_station_telemetry(
        {"id": "b", "name": "工位 B", "enabled": True},
        state={**_make_station_state("b"), "latest": None},
        forecasting=None,
    )
    assert empty_a["has_baseline"] is True
    assert empty_a["has_latest_observation"] is False
    empty_res = compute_differential_observations([empty_a, empty_b])
    empty_kinds = [o["kind"] for o in empty_res["observations"]]
    assert "insufficient_current_observation" in empty_kinds
    assert "cohort_nominal" not in empty_kinds
    # 1b. Two stations with `latest.detection.status = 'timeout'` MUST be flagged degraded, NEVER `cohort_nominal`!
    det_timeout_a = summarize_station_telemetry(
        {"id": "a", "name": "工位 A", "enabled": True},
        state={
            **_make_station_state("a"),
            "latest": {**_make_station_state("a")["latest"], "detection": {"status": "timeout", "error": "推理超时"}},
        },
        forecasting=None,
    )
    det_timeout_b = summarize_station_telemetry(
        {"id": "b", "name": "工位 B", "enabled": True},
        state={
            **_make_station_state("b"),
            "latest": {**_make_station_state("b")["latest"], "detection": {"status": "error", "error": "配准失败"}},
        },
        forecasting=None,
    )
    assert det_timeout_a["runtime"]["degraded"] is True
    assert det_timeout_a["runtime"]["latest_detection_status"] == "timeout"
    timeout_res = compute_differential_observations([det_timeout_a, det_timeout_b])
    assert "cohort_nominal" not in [o["kind"] for o in timeout_res["observations"]]

    # 1c. `reference_residual_demo` on a synthetic station selects `demo_proxy` (not masked by historical `synthetic_or_perturbed`)!
    demo_proxy_synth = summarize_station_telemetry(
        {"id": "dp", "name": "演示代理工位", "enabled": True},
        state={**_make_station_state("dp", source="synthetic", synthetic=True), "inspection_source": {"kind": "reference_residual_demo"}},
        forecasting={
            "override_stats": {
                "production": {"paired_count": 0, "override_rate": None, "scope_count": 0},
                "cohorts": {
                    "synthetic_or_perturbed": {"paired_count": 10, "override_rate": 0.0, "unreviewed_count": 0, "scope_count": 10},
                    "demo_proxy": {"paired_count": 2, "override_rate": 1.0, "unreviewed_count": 1, "scope_count": 3},
                },
            }
        },
    )
    assert demo_proxy_synth["detection"]["override_rate"] == 1.0
    assert demo_proxy_synth["detection"]["unreviewed_incidents"] == 1

    # 2. Canary strict gates: insufficient_count, conflict_count, distribute-vision active load check, and station_revision check!
    for sid in ("a", "b"):
        (tmp_path / f"{sid}.key").write_text(sid * 48, encoding="utf-8")
    config = tmp_path / "fleet.json"
    config.write_text(
        json.dumps(
            {
                "stations": [
                    {"id": sid, "name": f"工位 {sid.upper()}", "endpoint": f"http://{sid}", "token_file": f"{sid}.key"}
                    for sid in ("a", "b")
                ]
            }
        ),
        encoding="utf-8",
    )
    accounts = IdentityStore(tmp_path / "accounts.sqlite")
    pw = "CorrectHorseBattery99!"
    accounts.save_user(UserDraft(username="admin", password=pw, role="admin"))

    # Build a real sealed v4 visual recipe in fleet transfer catalog for `distribute-vision` canary test
    weights = tmp_path / "weights.pth"
    weights.write_bytes(b"controlled-resnet18-weights-canary")
    monkeypatch.setattr(vision_model, "WEIGHTS_SHA256", file_digest(weights))

    class _FastFeatures:
        channels = advanced_visual.stratified_channel_indices()

        def __call__(self, frames: list[np.ndarray]) -> np.ndarray:
            rng_f = np.random.default_rng(11)
            return rng_f.normal(0.0, 0.2, size=(len(frames), 56, 56, 100)).astype(np.float32)

    recipe_dir = tmp_path / "v4_recipe"
    normal_frames = [np.full((480, 640, 3), 110 + i, dtype=np.uint8) for i in range(8)]
    calib_frames = [np.full((480, 640, 3), 120 + i, dtype=np.uint8) for i in range(4)]
    advanced_visual.fit_and_export_stratified_visual_asset(
        normal_frames,
        calib_frames,
        weights,
        recipe_dir,
        mode="raw",
        features=_FastFeatures(),
        software_override={pkg: "test-1.0" for pkg in advanced_visual.SOFTWARE_PACKAGES},
    )

    ovr_payload: dict[str, dict] = {
        "a": {"paired_count": 0, "override_rate": None, "unreviewed_count": 0, "insufficient_count": 1, "conflict_count": 0, "upstream_unavailable_count": 0},
        "b": {"paired_count": 2, "override_rate": 0.0, "unreviewed_count": 0, "insufficient_count": 0, "conflict_count": 0, "upstream_unavailable_count": 0},
    }
    vision_state: dict[str, dict] = {
        "a": {"status": "disabled", "model_id": None, "error": ""},
        "b": {"status": "disabled", "model_id": None, "error": ""},
    }
    insp_kind: dict[str, str] = {"a": "reference_residual_demo", "b": "reference_residual_demo"}
    edge_models = {"a": "spark-drift:4b-q4", "b": "spark-drift:1.7b-q4"}
    edge_tasks: dict[str, dict] = {}

    omit_window_start = False
    latest_det_override: dict[str, dict | None] = {"a": None, "b": None}

    def strict_transport(request: httpx.Request) -> httpx.Response:
        sid = request.url.host
        hdrs = {"x-spark-station-id": sid, "x-spark-protocol": "1"}
        path = request.url.path
        if path == "/api/health":
            return httpx.Response(200, headers=hdrs, json={"status": "ok", "protocol": "1", "station_id": sid})
        if path == "/api/state":
            st = _make_station_state(sid, model_name=edge_models[sid], model_connected=True)
            st["vision_runtime"] = dict(vision_state[sid])
            st["inspection_source"] = {"kind": insp_kind[sid], "model_id": vision_state[sid].get("model_id")}
            if latest_det_override[sid] is not None:
                st["latest"]["detection"] = dict(latest_det_override[sid])
            return httpx.Response(200, headers=hdrs, json=st)
        if path == "/api/forecasting":
            since_q = request.url.params.get("override_since_utc")
            win_start = None if omit_window_start else (float(since_q) if since_q is not None else None)
            return httpx.Response(
                200,
                headers=hdrs,
                json={
                    "status": "ok",
                    "override_stats": {
                        "window_start_utc": win_start,
                        "production": dict(ovr_payload[sid]),
                        "cohorts": {},
                    },
                },
            )
        if path == "/api/vision/models/transfer":
            return httpx.Response(200, headers=hdrs, json={"id": recipe_id, "created": True})
        if path.startswith("/api/model/tasks/"):
            tid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, headers=hdrs, json=edge_tasks[tid])
        if path == "/api/model/switch":
            body = json.loads(request.read().decode("utf-8") or "{}")
            tid = (sid + "9" * 32)[:32]
            edge_models[sid] = body.get("name") or edge_models[sid]
            edge_tasks[tid] = {"id": tid, "action": "switch", "target": edge_models[sid], "status": "succeeded", "stage": "switched", "finished": time.time()}
            return httpx.Response(202, headers=hdrs, json={"task_id": tid})
        return httpx.Response(404, headers=hdrs, json={"detail": "not found"})

    recipe_id = ""
    access = RemoteAccess("g" * 48, "http://testserver", identity_path=tmp_path / "accounts.sqlite")
    app = create_fleet(config, access, httpx.MockTransport(strict_transport))
    reg_entry = app.state.fleet_assets.register(recipe_dir, "v4-canary-candidate")
    recipe_id = reg_entry["id"]

    with TestClient(app) as hub:
        assert hub.post("/api/access/login", json={"username": "admin", "password": pw}).status_code == 200

        # 2a. `insufficient_count > 0` MUST hold `waiting_for_telemetry`, and `conflict_count > 0` MUST halt (`halted_attention`)!
        r_ins = hub.post(
            "/api/fleet/canary",
            json={"action": "switch", "target": "spark-drift:4b-q4", "canary_station_id": "a", "remaining_stations": ["b"], "batch_size": 1},
        ).json()
        time.sleep(0.1)
        ev_ins = hub.post(f"/api/fleet/canary/{r_ins['id']}/evaluate", json={}).json()
        assert ev_ins["status"] == "canary_running"
        assert ev_ins["stages"][0]["evaluation"]["gate"] == "waiting_for_telemetry"
        assert hub.post(f"/api/fleet/canary/{r_ins['id']}/advance", json={}).status_code == 409

        ovr_payload["a"] = {"paired_count": 0, "override_rate": None, "unreviewed_count": 0, "insufficient_count": 0, "conflict_count": 1, "upstream_unavailable_count": 0}
        ev_conf = hub.post(f"/api/fleet/canary/{r_ins['id']}/evaluate", json={}).json()
        assert ev_conf["status"] == "halted_attention"

        # 2b. `distribute-vision` canary MUST NOT pass while vision runtime is still `disabled` (unloaded)!
        ovr_payload["a"] = {"paired_count": 2, "override_rate": 0.0, "unreviewed_count": 0, "insufficient_count": 0, "conflict_count": 0, "upstream_unavailable_count": 0}
        r_vis = hub.post(
            "/api/fleet/canary",
            json={"action": "distribute-vision", "target": recipe_id, "canary_station_id": "a", "remaining_stations": ["b"], "batch_size": 1},
        ).json()
        vis_jid = r_vis["stages"][0]["job_ids"][0]
        for _ in range(40):
            if app.state.fleet_jobs.get(vis_jid)["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert app.state.fleet_jobs.get(vis_jid)["status"] == "succeeded"
        ev_vis_unloaded = hub.post(f"/api/fleet/canary/{r_vis['id']}/evaluate", json={}).json()
        assert ev_vis_unloaded["status"] == "canary_running"
        assert ev_vis_unloaded["stages"][0]["evaluation"]["gate"] == "waiting_for_telemetry"

        # Once operator explicitly loads `recipe_id` on canary station A, gate passes `canary_ready`!
        vision_state["a"] = {"status": "ready", "model_id": recipe_id, "error": ""}
        insp_kind["a"] = "local_visual"
        ev_vis_loaded = hub.post(f"/api/fleet/canary/{r_vis['id']}/evaluate", json={}).json()
        assert ev_vis_loaded["status"] == "canary_ready"

        # 2c. Modifying station A's registry revision after dispatch immediately halts BOTH `advance` and `evaluate`!
        assert (
            hub.put(
                "/api/fleet/stations/a",
                json={"id": "a", "name": "工位 A（变更后）", "endpoint": "http://a", "revision": 1},
            ).status_code
            == 200
        )
        assert hub.post(f"/api/fleet/canary/{r_vis['id']}/advance", json={}).status_code == 409
        assert hub.app.state.fleet_canary.get(r_vis["id"])["status"] == "halted_attention"

        r_rev_eval = hub.post(
            "/api/fleet/canary",
            json={"action": "switch", "target": "spark-drift:4b-q4", "canary_station_id": "a", "remaining_stations": ["b"], "batch_size": 1},
        ).json()
        time.sleep(0.1)
        assert (
            hub.put(
                "/api/fleet/stations/a",
                json={"id": "a", "name": "工位 A（二次变更）", "endpoint": "http://a", "revision": 2},
            ).status_code
            == 200
        )
        ev_rev_mismatch = hub.post(f"/api/fleet/canary/{r_rev_eval['id']}/evaluate", json={}).json()
        assert ev_rev_mismatch["status"] == "halted_attention"

        # 2d. Legacy edge returning unwindowed `window_start_utc=None` holds Canary in `waiting_for_telemetry`,
        #     and `latest.detection.status = 'timeout'` halts Canary immediately (`halted_attention`)!
        omit_window_start = True
        r_win = hub.post(
            "/api/fleet/canary",
            json={"action": "switch", "target": "spark-drift:4b-q4", "canary_station_id": "a", "remaining_stations": ["b"], "batch_size": 1},
        ).json()
        time.sleep(0.1)
        ev_unwindowed = hub.post(f"/api/fleet/canary/{r_win['id']}/evaluate", json={}).json()
        assert ev_unwindowed["status"] == "canary_running"
        assert ev_unwindowed["stages"][0]["evaluation"]["gate"] == "waiting_for_telemetry"

        omit_window_start = False
        latest_det_override["a"] = {"status": "timeout", "error": "外部质检结果超时"}
        ev_det_fail = hub.post(f"/api/fleet/canary/{r_win['id']}/evaluate", json={}).json()
        assert ev_det_fail["status"] == "halted_attention"
