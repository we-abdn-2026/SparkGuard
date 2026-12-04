"""Slice 16: reserve -> prepare -> verify -> commit transitions for vision and replay."""

from concurrent.futures import ThreadPoolExecutor
import threading

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.api.transitions import commit_replay, prepare_replay, release_transition, reserve_transition
from src.datasets import digest
from test_datasets import dataset_manifest
from test_model_assets import fixture_recipe


def test_replay_and_vision_preparation_release_lock_and_protect_winner_reservation(
    tmp_path, dataset_manifest, monkeypatch
):
    source, recipe, weight = fixture_recipe(tmp_path)
    monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight)

    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        dataset_id = client.post("/api/lab/datasets/import", json={"path": str(dataset_manifest)}).json()["id"]

        # 1. Lab replay preparation releases lab.lock while blocking conflicting Lab step/replay.
        img_entered, img_release = threading.Event(), threading.Event()
        original_image = lab.datasets.image

        def slow_image(ds_id, sample):
            if sample["id"] == "sample-0" and not img_entered.is_set():
                img_entered.set()
                assert img_release.wait(5)
            return original_image(ds_id, sample)

        monkeypatch.setattr(lab.datasets, "image", slow_image)
        with ThreadPoolExecutor(max_workers=3) as pool:
            prep_future = pool.submit(client.post, "/api/lab/replay", json={"dataset_id": dataset_id})
            try:
                assert img_entered.wait(5)
                assert lab.lock.acquire(blocking=False)
                lab.lock.release()
                assert lab.replay_loading is True
                assert pool.submit(client.get, "/api/lab/state").result(timeout=5).status_code == 200
                # Production capture continues completely unaffected.
                before_prod = station.monitor.frame_count
                assert pool.submit(client.post, "/api/capture", json={"action": "sample"}).result(timeout=5).status_code == 200
                assert station.monitor.frame_count == before_prod + 1
                # Losing concurrent Lab replay and Lab step fail with 409 without clearing replay_loading.
                loser = pool.submit(client.post, "/api/lab/replay", json={"dataset_id": dataset_id}).result(timeout=5)
                assert loser.status_code == 409
                step_conflict = pool.submit(client.post, "/api/lab/replay/step").result(timeout=5)
                assert step_conflict.status_code == 409
                assert lab.replay_loading is True
            finally:
                img_release.set()
            winner = prep_future.result(timeout=5)
            assert winner.status_code == 200, winner.text
        assert lab.replay_loading is False
        assert lab.replay_state()["position"] == 0
        monkeypatch.setattr(lab.datasets, "image", original_image)

        # 2. Vision runtime construction releases station.lock and loser never clears winner's loading flag.
        imported = client.post("/api/vision/models/import", json={"path": str(source), "name": "Fixture"}).json()
        vis_entered, vis_release = threading.Event(), threading.Event()
        created_runtimes = []

        class ControlledRuntime:
            id = digest(recipe)
            producer = {"provenance": "synthetic_fixture"}

            def __init__(self, root, timeout):
                self.closed = False
                created_runtimes.append(self)
                vis_entered.set()
                assert vis_release.wait(5)

            def state(self):
                return {"status": "ready", "model_id": self.id, "pending": False, "error": ""}

            def close(self):
                self.closed = True

        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", ControlledRuntime)
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        with ThreadPoolExecutor(max_workers=3) as pool:
            vis_future = pool.submit(client.post, "/api/vision/connect", json={"model_id": imported["id"]})
            try:
                assert vis_entered.wait(5)
                assert station.lock.acquire(blocking=False)
                station.lock.release()
                state_body = pool.submit(client.get, "/api/state").result(timeout=5).json()
                assert state_body["vision_runtime"]["status"] == "loading"
                loser_vis = pool.submit(
                    client.post, "/api/vision/connect", json={"model_id": imported["id"]}
                ).result(timeout=5)
                assert loser_vis.status_code == 409
                assert station.vision_loading is True
            finally:
                vis_release.set()
            vis_resp = vis_future.result(timeout=5)
            assert vis_resp.status_code == 200, vis_resp.text
        assert len(created_runtimes) == 1 and not created_runtimes[0].closed
        assert station.monitor.vision is created_runtimes[0]
        assert station.vision_loading is False


def test_rejected_or_stale_replay_writes_zero_ghost_rows_to_real_database(tmp_path, dataset_manifest):
    with TestClient(create_app(tmp_path / "ghost.db", serve_frontend=False)) as client:
        station = client.app.state.station
        valid_id = client.post("/api/datasets/import", json={"path": str(dataset_manifest)}).json()["id"]

        # Create a dark dataset that fails baseline quality gate during prepare_replay.
        for index in range(10):
            cv2.imwrite(str(dataset_manifest.parent / f"{index}.png"), np.zeros((480, 640, 3), np.uint8))
        rejected_id = client.post("/api/datasets/import", json={"path": str(dataset_manifest)}).json()["id"]

        sessions_before = station.monitor.store.sessions(limit=100)
        events_before = station.monitor.store.storage_info()["events"]

        rejected = client.post("/api/replay", json={"dataset_id": rejected_id})
        assert rejected.status_code == 409
        # Zero ghost sessions or baseline_rejected events may enter the real store.
        assert station.monitor.store.sessions(limit=100) == sessions_before
        assert station.monitor.store.storage_info()["events"] == events_before

        # Stale epoch / monitor drift between prepare_replay and commit_replay also leaves zero rows in real DB.
        token = reserve_transition(station, "replay")
        prepared = None
        try:
            prepared = prepare_replay(station, token, valid_id)
            with station.lock:
                station._state_epoch += 1
            with pytest.raises(RuntimeError, match="状态已变化"):
                commit_replay(station, token, prepared)
        finally:
            if prepared is not None and not prepared.committed:
                prepared.candidate.close()
            release_transition(station, token)

        assert station.monitor.store.sessions(limit=100) == sessions_before
        assert station.monitor.store.storage_info()["events"] == events_before
        assert not station.replay_loading


def test_commit_replay_rolls_back_both_sessions_when_second_insert_fails(tmp_path, dataset_manifest, monkeypatch):
    with TestClient(create_app(tmp_path / "atomic.db", serve_frontend=False)) as client:
        station = client.app.state.station
        dataset_id = client.post("/api/datasets/import", json={"path": str(dataset_manifest)}).json()["id"]

        # Open an active alert incident on the current session so alert_closure('replay_replaced') is non-empty.
        with station.lock:
            original_read = station.monitor.read
            station.monitor.read = lambda: np.zeros((480, 640, 3), np.uint8)
            try:
                station.sample()
            finally:
                station.monitor.read = original_read
            assert station.monitor.alerts.active
            old_session = station.monitor.session
            old_monitor = station.monitor

        original_append_many = station.monitor.store.append_many
        seen_connections = []

        def fail_on_candidate_baseline(session, events, *, connection=None):
            seen_connections.append(connection)
            if session != old_session:
                raise RuntimeError("simulated baseline insert failure")
            return original_append_many(session, events, connection=connection)

        monkeypatch.setattr(station.monitor.store, "append_many", fail_on_candidate_baseline)
        resp = client.post("/api/replay", json={"dataset_id": dataset_id})
        assert resp.status_code == 409
        # Both append_many calls shared the exact same SQLite connection and rolled back together.
        assert len(seen_connections) == 2 and seen_connections[0] is not None and seen_connections[0] is seen_connections[1]
        assert station.monitor is old_monitor
        assert station.monitor.alerts.active
        assert station.monitor.store.all_events(old_session, kind="incident_closed") == []
        assert len(station.monitor.store.sessions(limit=100)) == 1
        assert not station.replay_loading


def test_vision_selection_save_and_old_close_happen_after_commit_with_explicit_partial_error(
    tmp_path, monkeypatch
):
    source, recipe, weight = fixture_recipe(tmp_path)
    monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight)

    with TestClient(create_app(tmp_path / "vision.db", serve_frontend=False)) as client:
        station = client.app.state.station
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        imported = client.post("/api/vision/models/import", json={"path": str(source), "name": "Fixture"}).json()
        model_id = imported["id"]

        # 1. If state drifts before commit_vision, candidate is closed and record_selection never runs.
        closed_candidates = []

        class DriftRuntime:
            id = model_id
            producer = {"provenance": "synthetic_fixture"}

            def __init__(self, root, timeout):
                with station.lock:
                    station._state_epoch += 1

            def state(self):
                return {"status": "ready", "model_id": self.id, "pending": False, "error": ""}

            def close(self):
                closed_candidates.append(True)

        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", DriftRuntime)
        stale_resp = client.post("/api/vision/connect", json={"model_id": model_id})
        assert stale_resp.status_code == 409
        assert closed_candidates == [True]
        assert station.monitor.vision is None
        assert client.get("/api/vision/models").json()["selections"] == []

        # 2. If commit_vision succeeds but record_selection fails, runtime stays active and 409 discloses partial save.
        class HealthyRuntime:
            id = model_id
            producer = {"provenance": "synthetic_fixture"}

            def __init__(self, root, timeout, fail_close=False):
                self.closed = False
                self.fail_close = fail_close

            def state(self):
                return {"status": "ready", "model_id": self.id, "pending": False, "error": ""}

            def close(self):
                self.closed = True
                if self.fail_close:
                    raise RuntimeError("old worker exit error")

        first_runtime = HealthyRuntime(None, 1.0, fail_close=True)
        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", lambda r, t: first_runtime)
        monkeypatch.setattr(
            station.vision_catalog,
            "record_selection",
            lambda *a: (_ for _ in ()).throw(OSError("catalog disk full")),
        )
        partial = client.post("/api/vision/connect", json={"model_id": model_id})
        assert partial.status_code == 409
        assert "已加载生效" in partial.json()["detail"] and "未能保存" in partial.json()["detail"]
        assert station.monitor.vision is first_runtime and not first_runtime.closed
        assert "未能保存" in station.vision_management_error

        # 3. Replacing a runtime whose old close() fails keeps the new runtime active and surfaces cleanup error.
        second_runtime = HealthyRuntime(None, 1.0, fail_close=False)
        monkeypatch.undo()
        monkeypatch.setattr("src.inspection.vision_model.WEIGHTS_SHA256", weight)
        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", lambda r, t: second_runtime)
        cleanup_err = client.post("/api/vision/connect", json={"model_id": model_id})
        assert cleanup_err.status_code == 409
        assert "旧视觉进程关闭失败" in cleanup_err.json()["detail"]
        assert station.monitor.vision is second_runtime and not second_runtime.closed
        assert len(client.get("/api/vision/models").json()["selections"]) == 1

        # 4. Uncommitted candidate.close() raising must STILL release vision_loading and _transition_id.
        class ExplodingCloseCandidate:
            id = "b" * 64  # Mismatches model_id -> triggers uncommitted cleanup.
            producer = {"provenance": "synthetic_fixture"}

            def __init__(self, root, timeout):
                pass

            def close(self):
                raise RuntimeError("worker termination exploded")

        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", ExplodingCloseCandidate)
        exploded = client.post("/api/vision/connect", json={"model_id": model_id})
        assert exploded.status_code == 409
        assert not station.vision_loading
        assert station._transition_id is None
        assert station.monitor.vision is second_runtime

        # 5. Slow old-runtime close holds reservation so a concurrent connect cannot invert selection order.
        close_entered, close_release = threading.Event(), threading.Event()

        class SlowClosingRuntime(HealthyRuntime):
            def close(self):
                self.closed = True
                close_entered.set()
                assert close_release.wait(5)

        slow_old = SlowClosingRuntime(None, 1.0)
        replacement = HealthyRuntime(None, 2.0)
        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", lambda r, t: slow_old)
        assert client.post("/api/vision/connect", json={"model_id": model_id, "timeout_seconds": 1.0}).status_code == 200
        assert station.monitor.vision is slow_old

        monkeypatch.setattr("src.inspection.runtime.VisionRuntime", lambda r, t: replacement)
        with ThreadPoolExecutor(max_workers=2) as pool:
            switch_a = pool.submit(
                client.post, "/api/vision/connect", json={"model_id": model_id, "timeout_seconds": 2.0}
            )
            try:
                assert close_entered.wait(5)
                # While switch_a is still closing slow_old and recording selection, a competing switch is rejected.
                competing = pool.submit(
                    client.post, "/api/vision/connect", json={"model_id": model_id, "timeout_seconds": 3.0}
                ).result(timeout=5)
                assert competing.status_code == 409
            finally:
                close_release.set()
            assert switch_a.result(timeout=5).status_code == 200
        assert not station.vision_loading
        assert client.get("/api/vision/models").json()["selections"][-1]["timeout_seconds"] == 2.0
