"""Tests for Lab rolling-origin forecasting backtests, async job lifecycle, sealed reports and workspace backup boundaries."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
import cv2
import numpy as np
import pytest

from src.api.app import create_app
from src.forecasting.backtesting import ForecastBacktestRunner
from src.remote_access import RemoteAccess
from src.sqlite_store import SCHEMA_VERSION, connect
from src.workspace import backup_workspace, restore_workspace


def _write_timed_dataset(
    root: Path,
    *,
    with_timezone: bool = True,
    count_baseline: int = 12,
    count_eval: int = 20,
) -> Path:
    ds_dir = root / "imports" / ("timed-ds" if with_timezone else "naive-ds")
    img_dir = ds_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(123)
    start = datetime(2026, 3, 1, 8, 0, 0, tzinfo=timezone.utc)
    samples = []
    total = count_baseline + count_eval
    for idx in range(total):
        canvas = np.full((480, 640, 3), 120, dtype=np.uint8)
        noise = rng.integers(-25, 26, size=(480, 640, 3), dtype=np.int16)
        frame = np.clip(canvas.astype(np.int16) + noise, 20, 235).astype(np.uint8)
        cv2.rectangle(frame, (80 + (idx % 5), 80), (520, 380), (200, 180, 150), 2)
        rel = f"images/sample_{idx:04d}.png"
        ok, buf = cv2.imencode(".png", frame)
        assert ok
        (ds_dir / rel).write_bytes(buf.tobytes())
        ts = start + timedelta(seconds=idx * 10)
        captured_at = ts.isoformat() if with_timezone else ts.replace(tzinfo=None).isoformat()
        samples.append(
            {
                "id": f"s_{idx:04d}",
                "path": rel,
                "batch": "batch-a" if idx < count_baseline else "batch-b",
                "split": "baseline" if idx < count_baseline else "evaluation",
                "origin": "real",
                "perturbation": "none",
                "captured_at": captured_at,
                "conditions": {},
                "label": {"defect": "normal", "cause": "none", "note": ""},
            }
        )
    manifest = {
        "schema_version": 1,
        "name": "Timed Rolling Fixture",
        "description": "Timezone-aware capture fixture for rolling-origin backtests",
        "samples": samples,
    }
    manifest_file = ds_dir / "manifest.json"
    manifest_file.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest_file


def _wait_for_job(client: TestClient, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/lab/forecasting/backtests/{job_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("succeeded", "failed", "interrupted_after_restart"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Backtest job {job_id} did not finish within {timeout}s")


def test_lab_backtest_routes_isolation_clock_validation_and_sealed_report(tmp_path):
    app = create_app(tmp_path / "prod.db", False)
    with TestClient(app) as client:
        # Root production namespace NEVER exposes backtest routes.
        assert client.get("/api/forecasting/backtests").status_code == 404
        assert client.post("/api/forecasting/backtests", json={}).status_code == 404

        ds_naive_dir = _write_timed_dataset(tmp_path, with_timezone=False, count_baseline=10, count_eval=10)
        naive_imported = client.post(
            "/api/lab/datasets/import",
            json={"path": str(ds_naive_dir)},
        )
        assert naive_imported.status_code == 200
        naive_id = naive_imported.json()["id"]

        # Real-time clock mode rejects naive timestamps without timezone.
        rejected = client.post(
            "/api/lab/forecasting/backtests",
            json={
                "dataset_id": naive_id,
                "series": ["sharpness"],
                "initial_training_buckets": 6,
                "horizons": [1, 3],
                "clock_policy": {"mode": "real_capture_time"},
            },
        )
        assert rejected.status_code == 400
        assert "时区" in rejected.json()["detail"]

        # Explicit synthetic_clock succeeds and marks report as simulated time!
        sim_accepted = client.post(
            "/api/lab/forecasting/backtests",
            json={
                "dataset_id": naive_id,
                "series": ["sharpness"],
                "initial_training_buckets": 6,
                "horizons": [1, 3],
                "clock_policy": {
                    "mode": "synthetic_clock",
                    "synthetic_start_utc": "2026-01-01T00:00:00+00:00",
                    "synthetic_step_seconds": 10.0,
                },
            },
        )
        assert sim_accepted.status_code == 202
        sim_job = _wait_for_job(client, sim_accepted.json()["job_id"])
        assert sim_job["status"] == "succeeded" and sim_job["report_id"]
        sim_report = client.get(f"/api/lab/forecasting/reports/{sim_job['report_id']}").json()
        assert sim_report["protocol"]["time_provenance"] == "synthetic_clock_simulation"

        # Timezone-aware dataset with test-segment synthetic degradation and full conformal warmup (>45 buckets).
        ds_real_dir = _write_timed_dataset(tmp_path, with_timezone=True, count_baseline=25, count_eval=35)
        real_id = client.post(
            "/api/lab/datasets/import",
            json={"path": str(ds_real_dir)},
        ).json()["id"]
        src_manifest_bytes = (
            client.app.state.station.datasets.root / real_id / "manifest.json"
        ).read_bytes()

        spec_payload = {
            "dataset_id": real_id,
            "series": ["sharpness", "brightness"],
            "forecaster_specs": [
                {"spec_id": "kh_full", "algorithm": "kalman_holt_v1", "enable_adaptation": True, "enable_conformal": True},
                {"spec_id": "kalman_base", "algorithm": "kalman_v1", "enable_adaptation": False, "enable_conformal": True},
                {"spec_id": "uncal_ablation", "algorithm": "kalman_holt_v1", "enable_adaptation": True, "enable_conformal": False},
            ],
            "bucket_policy": {"bucket_seconds": 10},
            "initial_training_buckets": 42,
            "origin_stride": 1,
            "horizons": [1, 3],
            "clock_policy": {"mode": "real_capture_time"},
            "synthetic_degradation": {
                "kind": "step_shift",
                "target_series": "sharpness",
                "start_bucket_offset": 2,
                "magnitude": -35.0,
                "seed": 77,
            },
        }
        accepted = client.post("/api/lab/forecasting/backtests", json=spec_payload)
        assert accepted.status_code == 202
        done_job = _wait_for_job(client, accepted.json()["job_id"])
        assert done_job["status"] == "succeeded"

        # Shared source dataset bytes are never mutated by synthetic degradation.
        assert (
            client.app.state.station.datasets.root / real_id / "manifest.json"
        ).read_bytes() == src_manifest_bytes

        report = client.get(f"/api/lab/forecasting/reports/{done_job['report_id']}").json()
        assert report["report_sha256"] == done_job["report_id"]
        assert report["protocol"]["time_provenance"] == "declared_sample_capture_time"
        assert report["protocol"]["synthetic_degradation"]["simulated"] is True

        kh = next(c for c in report["candidates"] if c["spec"]["spec_id"] == "kh_full")
        uncal = next(c for c in report["candidates"] if c["spec"]["spec_id"] == "uncal_ablation")
        h1 = kh["series"]["sharpness"]["horizons"]["1"]
        assert h1["paired_count"] > 0 and h1["calibrated_paired_count"] > 0
        assert h1["mae"] is not None and h1["smape"] is not None
        assert h1["pinball_q10"] is not None and h1["pinball_q50"] is not None and h1["pinball_q90"] is not None
        assert h1["coverage_80"] is not None and h1["coverage_90"] is not None
        # Uncalibrated ablation computes point metrics (MAE/sMAPE/Pinball q0.5) without faking conformal bands.
        uncal_h1 = uncal["series"]["sharpness"]["horizons"]["1"]
        assert uncal_h1["paired_count"] > 0 and uncal_h1["calibrated_paired_count"] == 0
        assert uncal_h1["mae"] is not None and uncal_h1["coverage_80"] is None and uncal_h1["coverage_90"] is None

        # Unlabeled dataset reports `not_labeled` for declared changepoints while tracking injected simulated changepoint separately.
        cp_eval = kh["series"]["sharpness"]["changepoint_evaluation"]
        assert cp_eval["declared_labels"]["status"] == "not_labeled"
        assert cp_eval["synthetic_injected"]["simulated"] is True
        assert kh["cpu_step_latency"]["update"]["p50_ms"] is not None

        # Tampering with sealed report bytes on disk is caught on load without re-signing.
        report_file = (
            client.app.state.lab.forecast_backtests.reports.root
            / done_job["report_id"]
            / "report.json"
        )
        tampered = deepcopy(json.loads(report_file.read_text(encoding="utf-8")))
        tampered["protocol"]["origin_stride"] = 99
        report_file.write_text(json.dumps(tampered), encoding="utf-8")
        assert client.get(f"/api/lab/forecasting/reports/{done_job['report_id']}").status_code == 400


def test_lab_backtest_concurrency_cap_and_restart_interruption(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    import src.forecasting.backtesting as bt_mod

    orig_exec = bt_mod.execute_rolling_origin_backtest

    def _blocked_exec(command, shared_assets):
        entered.set()
        assert release.wait(timeout=5.0)
        return orig_exec(command, shared_assets)

    monkeypatch.setattr(bt_mod, "execute_rolling_origin_backtest", _blocked_exec)
    db_path = tmp_path / "cap.db"
    with TestClient(create_app(db_path, False)) as client:
        ds_dir = _write_timed_dataset(tmp_path, with_timezone=True, count_baseline=10, count_eval=10)
        ds_id = client.post("/api/lab/datasets/import", json={"path": str(ds_dir)}).json()["id"]
        cmd = {
            "dataset_id": ds_id,
            "series": ["sharpness"],
            "forecaster_specs": [{"spec_id": "kh", "algorithm": "kalman_holt_v1"}],
            "initial_training_buckets": 6,
            "horizons": [1],
        }
        try:
            r1 = client.post("/api/lab/forecasting/backtests", json=cmd)
            assert r1.status_code == 202
            assert entered.wait(timeout=3.0)
            # Production `/api/state` remains completely unblocked while Lab backtest runs.
            assert client.get("/api/state").status_code == 200

            # 2nd submission occupies the single waiting slot (202).
            r2 = client.post("/api/lab/forecasting/backtests", json=cmd)
            assert r2.status_code == 202

            # 3rd submission exceeds (1 running + 1 waiting) and is rejected with 409!
            r3 = client.post("/api/lab/forecasting/backtests", json=cmd)
            assert r3.status_code == 409
        finally:
            release.set()
        _wait_for_job(client, r1.json()["job_id"])
        _wait_for_job(client, r2.json()["job_id"])

        lab_db = client.app.state.lab.monitor.store.path

    # Inject non-terminal jobs into lab.db and verify restart marks them `interrupted_after_restart` without auto-rerunning.
    with connect(lab_db) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        db.execute(
            "INSERT INTO forecast_backtest_jobs(id, created, updated, status, spec_json, report_id, error) "
            "VALUES ('deadbeef01', 10.0, 10.0, 'running', '{}', NULL, ''), "
            "       ('deadbeef02', 11.0, 11.0, 'pending', '{}', NULL, '')"
        )

    restarted_runner = ForecastBacktestRunner(lab_db, shared_assets=None)  # type: ignore[arg-type]
    try:
        j1 = restarted_runner.get_job("deadbeef01")
        j2 = restarted_runner.get_job("deadbeef02")
        assert j1["status"] == "interrupted_after_restart"
        assert j2["status"] == "interrupted_after_restart"
    finally:
        restarted_runner.close()


def test_remote_role_authorization_and_workspace_backup_excludes_lab_forecast_reports(tmp_path):
    remote = RemoteAccess("t" * 48, "http://testserver", "edge-1", tmp_path / "accounts.db")
    from src.remote_identity import UserDraft

    remote.identity.save_user(UserDraft(username="admin1", password="Password123!", role="admin", enabled=True), bootstrap=True)
    remote.identity.save_user(UserDraft(username="op1", password="Password123!", role="operator", enabled=True))

    prod_db = tmp_path / "ws" / "production.db"
    with TestClient(create_app(prod_db, False, remote=remote)) as op_client:
        login_op = op_client.post("/api/access/login", json={"username": "op1", "password": "Password123!"})
        assert login_op.status_code == 200
        # Operator can read `/api/forecasting`, cannot configure forecasting or touch Lab backtests.
        assert op_client.get("/api/forecasting").status_code == 200
        assert op_client.post("/api/forecasting/configure", json={"bucket_seconds": 30}).status_code == 403
        assert op_client.get("/api/lab/forecasting/backtests").status_code == 403
        assert op_client.post("/api/lab/forecasting/backtests", json={}).status_code == 403

    with TestClient(create_app(prod_db, False)) as admin_client:
        ds_dir = _write_timed_dataset(tmp_path, with_timezone=True, count_baseline=10, count_eval=10)
        ds_id = admin_client.post("/api/lab/datasets/import", json={"path": str(ds_dir)}).json()["id"]
        job_res = admin_client.post(
            "/api/lab/forecasting/backtests",
            json={"dataset_id": ds_id, "series": ["sharpness"], "initial_training_buckets": 6, "horizons": [1]},
        )
        assert job_res.status_code == 202
        finished = _wait_for_job(admin_client, job_res.json()["job_id"])
        assert finished["status"] == "succeeded"

        # Save a production regime and take a portable workspace backup; verify restore in a brand-new directory.
        ctx = admin_client.get("/api/state").json()["context"]
        reg_created = admin_client.post(
            "/api/regimes",
            json={
                "regime_id": "00000000-0000-4000-8000-000000000026",
                "metadata": {"recipe_code": "PCB-S26", "name": "Wave5 Final Regime"},
                "reference_source": {"kind": "current_baseline"},
                "expected_context": {
                    "session": ctx["session"],
                    "baseline_generation": ctx["baseline_generation"],
                    "context_epoch": ctx["context_epoch"],
                },
            },
        )
        assert reg_created.status_code == 201

        zip_path = tmp_path / "portable-wave5.zip"
        manifest = backup_workspace(admin_client.app.state.station.monitor.store, zip_path)
        assert not any("forecast-reports" in k or "lab.db" in k for k in manifest["files"])

    restored_dir = tmp_path / "restored-ws"
    restore_workspace(zip_path, restored_dir)
    assert not (restored_dir / "forecast-reports").exists()
    with connect(restored_dir / "production.db", readonly=True) as rdb:
        assert rdb.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert rdb.execute("SELECT COUNT(*) FROM regimes").fetchone() == (1,)


def test_lab_backtest_anomaly_score_series_with_null_confidence(tmp_path):
    with TestClient(create_app(tmp_path / "anom_bt.db", False)) as client:
        manifest_path = _write_timed_dataset(tmp_path, with_timezone=True, count_baseline=12, count_eval=16)
        ds_id = client.post("/api/lab/datasets/import", json={"path": str(manifest_path)}).json()["id"]
        ds_manifest = client.get(f"/api/lab/datasets/{ds_id}").json()

        # Build valid upstream anomaly_score result package where `confidence` is `None` per contract!
        results_dir = tmp_path / "imports" / "anom-results"
        results_dir.mkdir(parents=True, exist_ok=True)
        res_file = results_dir / "results.json"
        res_payload = {
            "schema_version": 2,
            "dataset_id": ds_id,
            "producer": {
                "name": "padim-ref",
                "version": "1.0",
                "provenance": "upstream",
                "score_semantics": "anomaly_score",
                "decision_threshold": 0.5,
            },
            "results": [
                {
                    "sample_id": s["id"],
                    "image_sha256": s["sha256"],
                    "status": "ok",
                    "detected": round(0.15 + 0.02 * idx, 4) > 0.5,
                    "confidence": None,
                    "anomaly_score": round(0.15 + 0.02 * idx, 4),
                    "is_ng": round(0.15 + 0.02 * idx, 4) > 0.5,
                    "defect_types": ["scratch"] if round(0.15 + 0.02 * idx, 4) > 0.5 else [],
                    "error": "",
                }
                for idx, s in enumerate(ds_manifest["samples"])
            ],
        }
        res_file.write_text(json.dumps(res_payload), encoding="utf-8")
        res_imported = client.post("/api/lab/inspection-results/import", json={"path": str(res_file)})
        assert res_imported.status_code == 200, res_imported.text
        res_id = res_imported.json()["id"]

        accepted = client.post(
            "/api/lab/forecasting/backtests",
            json={
                "dataset_id": ds_id,
                "result_id": res_id,
                "series": ["anomaly_score"],
                "forecaster_specs": [{"spec_id": "kh_uncal", "algorithm": "kalman_holt_v1", "enable_conformal": False}],
                "initial_training_buckets": 20,
                "horizons": [1, 2],
            },
        )
        assert accepted.status_code == 202, accepted.text
        done = _wait_for_job(client, accepted.json()["job_id"])
        assert done["status"] == "succeeded", done
        rep = client.get(f"/api/lab/forecasting/reports/{done['report_id']}").json()
        anom_s = rep["candidates"][0]["series"]["anomaly_score"]
        assert anom_s["gap_bucket_entries"] == 0
        # Note: initial_training_buckets=20 < 30 warmup, so let's also run with >=30 buckets to verify non-null MAE!

        manifest_large = _write_timed_dataset(tmp_path / "large", with_timezone=True, count_baseline=15, count_eval=25)
        ds_large_id = client.post("/api/lab/datasets/import", json={"path": str(manifest_large)}).json()["id"]
        ds_large_manifest = client.get(f"/api/lab/datasets/{ds_large_id}").json()
        res_file2 = results_dir / "results_large.json"
        res_file2.write_text(
            json.dumps(
                {
                    **res_payload,
                    "dataset_id": ds_large_id,
                    "results": [
                        {
                            "sample_id": s["id"],
                            "image_sha256": s["sha256"],
                            "status": "ok",
                            "detected": False,
                            "confidence": None,
                            "anomaly_score": round(0.12 + 0.008 * idx, 4),
                            "is_ng": False,
                            "defect_types": [],
                            "error": "",
                        }
                        for idx, s in enumerate(ds_large_manifest["samples"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_large_id = client.post("/api/lab/inspection-results/import", json={"path": str(res_file2)}).json()["id"]
        acc2 = client.post(
            "/api/lab/forecasting/backtests",
            json={
                "dataset_id": ds_large_id,
                "result_id": res_large_id,
                "series": ["anomaly_score"],
                "forecaster_specs": [{"spec_id": "kh_uncal", "algorithm": "kalman_holt_v1", "enable_conformal": False}],
                "initial_training_buckets": 32,
                "horizons": [1],
            },
        )
        assert acc2.status_code == 202
        done2 = _wait_for_job(client, acc2.json()["job_id"])
        assert done2["status"] == "succeeded"
        rep2 = client.get(f"/api/lab/forecasting/reports/{done2['report_id']}").json()
        h1 = rep2["candidates"][0]["series"]["anomaly_score"]["horizons"]["1"]
        assert h1["paired_count"] > 0 and h1["mae"] is not None
