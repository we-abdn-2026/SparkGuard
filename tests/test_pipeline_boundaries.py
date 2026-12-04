"""Slice 17: pipeline module boundaries, single-connection atomicity and monkeypatch seams."""

from concurrent.futures import Future
import json
import sqlite3

from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.llm.policy import DEFAULT_POLICY
from src.monitoring import DetectionRecord
from src.pipeline import Monitor, ReviewFailure, review_snapshot
from test_datasets import dataset_manifest


def test_single_connection_atomicity_and_replay_line_control_rollback_on_frame_failure(
    tmp_path, dataset_manifest, monkeypatch
):
    with TestClient(create_app(tmp_path / "atomic_pipe.db", serve_frontend=False)) as client:
        station = client.app.state.station
        monitor = station.monitor

        # Configure simulated automatic line-stop with threshold of 2 consecutive drift frames.
        assert client.post(
            "/api/line-control/policy",
            json={
                "enabled": True,
                "consecutive_frames": 2,
                "rule_types": ["optical", "illumination"],
            },
        ).status_code == 200
        assert client.post("/api/scenario", json={"scenario": "focus_change", "intensity": 0.9}).status_code == 200

        # Frame 1 succeeds and opens an incident, advancing line-control streak to 1.
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        assert station.line_control.snapshot()["streak"] == 1
        assert monitor.alerts.active

        # Verify single-connection identity and rollback when 'frame' insert fails after 'incident_updated'.
        assert client.post("/api/scenario", json={"scenario": "light_fade", "intensity": 0.9}).status_code == 200
        original_append = monitor.store.append
        seen_connections = []

        def fail_frame_insert(session, kind, created, payload, *, connection=None):
            seen_connections.append((kind, connection))
            if kind == "frame":
                raise sqlite3.OperationalError("simulated frame journal abort")
            return original_append(session, kind, created, payload, connection=connection)

        monkeypatch.setattr(monitor.store, "append", fail_frame_insert)
        count_before = monitor.store.count(monitor.session)
        history_len_before = len(monitor.history)
        frame_before = monitor.frame_count

        failed = client.post("/api/capture", json={"action": "sample"})
        assert failed.status_code in (409, 503)
        # Both incident_updated and frame shared the exact same SQLite connection and rolled back together.
        assert [kind for kind, _ in seen_connections[:2]] == ["incident_updated", "frame"]
        assert seen_connections[0][1] is not None and seen_connections[0][1] is seen_connections[1][1]
        assert monitor.frame_count == frame_before
        assert len(monitor.history) == history_len_before
        assert monitor.store.events(monitor.session, kind="incident_updated") == []
        # Failed persistence interrupted line-control streak instead of triggering auto-stop!
        assert station.line_control.snapshot()["state"] == "running"
        assert station.line_control.snapshot()["streak"] == 0
        assert not monitor.detector.consistency_tracker.records

        monkeypatch.setattr(monitor.store, "append", original_append)

        # Replay position must also stay unchanged if frame persistence fails.
        dataset_id = client.post("/api/datasets/import", json={"path": str(dataset_manifest)}).json()["id"]
        assert client.post("/api/replay", json={"dataset_id": dataset_id}).status_code == 200
        replay_monitor = station.monitor
        with replay_monitor.store.connect() as db:
            db.execute(
                """CREATE TRIGGER abort_replay_frame BEFORE INSERT ON events
                   WHEN NEW.kind = 'frame' BEGIN SELECT RAISE(ABORT, 'replay frame abort'); END"""
            )
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 409
        assert station.replay_state()["position"] == 0
        with replay_monitor.store.connect() as db:
            db.execute("DROP TRIGGER abort_replay_frame")
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        assert station.replay_state()["position"] == 1
        assert count_before >= 1


def test_extracted_modules_preserve_all_instance_and_module_monkeypatch_seams(tmp_path, monkeypatch):
    monitor = Monitor(tmp_path / "seams.db")
    try:
        monitor.open_source("synthetic")
        monitor.calibrate(count=10)
        for _ in range(10):
            monitor.process(monitor.read())

        hits = []
        original_capture_incident = monitor.capture_incident

        def patched_capture_incident(trigger="operator_bookmark", *, connection=None):
            hits.append(("capture_incident", trigger, connection is not None))
            return original_capture_incident(trigger, connection=connection)

        monkeypatch.setattr(monitor, "capture_incident", patched_capture_incident)

        original_snapshot = monitor.snapshot

        def patched_snapshot():
            hits.append(("snapshot", monitor.frame_count))
            return original_snapshot()

        monkeypatch.setattr(monitor, "snapshot", patched_snapshot)

        # Trigger opened incident via process() -> must call monitor.capture_incident and monitor.snapshot.
        monitor.process(
            monitor.read(),
            "focus_change",
            0.9,
            detection_record=DetectionRecord(0, True, 1.0, False),
        )
        assert ("capture_incident", "rule_transition", True) in hits
        assert any(item[0] == "snapshot" for item in hits)

        # Patch REVIEW_POOL.submit and SparkXClient.generate at call time.
        submitted_calls = []

        def patched_submit(fn, snap, context, model, endpoint, thinking, deployment, policy):
            submitted_calls.append((fn, snap, context, model))
            fut = Future()
            fut.set_result(fn(snap, context, model, endpoint, thinking, deployment, policy))
            return fut

        valid_raw = json.dumps({
            "confidence_score": 78,
            "drift_detected": True,
            "drift_type": "optical",
            "root_cause": "清晰度明显下降，疑似镜头焦点偏移",
            "evidence": ["当前清晰度相对参考基线显著下降"],
            "recommendations": ["核验镜头对焦锁紧环与镜片表面"],
            "urgency": "medium",
            "alternative_causes": ["镜头表面油污或积灰"],
            "verification_steps": ["清洁镜片后复采一帧对比清晰度"],
            "requires_human_review": True,
        }, ensure_ascii=False)

        monkeypatch.setattr("src.pipeline.REVIEW_POOL.submit", patched_submit)
        monkeypatch.setattr("src.pipeline.SparkXClient.generate", lambda self, *a, **kw: valid_raw)

        policy = {**DEFAULT_POLICY, "timeout_seconds": 45}
        monitor.request_review("现场换型后微调", "spark-drift:1.7b-q4", "http://127.0.0.1:11435", policy=policy)
        policy["timeout_seconds"] = 999  # Mutating caller dict must not mutate submitted policy copy.
        assert len(submitted_calls) == 1 and submitted_calls[0][0] is review_snapshot
        monitor.poll_review()
        assert monitor.review is not None
        assert monitor.review["analysis"]["drift_type"] == "optical"
        assert monitor.review["policy"]["timeout_seconds"] == 45
    finally:
        monitor.close()


def test_review_runtime_discards_stale_generation_and_preserves_failure_evidence(tmp_path, monkeypatch):
    monitor = Monitor(tmp_path / "review_edge.db")
    try:
        monitor.open_source("synthetic")
        monitor.calibrate(count=10)
        monitor.process(monitor.read(), "focus_change", 0.8)
        incident_id = monitor.store.events(monitor.session, kind="incident")[0]["id"]

        # 1. Stale generation answer is discarded without persisting model_review.
        fut = Future()
        monkeypatch.setattr("src.pipeline.REVIEW_POOL.submit", lambda *a, **kw: fut)
        monitor.request_review("check", "spark-drift:1.7b-q4", "http://127.0.0.1:11435", incident_id=incident_id)
        monitor.reset_baseline("manual_reset")
        fut.set_result({"created": 1.0, "review_id": "stale-id"})
        monitor.poll_review()
        assert monitor.review is None
        assert "Baseline changed" in monitor.review_error
        assert monitor.store.events(monitor.session, kind="model_review") == []

        # 2. Invalid LLM JSON raises ReviewFailure and journals raw_response + prompt_sha256 in model_error.
        monitor.calibrate(count=10)
        monitor.process(monitor.read(), "focus_change", 0.8)
        monkeypatch.undo()

        class MalformedClient:
            last_response = "NOT_JSON_OUTPUT"
            last_metrics = {"elapsed_ms": 12.5}

            def __init__(self, model, base_url=None, policy=None):
                self.policy = policy or {}

            def generate(self, *args, **kwargs):
                return self.last_response

        monkeypatch.setattr("src.pipeline.SparkXClient", MalformedClient)
        with pytest.raises(ReviewFailure) as raised:
            review_snapshot(monitor.snapshot(), "op note", "spark-drift:1.7b-q4", "http://127.0.0.1:11435")
        assert raised.value.evidence["raw_response"] == "NOT_JSON_OUTPUT"
        assert len(raised.value.evidence["prompt_sha256"]) == 64

        # 3. Completed-but-unpolled review is durably persisted before a new review submission replaces monitor.pending.
        done_future = Future()
        done_future.set_result({"created": 10.0, "review_id": "completed-before-poll"})
        next_future = Future()
        monitor.pending = done_future
        monitor.pending_generation = monitor.baseline_generation
        monitor.pending_incident_id = incident_id
        monkeypatch.setattr("src.pipeline.REVIEW_POOL.submit", lambda *a, **kw: next_future)
        monitor.request_review("second", "spark-drift:1.7b-q4", "http://127.0.0.1:11435")
        persisted_reviews = monitor.store.events(monitor.session, kind="model_review")
        assert any(item["payload"]["review_id"] == "completed-before-poll" for item in persisted_reviews)
        assert monitor.pending is next_future
    finally:
        monitor.close()


def test_sample_combines_capture_and_journal_errors_when_storage_is_broken(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / "broken_store.db", serve_frontend=False)) as client:
        station = client.app.state.station
        monkeypatch.setattr(station.monitor, "read", lambda: (_ for _ in ()).throw(RuntimeError("camera unplugged")))
        monkeypatch.setattr(
            station.monitor.store,
            "append",
            lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("readonly sqlite")),
        )
        resp = client.post("/api/capture", json={"action": "sample"})
        assert resp.status_code == 409
        assert "camera unplugged" in station.monitor.capture_error
        assert "失败记录也无法保存" in station.monitor.capture_error
        assert not station.running
