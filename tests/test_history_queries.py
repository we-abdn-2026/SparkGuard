"""Slice 13: short-lock identity capture and lock-free historical evidence queries."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading

from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.api.history import HistoryQueries, IncidentNotFoundError, capture_history
from src.pipeline import Monitor
from src.workspace import compact_store
from test_datasets import dataset_manifest


def trigger_active_incident(station):
    with station.lock:
        original = station.monitor.read
        station.monitor.read = lambda: np.zeros((480, 640, 3), dtype=np.uint8)
        try:
            station.sample()
        finally:
            station.monitor.read = original
        episode = station.monitor.alerts.snapshot()["episode"]
        assert episode and episode["incident_id"] is not None
        return station.monitor.session, episode["incident_id"]


def test_slow_incident_and_evaluation_queries_never_block_live_capture(tmp_path, dataset_manifest, monkeypatch):
    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        session, incident_id = trigger_active_incident(station)

        entered, release = threading.Event(), threading.Event()
        original_page = station.monitor.store.incident_page

        def blocked_incident_page(*args, **kwargs):
            if threading.current_thread().name != station.profile:
                entered.set()
                assert release.wait(5)
            return original_page(*args, **kwargs)

        monkeypatch.setattr(station.monitor.store, "incident_page", blocked_incident_page)
        with ThreadPoolExecutor(max_workers=2) as pool:
            query_future = pool.submit(client.get, f"/api/sessions/{session}/incidents", params={"page": True})
            try:
                assert entered.wait(5)
                acquired = station.lock.acquire(blocking=False)
                assert acquired, "incident query must release station.lock before SQLite execution"
                station.lock.release()
                before_frames = station.monitor.frame_count
                sample_resp = pool.submit(client.post, "/api/capture", json={"action": "sample"}).result(timeout=5)
                assert sample_resp.status_code == 200
                assert station.monitor.frame_count == before_frames + 1
            finally:
                release.set()
            response = query_future.result(timeout=5)
            assert response.status_code == 200
            items = response.json()["items"]
            assert any(item["id"] == incident_id for item in items)

        monkeypatch.setattr(station.monitor.store, "incident_page", original_page)

        imported = client.post("/api/datasets/import", json={"path": str(dataset_manifest)})
        assert imported.status_code == 200
        dataset_id = imported.json()["id"]
        assert client.post("/api/replay", json={"dataset_id": dataset_id}).status_code == 200
        replay_session = station.monitor.session
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
        assert client.post("/api/source", json={"mode": "synthetic", "device": 0, "video": ""}).status_code == 200
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200

        eval_entered, eval_release = threading.Event(), threading.Event()
        original_all = station.monitor.store.all_events

        def blocked_all_events(target_session, *args, **kwargs):
            if target_session == replay_session and kwargs.get("kind") == "frame":
                eval_entered.set()
                assert eval_release.wait(5)
            return original_all(target_session, *args, **kwargs)

        monkeypatch.setattr(station.monitor.store, "all_events", blocked_all_events)
        with ThreadPoolExecutor(max_workers=2) as pool:
            eval_future = pool.submit(client.get, f"/api/sessions/{replay_session}/evaluation")
            try:
                assert eval_entered.wait(5)
                before_frames = station.monitor.frame_count
                sample_resp = pool.submit(client.post, "/api/capture", json={"action": "sample"}).result(timeout=5)
                assert sample_resp.status_code == 200
                assert station.monitor.frame_count == before_frames + 1
            finally:
                eval_release.set()
            eval_resp = eval_future.result(timeout=5)
            assert eval_resp.status_code == 200
            assert eval_resp.json()["session"] == replay_session


def test_captured_history_context_stays_isolated_across_monitor_replacement(tmp_path, dataset_manifest):
    with TestClient(create_app(tmp_path / "swap.db", serve_frontend=False)) as client:
        station = client.app.state.station
        imported = client.post("/api/datasets/import", json={"path": str(dataset_manifest)}).json()
        assert client.post("/api/replay", json={"dataset_id": imported["id"]}).status_code == 200
        assert client.post("/api/capture", json={"action": "sample"}).status_code == 200

        replay_context = capture_history(station)
        original_session = replay_context.session

        # Mutate and replace the live monitor with an independent database/session.
        with station.lock:
            station.monitor.baseline["operator_note"] = "mutated-in-place"
            replacement = Monitor(tmp_path / "other.db")
            replacement.open_source("synthetic")
            replacement.calibrate(count=10, note="replacement-session")
            old_monitor = station.monitor
            station.monitor = replacement
            station.replay = None
            old_monitor.close()

        assert station.monitor.session != original_session
        queries = HistoryQueries(replay_context)
        exported = queries.export_replay()
        assert exported["session"] == original_session
        assert len(exported["results"]) == 1
        assert queries.baselines()[0]["payload"].get("operator_note") != "mutated-in-place"
        assert replay_context.baseline.get("operator_note") != "mutated-in-place"


def test_incident_lifecycle_prefers_durable_terminal_state_over_captured_episode(tmp_path):
    with TestClient(create_app(tmp_path / "lifecycle.db", serve_frontend=False)) as client:
        station = client.app.state.station
        session, active_id = trigger_active_incident(station)
        # Seed an older unclosed non-bookmark incident in the same session.
        older_id = station.monitor.store.append(session, "incident", 1.0, {
            "frame": 0, "source": "synthetic", "injected": False,
            "baseline_generation": 1, "trigger": "rule_transition",
            "rule_report": {"drift_type": "illumination"},
        })

        captured = capture_history(station)
        assert HistoryQueries(captured).incident_bundle(session, active_id)["lifecycle"]["state"] == "active"
        assert HistoryQueries(captured).incident_bundle(session, older_id)["lifecycle"]["state"] == "unresolved"

        # Resetting baseline closes active_id durably in SQLite; then open a new incident on a new generation.
        assert client.delete("/api/baseline").status_code == 200
        assert client.post("/api/baseline", json={"count": 10}).status_code == 200
        _, newer_id = trigger_active_incident(station)
        assert newer_id != active_id

        # Even using the earlier captured context (where active_id was still active), durable closure wins
        # and newer_id from live station.monitor never leaks into older_id.
        bundle = HistoryQueries(captured).incident_bundle(session, active_id)
        assert bundle["lifecycle"]["state"] == "closed"
        assert bundle["lifecycle"]["reason"] == "baseline_reset"
        assert HistoryQueries(captured).incident_bundle(session, older_id)["lifecycle"]["state"] == "unresolved"


def test_streaming_export_holds_captured_store_and_releases_sqlite_on_abort(tmp_path):
    with TestClient(create_app(tmp_path / "stream.db", serve_frontend=False)) as client:
        station = client.app.state.station
        original_store = station.monitor.store
        original_session = station.monitor.session
        original_note = station.monitor.baseline["operator_note"]

        stream = HistoryQueries(capture_history(station)).export_session("station-alpha")
        first_chunk = next(stream)

        # Swap monitor mid-stream and mutate baseline on the new monitor.
        with station.lock:
            station.monitor.baseline["operator_note"] = "late-mutation"
            replacement = Monitor(tmp_path / "swapped.db")
            replacement.open_source("synthetic")
            replacement.calibrate(count=10, note="swapped")
            previous = station.monitor
            station.monitor = replacement
            previous.close()

        payload = json.loads(b"".join([first_chunk, *stream]))
        assert payload["session"] == original_session
        assert payload["station_id"] == "station-alpha"
        assert payload["baseline"]["operator_note"] == original_note
        assert payload["total_events"] == len(payload["events"])

        # Early close of streaming generator must cleanly close the read transaction.
        aborted = HistoryQueries(capture_history(station)).export_session("station-alpha")
        assert next(aborted)
        aborted.close()
        assert compact_store(station.monitor.store)["events"] >= 1
        assert compact_store(original_store)["events"] >= 1


def test_incident_not_found_and_non_incident_preserve_404_semantics(tmp_path):
    with TestClient(create_app(tmp_path / "errors.db", serve_frontend=False)) as client:
        station = client.app.state.station
        session = station.monitor.session
        frame_events = station.monitor.store.events(session, kind="frame", limit=1)
        assert frame_events
        frame_event_id = frame_events[0]["id"]
        with pytest.raises(IncidentNotFoundError):
            HistoryQueries(capture_history(station)).incident_bundle(session, 999999)
        with pytest.raises(IncidentNotFoundError):
            HistoryQueries(capture_history(station)).incident_bundle(session, frame_event_id)
        assert client.get(f"/api/sessions/{session}/incidents/999999").status_code == 404
        assert client.get(f"/api/sessions/{session}/incidents/{frame_event_id}").status_code == 404
