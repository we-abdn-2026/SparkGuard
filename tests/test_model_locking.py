"""Slice 15: dedicated ModelManager lock (M -> W hierarchy) and stripped Lab engine."""

from concurrent.futures import Future, ThreadPoolExecutor
import threading

from fastapi.testclient import TestClient
import pytest

from src.api import service as service_module
from src.api.app import create_app
from src.api.routers import maintenance
from src.llm import management


DEFAULTS = {"name": "spark-drift:1.7b-q4", "endpoint": "http://127.0.0.1:11435"}


class ConnectedClientFixture:
    details = {"family": "spark2_5", "runtime_version": "fixture"}
    last_error = ""

    def __init__(self, *args, **kwargs):
        pass

    def initialize(self):
        return True

    def _request(self, *args, **kwargs):
        return {"models": [{"name": DEFAULTS["name"], "size": 100, "context_length": 4096}]}


def test_model_lock_is_distinct_and_slow_probe_discovery_or_save_never_blocks_capture(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / "station.db", serve_frontend=False)) as client:
        station = client.app.state.station
        manager = station.models
        assert manager is not None
        assert manager.lock is not station.lock

        manager.connect(**DEFAULTS, client_factory=ConnectedClientFixture)

        # 1. Slow health probe must not block capture.
        probe_entered, probe_release = threading.Event(), threading.Event()

        class SlowProbe(ConnectedClientFixture):
            def initialize(self):
                probe_entered.set()
                assert probe_release.wait(5)
                return True

        monkeypatch.setattr(management, "SparkXClient", SlowProbe)
        probe_thread = threading.Thread(target=manager.refresh_health)
        probe_thread.start()
        try:
            assert probe_entered.wait(5)
            before = station.monitor.frame_count
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 200
            assert station.monitor.frame_count == before + 1
        finally:
            probe_release.set()
            probe_thread.join(5)

        # 2. Slow runtime discovery during /api/state must hold neither W nor M.
        disc_entered, disc_release = threading.Event(), threading.Event()
        original_plan = management.runtime_plan

        def slow_plan(executable=None):
            disc_entered.set()
            assert disc_release.wait(5)
            return original_plan(executable)

        monkeypatch.setattr(management, "runtime_plan", slow_plan)
        with ThreadPoolExecutor(max_workers=2) as pool:
            state_future = pool.submit(client.get, "/api/state")
            try:
                assert disc_entered.wait(5)
                assert station.lock.acquire(blocking=False)
                station.lock.release()
                assert manager.lock.acquire(blocking=False)
                manager.lock.release()
                before = station.monitor.frame_count
                assert pool.submit(client.post, "/api/capture", json={"action": "sample"}).result(timeout=5).status_code == 200
                assert station.monitor.frame_count == before + 1
            finally:
                disc_release.set()
            assert state_future.result(timeout=5).status_code == 200
        monkeypatch.setattr(management, "runtime_plan", original_plan)

        # 3. Slow config persistence under M must still allow capture under W to advance.
        save_entered, save_release = threading.Event(), threading.Event()
        original_write = management.write_json

        def slow_write(path, value):
            save_entered.set()
            assert save_release.wait(5)
            return original_write(path, value)

        monkeypatch.setattr(management, "write_json", slow_write)
        with ThreadPoolExecutor(max_workers=2) as pool:
            cfg_future = pool.submit(
                client.post, "/api/model/configure", json={"name": "spark-drift:4b-q4", "endpoint": DEFAULTS["endpoint"]}
            )
            try:
                assert save_entered.wait(5)
                assert station.lock.acquire(blocking=False)
                station.lock.release()
                before = station.monitor.frame_count
                assert pool.submit(client.post, "/api/capture", json={"action": "sample"}).result(timeout=5).status_code == 200
                assert station.monitor.frame_count == before + 1
            finally:
                save_release.set()
            assert cfg_future.result(timeout=5).status_code == 200


def test_m_to_w_lock_order_has_no_abba_deadlock_and_serializes_review_vs_model_ops(tmp_path, monkeypatch):
    submitted_futures = []

    def fake_submit(*args, **kwargs):
        fut = Future()
        submitted_futures.append(fut)
        return fut

    monkeypatch.setattr("src.pipeline.REVIEW_POOL.submit", fake_submit)
    monkeypatch.setattr(management, "SparkXClient", ConnectedClientFixture)

    with TestClient(create_app(tmp_path / "deadlock.db", serve_frontend=False)) as client:
        station = client.app.state.station
        manager = station.models
        manager.connect(**DEFAULTS, client_factory=ConnectedClientFixture)

        with station.lock:
            incident_id = station.monitor.capture_incident()
            session = station.monitor.session

        # Hold W on main thread while another thread enters station.request_review (acquires M, waits on W);
        # capture sampling under W must never need M, so releasing W lets request_review finish without deadlock.
        with ThreadPoolExecutor(max_workers=2) as pool:
            station.lock.acquire()
            try:
                rev_future = pool.submit(station.request_review, session, incident_id, "check")
                # Wait on another thread until rev_future has acquired manager.lock (M) and is waiting on W.
                def wait_m_held():
                    deadline = threading.Event()
                    for _ in range(200):
                        if not manager.lock.acquire(blocking=False):
                            return True
                        manager.lock.release()
                        deadline.wait(0.01)
                    return False

                assert pool.submit(wait_m_held).result(timeout=5)
                # Main thread still holds W and can sample without acquiring M.
                station.sample()
            finally:
                station.lock.release()
            rev_future.result(timeout=5)
            assert station.monitor.pending is submitted_futures[0]

        # Also verify the HTTP review endpoint enforces pending / model / maintenance barriers.
        assert client.post(f"/api/sessions/{session}/incidents/{incident_id}/review", json={"context": "dup"}).status_code == 409
        assert client.post("/api/model/configure", json=DEFAULTS).status_code == 409
        assert client.post("/api/model/check").status_code == 409
        assert client.post("/api/maintenance/compact").status_code == 409

        # Finish pending review and verify HTTP review submission works cleanly too.
        with station.lock:
            station.monitor.pending = None
        http_rev = client.post(f"/api/sessions/{session}/incidents/{incident_id}/review", json={"context": "http-ok"})
        assert http_rev.status_code == 200
        assert station.monitor.pending is submitted_futures[1]
        with station.lock:
            station.monitor.pending = None

        # Staleness advancing while waiting on W must be re-checked after acquiring M -> W.
        with ThreadPoolExecutor(max_workers=2) as pool:
            station.lock.acquire()
            try:
                stale_future = pool.submit(station.request_review, session, incident_id, "stale-check")
                def wait_m_held_again():
                    pause = threading.Event()
                    for _ in range(200):
                        if not manager.lock.acquire(blocking=False):
                            return True
                        manager.lock.release()
                        pause.wait(0.01)
                    return False

                assert pool.submit(wait_m_held_again).result(timeout=5)
                # Expire freshness before releasing W.
                manager.checked_at = 0.0
            finally:
                station.lock.release()
            with pytest.raises(RuntimeError, match="启动服务或核验连接"):
                stale_future.result(timeout=5)
            assert station.monitor.pending is None

        compact_entered, compact_release = threading.Event(), threading.Event()
        original_compact = maintenance.compact_store

        def slow_compact(store):
            compact_entered.set()
            assert compact_release.wait(5)
            return original_compact(store)

        monkeypatch.setattr(maintenance, "compact_store", slow_compact)
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
            maint_future = pool.submit(client.post, "/api/maintenance/compact")
            try:
                assert compact_entered.wait(5)
                # Direct manager configure/recover must also see maintenance_busy via M -> W pending callback.
                with pytest.raises(RuntimeError):
                    manager.configure("spark-drift:4b-q4", DEFAULTS["endpoint"])
            finally:
                compact_release.set()
            assert maint_future.result(timeout=5).status_code == 200


def test_replaced_manager_pending_callable_and_direct_monitor_pending_are_honored(tmp_path):
    m = management.ModelManager(tmp_path / "unit.db", DEFAULTS)
    assert m.lock is not None
    flag = [True]
    m.pending = lambda: flag[0]
    with pytest.raises(RuntimeError, match="模型复核进行中"):
        m.configure(**DEFAULTS)
    flag[0] = False
    m.configure(**DEFAULTS)
    m.close()


def test_lab_never_constructs_model_manager_or_vision_catalog_and_diagnostics_stay_available(
    tmp_path, monkeypatch
):
    def forbidden_model(*args, **kwargs):
        raise AssertionError("Lab must not instantiate ModelManager")

    def forbidden_catalog(*args, **kwargs):
        raise AssertionError("Lab must not instantiate VisionCatalog")

    monkeypatch.setattr(service_module, "ModelManager", forbidden_model)
    monkeypatch.setattr(service_module, "VisionCatalog", forbidden_catalog)

    lab_db = tmp_path / "lab" / "lab.db"
    with TestClient(create_app(lab_db, serve_frontend=False, profile="lab")) as client:
        lab = client.app.state.station
        assert lab.models is None
        assert lab.vision_catalog is None
        assert not (lab_db.parent / "lab.db-model.json").exists()
        assert not (lab_db.parent / "lab.db-vision-models").exists()

        state = client.get("/api/state")
        assert state.status_code == 200
        assert state.json()["model"]["status"] == "disabled"
        assert not state.json()["model"]["connected"]

        diag = client.get("/api/diagnostics")
        assert diag.status_code == 200
        body = diag.json()
        assert body["review_model"]["status"] == "disabled"
        assert body["visual_assets"]["status"] == "disabled"
        assert body["storage"]["events"] == 0
