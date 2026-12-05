"""Slice 25 regression suite: bounded live upstream inspection stream (`inspection-live-stream-v1`)."""

import json
import sqlite3
import time

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.inspection.camera import DummyCamera
from src.inspection.live_stream import (
    ConfigureInspectionStreamCommand,
    FRAME_DIGEST_PROTOCOL,
    LiveInspectionStream,
    PushStreamResultCommand,
    StreamConflictError,
    StreamQueueFullError,
    compute_normalized_frame_digest,
)
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft


PRODUCER_CONF = {
    "name": "aoi-inline-sim",
    "version": "1.2.0",
    "provenance": "upstream",
    "score_semantics": "decision_confidence",
    "decision_threshold": None,
}

PRODUCER_ANOM = {
    "name": "aoi-anomaly-sim",
    "version": "2.0.0",
    "provenance": "upstream",
    "score_semantics": "anomaly_score",
    "decision_threshold": 0.5,
}


def _dummy_frame(index: int = 0) -> np.ndarray:
    cam = DummyCamera()
    assert cam.open()
    try:
        for _ in range(index + 1):
            ok, img = cam.read()
            assert ok and img is not None
        return cv2.resize(img, (640, 480), interpolation=cv2.INTER_AREA)
    finally:
        cam.close()


def test_bounded_queue_ttl_duplicates_conflicts_ambiguity_tombstones_and_epochs():
    clock = [100.0]
    wall = [1_700_000_000.0]
    stream = LiveInspectionStream(
        None,
        station_id="edge-1",
        monotonic_fn=lambda: clock[0],
        wall_fn=lambda: wall[0],
    )
    cfg = ConfigureInspectionStreamCommand.model_validate(
        {
            "stream_id": "line-a",
            "producer": PRODUCER_CONF,
            "queue_capacity": 16,
            "result_ttl_seconds": 5.0,
            "frame_wait_seconds": 1.0,
        }
    )
    stream.configure(cfg)
    snap = stream.connect_stream()
    epoch = snap["stream_epoch"]
    assert epoch == 1

    frame0 = _dummy_frame(0)
    frame1 = _dummy_frame(1)
    dig0 = compute_normalized_frame_digest(frame0)
    dig1 = compute_normalized_frame_digest(frame1)

    def make_push(**overrides):
        base = {
            "schema_version": 1,
            "station_id": "edge-1",
            "stream_id": "line-a",
            "stream_epoch": epoch,
            "producer_identity": PRODUCER_CONF,
            "frame_id": None,
            "image_sha256": dig0,
            "digest_protocol": FRAME_DIGEST_PROTOCOL,
            "captured_at": "2099-01-01T00:00:00Z",  # Future upstream time cannot extend monotonic TTL!
            "result": {
                "status": "ok",
                "detected": False,
                "confidence": 0.92,
                "is_ng": False,
                "defect_types": [],
                "error": "",
            },
        }
        base.update(overrides)
        return PushStreamResultCommand.model_validate(base)

    # 1. Duplicate push is idempotent AND does NOT refresh monotonic TTL!
    r1 = stream.push_result(make_push(frame_id="f-ttl"))
    assert r1["duplicate"] is False
    clock[0] += 3.0
    r_dup = stream.push_result(make_push(frame_id="f-ttl"))
    assert r_dup["duplicate"] is True
    clock[0] += 2.1  # 5.1s since original arrival (> 5.0s TTL) -> must expire despite duplicate at +3.0s!
    assert stream.snapshot()["queue_size"] == 0
    assert stream.snapshot()["counters"]["expired"] == 1

    # 2. Bounded queue capacity = 16 -> 17th item raises StreamQueueFullError (429) without dropping oldest!
    for i in range(16):
        stream.push_result(make_push(frame_id=f"fill-{i}"))
    assert stream.snapshot()["queue_size"] == 16
    with pytest.raises(StreamQueueFullError):
        stream.push_result(make_push(frame_id="fill-overflow"))
    assert stream.snapshot()["queue_size"] == 16
    assert stream.snapshot()["counters"]["full_rejected"] == 1

    # Context switch increments epoch and rejects stale epoch pushes!
    stream.on_context_changed()
    new_epoch = stream.snapshot()["stream_epoch"]
    assert new_epoch == 2 and stream.snapshot()["queue_size"] == 0
    with pytest.raises(StreamConflictError) as stale_exc:
        stream.push_result(make_push(frame_id="stale", stream_epoch=epoch))
    assert stale_exc.value.code == "stream_epoch_mismatch"
    epoch = new_epoch

    # 3. Out-of-order arrival within TTL + exact frame_id match + late finalized tombstone (409)!
    fid_a, immediate = stream.submit_frame(frame0, session="sess", baseline_generation=1)
    assert immediate is None
    # Push result for a future frame first, then push result for `fid_a` -> matches `fid_a`!
    stream.push_result(make_push(frame_id="future-frame", image_sha256=dig1))
    stream.push_result(make_push(frame_id=fid_a, image_sha256=dig0))
    matched = stream.poll_frame()
    assert matched is not None and matched.status == "ok" and matched.confidence == 0.92
    # Late arrival for finalized `fid_a` -> 409 `frame_finalized`!
    with pytest.raises(StreamConflictError) as late_exc:
        stream.push_result(make_push(frame_id=fid_a, image_sha256=dig0))
    assert late_exc.value.code == "frame_finalized"

    # 4. Same `frame_id` with conflicting payload -> 409 on push AND frame produces `status="error"`!
    stream.on_context_changed()
    epoch = stream.snapshot()["stream_epoch"]
    fid_conf, _ = stream.submit_frame(frame0, session="sess", baseline_generation=1)
    stream.push_result(make_push(frame_id=fid_conf, image_sha256=dig0))
    with pytest.raises(StreamConflictError) as conf_exc:
        stream.push_result(
            make_push(
                frame_id=fid_conf,
                image_sha256=dig0,
                result={
                    "status": "ok",
                    "detected": True,
                    "confidence": 0.99,
                    "is_ng": True,
                    "defect_types": ["scratch"],
                    "error": "",
                },
            )
        )
    assert conf_exc.value.code == "result_conflict"
    conf_rec = stream.poll_frame()
    assert conf_rec is not None and conf_rec.status == "error"
    assert conf_rec.is_ng is None and conf_rec.confidence is None
    assert conf_rec.metadata["error_code"] == "result_conflict"

    # 5. Digest-only ambiguity: two distinct digest-only candidates for the same pixel digest -> `alignment_ambiguous`!
    stream.push_result(make_push(frame_id=None, image_sha256=dig0, captured_at="t1"))
    stream.push_result(
        make_push(
            frame_id=None,
            image_sha256=dig0,
            captured_at="t2",
            result={
                "status": "ok",
                "detected": True,
                "confidence": 0.88,
                "is_ng": True,
                "defect_types": ["dent"],
                "error": "",
            },
        )
    )
    _, ambig_rec = stream.submit_frame(frame0, session="sess", baseline_generation=1)
    assert ambig_rec is not None and ambig_rec.status == "error"
    assert ambig_rec.metadata["error_code"] == "alignment_ambiguous"

    # 6. Wait timeout produces `status="timeout"` and tombstones `frame_id`!
    fid_to, none_rec = stream.submit_frame(frame0, session="sess", baseline_generation=1)
    assert none_rec is None
    clock[0] += 1.05
    to_rec = stream.poll_frame()
    assert to_rec is not None and to_rec.status == "timeout"
    assert to_rec.is_ng is None and to_rec.detected is None


def test_live_stream_end_to_end_lock_free_push_pause_completion_line_control_and_restart(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "stream.db"
    with TestClient(create_app(db_path, serve_frontend=False)) as client:
        station = client.app.state.station
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200

        # Configure & connect anomaly_score live stream (resets baseline; never falls back to proxy!).
        cfg_res = client.post(
            "/api/inspection-stream/configure",
            json={
                "stream_id": "aoi-main",
                "producer": PRODUCER_ANOM,
                "queue_capacity": 64,
                "result_ttl_seconds": 10.0,
                "frame_wait_seconds": 0.4,
            },
        )
        assert cfg_res.status_code == 200, cfg_res.text
        conn_res = client.post("/api/inspection-stream/connect")
        assert conn_res.status_code == 200, conn_res.text
        assert client.get("/api/state").json()["baseline"] is None

        # Guard: Monitor.detection() refuses fallback to `reference_detection`!
        with pytest.raises(RuntimeError, match="禁止回退至演示代理"):
            station.monitor.detection(_dummy_frame(0))

        # Calibrating without upstream reference results fails cleanly without proxy fallback!
        assert client.post("/api/baseline", json={"count": 10, "note": "missing stream refs"}).status_code == 409

        # Pre-push 10 valid anomaly_score reference results matching DummyCamera's deterministic frames:
        # Note: DummyCamera produces identical deterministic synthetic PCB pixels, so we push 1 result per step
        # or calibrate via `prepare_baseline(reference_records=...)` / pre-pushing unique frame digests.
        # Since DummyCamera has subtle random noise per read(), let's freeze `station.monitor.read` to deterministic frames!
        fixed_frames = [
            np.clip(_dummy_frame(0).astype(np.int16) + i, 0, 255).astype(np.uint8)
            for i in range(30)
        ]
        read_idx = [0]

        def deterministic_read():
            idx = read_idx[0] % len(fixed_frames)
            read_idx[0] += 1
            return fixed_frames[idx].copy()

        monkeypatch.setattr(station.monitor, "read", deterministic_read)
        epoch = client.get("/api/inspection-stream").json()["stream_epoch"]

        for i in range(10):
            dig = compute_normalized_frame_digest(fixed_frames[i])
            p = client.post(
                "/api/inspection-stream/results",
                json={
                    "schema_version": 1,
                    "station_id": "local",
                    "stream_id": "aoi-main",
                    "stream_epoch": epoch,
                    "producer_identity": PRODUCER_ANOM,
                    "image_sha256": dig,
                    "result": {
                        "status": "ok",
                        "detected": False,
                        "confidence": None,
                        "anomaly_score": 0.15,
                        "is_ng": False,
                        "defect_types": [],
                        "error": "",
                    },
                },
            )
            assert p.status_code == 200, p.text

        assert client.post("/api/baseline", json={"count": 10, "note": "stream calibrated"}).status_code == 200
        # Calibrating bumped context_epoch -> grab new stream_epoch!
        epoch = client.get("/api/inspection-stream").json()["stream_epoch"]

        # Enable auto-stop (consecutive_frames=2 on `product`) to verify unavailable frames NEVER count or bridge streaks!
        assert (
            client.post(
                "/api/line-control/policy",
                json={"enabled": True, "consecutive_frames": 2, "rule_types": ["product", "illumination"]},
            ).status_code
            == 200
        )

        # Warm up 10 valid frames first:
        for i in range(10, 20):
            dig = compute_normalized_frame_digest(fixed_frames[i])
            assert (
                client.post(
                    "/api/inspection-stream/results",
                    json={
                        "schema_version": 1,
                        "station_id": "local",
                        "stream_id": "aoi-main",
                        "stream_epoch": epoch,
                        "producer_identity": PRODUCER_ANOM,
                        "image_sha256": dig,
                        "result": {
                            "status": "ok",
                            "detected": False,
                            "confidence": None,
                            "anomaly_score": 0.12,
                            "is_ng": False,
                            "defect_types": [],
                            "error": "",
                        },
                    },
                ).status_code
                == 200
            )
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200

        before_async_count = client.get("/api/state").json()["frame_count"]
        # Lock-free async alignment + pause completion test:
        # Call sample() without pre-pushing -> frame enters `in_flight` and releases `W` immediately!
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        st_inflight = client.get("/api/inspection-stream").json()
        assert st_inflight["status"] == "processing"
        inflight_fid = st_inflight["in_flight"]["frame_id"]
        inflight_dig = st_inflight["in_flight"]["image_sha256"]

        # Pause while frame is in flight -> frame stays in-flight and finishes when result arrives!
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        push_async = client.post(
            "/api/inspection-stream/results",
            json={
                "schema_version": 1,
                "station_id": "local",
                "stream_id": "aoi-main",
                "stream_epoch": epoch,
                "producer_identity": PRODUCER_ANOM,
                "frame_id": inflight_fid,
                "image_sha256": inflight_dig,
                "result": {
                    "status": "ok",
                    "detected": True,
                    "confidence": None,
                    "anomaly_score": 0.95,
                    "is_ng": True,
                    "defect_types": ["solder_bridge"],
                    "error": "",
                },
            },
        )
        assert push_async.status_code == 200, push_async.text

        deadline = time.monotonic() + 2.0
        while client.get("/api/state").json()["inspection_stream"]["status"] == "processing" and time.monotonic() < deadline:
            time.sleep(0.03)
        assert client.get("/api/state").json()["frame_count"] == before_async_count + 1

        # Let next frame TIMEOUT (no push within 0.4s) -> produces `timeout` observation, opens/updates unavailable alert,
        # and resets `line_control` streak to 0 (never triggering stop)!
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        deadline = time.monotonic() + 2.0
        while client.get("/api/state").json()["inspection_stream"]["status"] == "processing" and time.monotonic() < deadline:
            time.sleep(0.05)
        st_after_to = client.get("/api/state").json()
        assert st_after_to["frame_count"] == before_async_count + 2
        assert st_after_to["latest"]["detection"]["status"] == "timeout"
        assert st_after_to["line_control"]["state"] == "running"
        assert st_after_to["line_control"]["streak"] == 0

        # >64 KiB body rejected with 422!
        huge_error = "x" * 70_000
        assert (
            client.post(
                "/api/inspection-stream/results",
                content=json.dumps({"error": huge_error}),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 422
        )

    # Restart check: saved stream preference starts in `configured_pending_connect` WITHOUT generating a fake proxy baseline!
    with TestClient(create_app(db_path, serve_frontend=False)) as client2:
        st2 = client2.get("/api/state").json()
        assert st2["inspection_stream"]["status"] == "configured_pending_connect"
        assert st2["baseline"] is None


def test_live_stream_remote_rbac_service_auth_station_guard_and_lab_exclusion(tmp_path):
    access = RemoteAccess("s" * 48, "http://testserver", "edge-alpha", tmp_path / "accounts.db")
    access.identity.save_user(UserDraft(username="admin1", password="admin-password-123", role="admin"))
    access.identity.save_user(UserDraft(username="op1", password="operator-password-123", role="operator"))

    with TestClient(create_app(tmp_path / "edge.db", serve_frontend=False, remote=access, profile="edge")) as client:
        # Unauthenticated rejected with 401.
        assert client.get("/api/inspection-stream").status_code == 401
        assert client.post("/api/inspection-stream/results", json={}).status_code == 401

        # Operator can read stream state (200) but CANNOT configure, connect, or push results (403).
        assert client.post(
            "/api/access/login",
            json={"username": "op1", "password": "operator-password-123"},
        ).status_code == 200
        assert client.get("/api/inspection-stream").status_code == 200
        assert client.post("/api/inspection-stream/configure", json={}).status_code == 403
        assert client.post("/api/inspection-stream/connect").status_code == 403
        assert client.post("/api/inspection-stream/results", json={}).status_code == 403

        # Machine service bearer key can configure, connect, and push results (with station_id verified!).
        svc_headers = {"Authorization": "Bearer " + access.token, "X-Spark-Station-Id": "edge-alpha"}
        assert client.post("/api/capture", json={"action": "pause"}, headers=svc_headers).status_code == 200
        assert (
            client.post(
                "/api/inspection-stream/configure",
                json={"stream_id": "svc-1", "producer": PRODUCER_CONF},
                headers=svc_headers,
            ).status_code
            == 200
        )
        epoch = client.post("/api/inspection-stream/connect", headers=svc_headers).json()["stream_epoch"]

        # Station header mismatch -> 409!
        bad_station_headers = {"Authorization": "Bearer " + access.token, "X-Spark-Station-Id": "wrong-edge"}
        assert (
            client.post("/api/inspection-stream/results", json={}, headers=bad_station_headers).status_code
            == 409
        )

        # Valid machine push -> 200; payload station_id mismatch -> 409!
        valid_body = {
            "schema_version": 1,
            "station_id": "edge-alpha",
            "stream_id": "svc-1",
            "stream_epoch": epoch,
            "producer_identity": PRODUCER_CONF,
            "frame_id": "f-1",
            "result": {
                "status": "ok",
                "detected": False,
                "confidence": 0.95,
                "is_ng": False,
                "defect_types": [],
                "error": "",
            },
        }
        assert client.post("/api/inspection-stream/results", json=valid_body, headers=svc_headers).status_code == 200
        assert (
            client.post(
                "/api/inspection-stream/results",
                json={**valid_body, "frame_id": "f-2", "station_id": "spoofed"},
                headers=svc_headers,
            ).status_code
            == 409
        )

        # Lab never exposes inspection-stream endpoints!
        assert client.get("/api/lab/inspection-stream", headers=svc_headers).status_code == 404
        assert client.post("/api/lab/inspection-stream/results", json=valid_body, headers=svc_headers).status_code == 404


def test_live_stream_forbids_scenario_perturbation_and_guards_digest_timeout_and_arrival_deadline(tmp_path):
    # 1. Arrival deadline guard & digest-only post-timeout bleed prevention.
    clock = [500.0]
    wall = [1_700_000_500.0]
    stream = LiveInspectionStream(
        None,
        station_id="local",
        monotonic_fn=lambda: clock[0],
        wall_fn=lambda: wall[0],
    )
    stream.configure(
        ConfigureInspectionStreamCommand.model_validate(
            {
                "stream_id": "deadline-check",
                "producer": PRODUCER_CONF,
                "queue_capacity": 16,
                "result_ttl_seconds": 5.0,
                "frame_wait_seconds": 1.0,
            }
        )
    )
    epoch = stream.connect_stream()["stream_epoch"]
    frame_same = _dummy_frame(0)
    dig_same = compute_normalized_frame_digest(frame_same)

    # Frame A waits 1.0s; result arrives at +1.8s (> deadline), poll runs at +2.0s -> MUST timeout, not match `ok`!
    fid_late, imm = stream.submit_frame(frame_same, session="s1", baseline_generation=1)
    assert imm is None
    clock[0] += 1.8
    stream.push_result(
        PushStreamResultCommand.model_validate(
            {
                "schema_version": 1,
                "station_id": "local",
                "stream_id": "deadline-check",
                "stream_epoch": epoch,
                "producer_identity": PRODUCER_CONF,
                "frame_id": fid_late,
                "image_sha256": dig_same,
                "result": {"status": "ok", "detected": True, "confidence": 0.99, "is_ng": True, "defect_types": ["x"], "error": ""},
            }
        )
    )
    clock[0] += 0.2
    rec_late = stream.poll_frame()
    assert rec_late is not None and rec_late.status == "timeout"

    # Digest-only late push after Frame A timed out is rejected with 409 `frame_finalized` while idle,
    # and if pushed while identical-pixel Frame B is waiting within TTL, Frame B resolves as `alignment_ambiguous` (never inheriting A's verdict)!
    with pytest.raises(StreamConflictError) as late_dig_exc:
        stream.push_result(
            PushStreamResultCommand.model_validate(
                {
                    "schema_version": 1,
                    "station_id": "local",
                    "stream_id": "deadline-check",
                    "stream_epoch": epoch,
                    "producer_identity": PRODUCER_CONF,
                    "frame_id": None,
                    "image_sha256": dig_same,
                    "result": {"status": "ok", "detected": True, "confidence": 0.91, "is_ng": True, "defect_types": ["x"], "error": ""},
                }
            )
        )
    assert late_dig_exc.value.code == "frame_finalized"

    _, imm_b = stream.submit_frame(frame_same, session="s1", baseline_generation=1)
    assert imm_b is None
    stream.push_result(
        PushStreamResultCommand.model_validate(
            {
                "schema_version": 1,
                "station_id": "local",
                "stream_id": "deadline-check",
                "stream_epoch": epoch,
                "producer_identity": PRODUCER_CONF,
                "frame_id": None,
                "image_sha256": dig_same,
                "result": {"status": "ok", "detected": True, "confidence": 0.91, "is_ng": True, "defect_types": ["x"], "error": ""},
            }
        )
    )
    rec_b = stream.poll_frame()
    assert rec_b is not None and rec_b.status == "error"
    assert rec_b.metadata["error_code"] == "alignment_ambiguous"

    # 2. `/api/scenario` is forbidden when `external_live_stream` is active so aligned pixels are never mutated.
    with TestClient(create_app(tmp_path / "no_scenario.db", serve_frontend=False)) as client:
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        assert client.post("/api/inspection-stream/configure", json={"stream_id": "s1", "producer": PRODUCER_CONF}).status_code == 200
        assert client.post("/api/inspection-stream/connect").status_code == 200
        assert client.post("/api/scenario", json={"scenario": "focus_change", "intensity": 0.8}).status_code == 409

    # 3. `alignment_ambiguous` from >1 digest-only candidates ALSO records digest tombstones so neither
    # retransmission of an ambiguous candidate nor a fresh unkeyed candidate within TTL can resolve Frame B as `ok`!
    amb_clock = [50.0]
    amb_stream = LiveInspectionStream(
        None,
        station_id="local",
        monotonic_fn=lambda: amb_clock[0],
        wall_fn=lambda: amb_clock[0] + 1_700_000_000.0,
    )
    amb_stream.configure(
        ConfigureInspectionStreamCommand.model_validate(
            {
                "stream_id": "amb-tombstone",
                "producer": PRODUCER_CONF,
                "frame_wait_seconds": 1.0,
                "result_ttl_seconds": 5.0,
            }
        )
    )
    amb_epoch = amb_stream.connect_stream()["stream_epoch"]
    frame_amb = _dummy_frame(9)
    dig_amb = compute_normalized_frame_digest(frame_amb)

    cand_one = {
        "schema_version": 1,
        "station_id": "local",
        "stream_id": "amb-tombstone",
        "stream_epoch": amb_epoch,
        "producer_identity": PRODUCER_CONF,
        "frame_id": None,
        "image_sha256": dig_amb,
        "result": {"status": "ok", "detected": False, "confidence": 0.93, "is_ng": False, "defect_types": [], "error": ""},
    }
    cand_two = {
        **cand_one,
        "result": {"status": "ok", "detected": True, "confidence": 0.88, "is_ng": True, "defect_types": ["scratch"], "error": ""},
    }
    amb_stream.push_result(PushStreamResultCommand.model_validate(cand_one))
    amb_stream.push_result(PushStreamResultCommand.model_validate(cand_two))
    _, rec_amb_a = amb_stream.submit_frame(frame_amb, session="s1", baseline_generation=1)
    assert rec_amb_a is not None and rec_amb_a.status == "error"
    assert rec_amb_a.metadata["error_code"] == "alignment_ambiguous"

    # Retransmission of `cand_one` is rejected with `frame_finalized`:
    with pytest.raises(StreamConflictError) as amb_retransmit:
        amb_stream.push_result(PushStreamResultCommand.model_validate(cand_one))
    assert amb_retransmit.value.code == "frame_finalized"

    # Even if Frame B with identical pixels starts waiting and a new third digest-only payload arrives within TTL,
    # Frame B still rejects silent `ok` inheritance and settles as `alignment_ambiguous`!
    _, imm_amb_b = amb_stream.submit_frame(frame_amb, session="s1", baseline_generation=1)
    assert imm_amb_b is None
    cand_three = {
        **cand_one,
        "result": {"status": "ok", "detected": False, "confidence": 0.77, "is_ng": False, "defect_types": [], "error": ""},
    }
    amb_stream.push_result(PushStreamResultCommand.model_validate(cand_three))
    rec_amb_b = amb_stream.poll_frame()
    assert rec_amb_b is not None and rec_amb_b.status == "error"
    assert rec_amb_b.metadata["error_code"] == "alignment_ambiguous"

    # 4. Calibration (`resolve_reference_frame`) ambiguity with 40 (>32) candidates ALSO tombstones ALL 40 payloads!
    cal_frame = np.clip(_dummy_frame(0).astype(np.int16) + 37, 0, 255).astype(np.uint8)
    cal_dig = compute_normalized_frame_digest(cal_frame)
    cal_cands = [
        {
            "schema_version": 1,
            "station_id": "local",
            "stream_id": "amb-tombstone",
            "stream_epoch": amb_epoch,
            "producer_identity": PRODUCER_CONF,
            "frame_id": None,
            "image_sha256": cal_dig,
            "captured_at": f"2026-12-05T00:00:{i:02d}Z",
            "result": {"status": "ok", "detected": False, "confidence": round(0.50 + i * 0.01, 4), "is_ng": False, "defect_types": [], "error": ""},
        }
        for i in range(40)
    ]
    for c in cal_cands:
        amb_stream.push_result(PushStreamResultCommand.model_validate(c))
    cal_res = amb_stream.resolve_reference_frame(cal_frame, session="s1", index=0)
    assert cal_res.status == "error"
    assert cal_res.metadata["error_code"] == "alignment_ambiguous"

    # Even candidate #0 (the earliest of the 40!) is rejected on retransmission, AND subsequent monitoring Frame B never resolves as `ok`!
    with pytest.raises(StreamConflictError) as cal_retransmit_0:
        amb_stream.push_result(PushStreamResultCommand.model_validate(cal_cands[0]))
    assert cal_retransmit_0.value.code == "frame_finalized"

    _, imm_after_cal = amb_stream.submit_frame(cal_frame, session="s1", baseline_generation=1)
    assert imm_after_cal is None
    with pytest.raises(StreamConflictError):
        amb_stream.push_result(PushStreamResultCommand.model_validate(cal_cands[0]))
    amb_stream.push_result(
        PushStreamResultCommand.model_validate(
            {**cal_cands[0], "captured_at": "2026-12-05T00:01:59Z"}
        )
    )
    rec_after_cal = amb_stream.poll_frame()
    assert rec_after_cal is not None and rec_after_cal.status == "error"
    assert rec_after_cal.metadata["error_code"] == "alignment_ambiguous"
