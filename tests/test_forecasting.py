"""Tests for streaming time-series forecasting, conformal bands, TTD, shift metrics, override rate and plugins."""

import ast
import json
from pathlib import Path
import sys
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.api.service import Workstation
from src.forecasting.adaptation import ResidualBiasAdapter
from src.forecasting.bucketing import SeriesBucketer
from src.forecasting.contracts import (
    ClosedBucket,
    ForecastConfigureCommand,
    MAX_HISTORY_BUCKETS,
    MAX_RESIDUAL_WINDOW,
)
from src.forecasting.distribution import DistributionShiftTracker
from src.forecasting.identity import (
    FORECAST_EXECUTION_FILES,
    build_forecaster_identity,
)
from src.forecasting.overrides import compute_override_stats
from src.forecasting.plugins import (
    REGISTERED_FORECAST_PLUGINS,
    RegisteredPluginSpec,
    SubprocessSeriesForecaster,
)
from src.forecasting.runtime import ForecastRuntime, InProcessSeriesForecaster
from src.forecasting.thresholds import compute_time_to_threshold, resolve_metric_threshold
from src.monitoring import DetectionRecord
from src.storage import EvidenceStore


def test_forecasting_package_never_imports_line_control_and_verifies_source_identity(tmp_path):
    forecasting_dir = Path(__file__).resolve().parents[1] / "src/forecasting"
    for py_file in sorted(forecasting_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "line_control" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                assert "line_control" not in (node.module or "")

    ident = build_forecaster_identity()
    assert len(ident["forecast_source_sha256"]) == 64
    assert set(ident["source_files"]) == set(FORECAST_EXECUTION_FILES)

    # Missing required execution file must refuse identity generation instead of hashing a shell.
    incomplete_root = tmp_path / "incomplete"
    for rel in FORECAST_EXECUTION_FILES[:-1]:
        dst = incomplete_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((Path(__file__).resolve().parents[1] / rel).read_bytes())
    with pytest.raises(RuntimeError, match="缺少必要执行文件"):
        build_forecaster_identity(root=incomplete_root)


def test_bucketing_late_rejection_multiday_gap_compression_and_constant_memory():
    bucketer = SeriesBucketer(bucket_seconds=10)
    assert bucketer.ingest(captured_utc=1000.0, captured_mono=100.0, value=50.0) == []
    assert bucketer.ingest(captured_utc=1004.0, captured_mono=104.0, value=60.0) == []
    assert bucketer.ingest(captured_utc=1008.0, captured_mono=108.0, value=None) == []

    # Crossing into bucket 1 closes bucket 0 with mean of valid samples (50, 60) -> 55.0.
    closed_first = bucketer.ingest(captured_utc=1012.0, captured_mono=112.0, value=70.0)
    assert len(closed_first) == 1
    b0 = closed_first[0]
    assert b0.bucket_index == 0 and not b0.is_gap
    assert b0.total_count == 3 and b0.valid_count == 2 and b0.unavailable_count == 1
    assert b0.value == pytest.approx(55.0)

    # Late arrival targeting closed bucket 0 is rejected without mutating history.
    assert bucketer.ingest(captured_utc=1002.0, captured_mono=102.0, value=999.0) == []
    assert bucketer.late_rejected_count == 1
    assert bucketer.history[0].value == pytest.approx(55.0)

    # 10-day downtime (86,400 ten-second buckets) compresses into one O(1) gap interval and resets >=3 gap state.
    forecaster = InProcessSeriesForecaster(
        series_name="sharpness",
        bucket_seconds=10,
        horizons=[1, 3, 6, 12, 30, 60],
    )
    forecaster.reset({"context_epoch": 1})
    forecaster.update(b0)
    assert forecaster.valid_bucket_count == 1

    t_start = time.perf_counter()
    ten_days = 10 * 86400.0
    closed_after_gap = bucketer.ingest(
        captured_utc=1012.0 + ten_days,
        captured_mono=112.0 + ten_days,
        value=72.0,
    )
    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    assert elapsed_ms < 50.0
    assert len(closed_after_gap) == 2
    assert not closed_after_gap[0].is_gap and closed_after_gap[0].bucket_index == 1
    gap_item = closed_after_gap[1]
    assert gap_item.is_gap and gap_item.gap_span > 80_000
    for item in closed_after_gap:
        forecaster.update(item)
    assert forecaster.gap_reset_count == 1
    assert forecaster.valid_bucket_count == 0
    assert forecaster.predict([1, 3])["status"] == "warmup"

    # Long continuous run (2,000 buckets) stays bounded in memory.
    rng = np.random.default_rng(7)
    base_utc = 2_000_000.0
    base_mono = 200_000.0
    bucketer.reset()
    forecaster.reset({"context_epoch": 2})
    for step in range(2000):
        y = 120.0 + 0.01 * step + float(rng.normal(0.0, 0.8))
        for cb in bucketer.ingest(
            captured_utc=base_utc + step * 10.0,
            captured_mono=base_mono + step * 10.0,
            value=y,
        ):
            forecaster.update(cb)
    assert len(bucketer.history) == MAX_HISTORY_BUCKETS
    for h in (1, 3, 6, 12, 30, 60):
        assert len(forecaster.conformal._abs_residuals[h]) <= MAX_RESIDUAL_WINDOW
    assert len(forecaster._pending_by_target) <= 60 + 4


def test_warmup_null_quantiles_and_distinct_80_vs_90_conformal_intervals():
    rng = np.random.default_rng(19)
    forecaster = InProcessSeriesForecaster(
        series_name="brightness",
        bucket_seconds=10,
        horizons=[1, 3],
    )
    forecaster.reset({"context_epoch": 1})

    for k in range(100):
        val = 140.0 + float(rng.normal(0.0, 2.5))
        cb = ClosedBucket(
            bucket_index=k,
            end_bucket_index=k,
            start_utc=1000.0 + k * 10.0,
            end_utc=1010.0 + k * 10.0,
            start_mono=k * 10.0,
            end_mono=(k + 1) * 10.0,
            total_count=1,
            valid_count=1,
            unavailable_count=0,
            value=val,
            is_gap=False,
        )
        forecaster.update(cb)
        snap = forecaster.predict([1, 3])
        if k < 40:
            # Horizon 1 needs 40 matured residuals (arriving at k=1..40 -> count reaches 40 at k=40).
            assert snap["status"] == "warmup"
            assert all(q["p50"] is None and q["p10"] is None and q["interval90"] is None for q in snap["quantiles"])

    final_snap = forecaster.predict([1, 3])
    assert final_snap["status"] == "ok"
    q1 = final_snap["quantiles"][0]
    assert q1["horizon_buckets"] == 1 and q1["status"] == "ok"
    p05, p95 = q1["interval90"]
    p10, p50, p90 = q1["p10"], q1["p50"], q1["p90"]
    assert p05 <= p10 <= p50 <= p90 <= p95
    # Nominal 90% interval [p05, p95] must be strictly wider than nominal 80% interval [p10, p90] on noisy stream.
    assert p05 < p10 and p90 < p95
    assert q1["coverage_denominator"] > 0
    assert q1["recent_coverage80"] is not None and q1["recent_coverage90"] is not None


def test_changepoint_on_frozen_residual_and_adapter_epoch_dedup_guards():
    adapter = ResidualBiasAdapter(enabled=True)
    adapter.reset(context_epoch=3)
    assert adapter.update_from_feedback(
        feedback_epoch=3,
        origin_bucket=10,
        target_bucket=11,
        base_residual=4.0,
        reference_value=100.0,
    )
    bias_once = adapter.bias
    assert bias_once > 0.0
    # Duplicate feedback and stale epoch feedback are rejected.
    assert not adapter.update_from_feedback(
        feedback_epoch=3,
        origin_bucket=10,
        target_bucket=11,
        base_residual=4.0,
        reference_value=100.0,
    )
    assert not adapter.update_from_feedback(
        feedback_epoch=2,
        origin_bucket=11,
        target_bucket=12,
        base_residual=4.0,
        reference_value=100.0,
    )
    assert adapter.bias == pytest.approx(bias_once)
    assert adapter.rejected_feedback_count == 2

    # Step shift triggers CUSUM/Page-Hinkley on frozen 1-step residual.
    forecaster = InProcessSeriesForecaster(series_name="sharpness", bucket_seconds=10, horizons=[1, 3])
    forecaster.reset({"context_epoch": 1})
    for k in range(30):
        y = 200.0 if k < 20 else 120.0
        forecaster.update(
            ClosedBucket(
                bucket_index=k,
                end_bucket_index=k,
                start_utc=k * 10.0,
                end_utc=(k + 1) * 10.0,
                start_mono=k * 10.0,
                end_mono=(k + 1) * 10.0,
                total_count=1,
                valid_count=1,
                unavailable_count=0,
                value=y,
                is_gap=False,
            )
        )
    cp = forecaster.predict([1])["changepoint"]
    assert cp["last_detected"] is not None
    assert cp["last_detected"]["bucket_index"] >= 20


def test_ttd_crossing_semantics_and_zero_line_control_side_effect(tmp_path):
    baseline = {
        "image_quality": {"sharpness": 100.0, "brightness": 120.0, "contrast": 40.0, "noise_level": 5.0},
        "consistency": {"confidence_mean": 0.9, "ng_rate": 0.02},
    }
    thresholds = {
        "image_quality": {"sharpness_drop": 0.3, "brightness_change": 0.2, "contrast_change": 0.3, "noise_increase": 2.0},
        "consistency": {"confidence_drop": 0.2, "ng_rate_increase": 0.5},
    }
    thr_meta = resolve_metric_threshold(
        metric="sharpness",
        baseline=baseline,
        thresholds=thresholds,
        inspection_source={"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
        baseline_generation=2,
    )
    assert thr_meta["threshold"] == pytest.approx(70.0) and thr_meta["direction"] == "lower"

    # Downward slope supported by both Kalman CI (<0) and Holt (<0) yields ordered TTD crossing.
    quantiles = [
        {"horizon_buckets": 1, "lead_seconds": 10, "status": "ok", "p10": 72.0, "p50": 80.0, "p90": 88.0},
        {"horizon_buckets": 3, "lead_seconds": 30, "status": "ok", "p10": 56.0, "p50": 65.0, "p90": 74.0},
        {"horizon_buckets": 6, "lead_seconds": 60, "status": "ok", "p10": 40.0, "p50": 50.0, "p90": 62.0},
    ]
    ttd_cross = compute_time_to_threshold(
        threshold_meta=thr_meta,
        current_value=90.0,
        quantiles=quantiles,
        kalman_slope={"per_second": -0.8, "std_per_second": 0.1, "ci90_low": -0.96, "ci90_high": -0.64},
        holt_slope_per_second=-0.75,
        max_horizon_seconds=60.0,
    )
    assert ttd_cross["status"] == "crossing"
    assert not ttd_cross["censored"]
    assert 0.0 < ttd_cross["T_low_seconds"] < ttd_cross["T_mid_seconds"] < ttd_cross["T_high_seconds"] <= 60.0

    # Non-significant Kalman slope CI spanning zero yields `no_crossing`.
    ttd_flat = compute_time_to_threshold(
        threshold_meta=thr_meta,
        current_value=90.0,
        quantiles=quantiles,
        kalman_slope={"per_second": -0.05, "std_per_second": 0.2, "ci90_low": -0.38, "ci90_high": 0.28},
        holt_slope_per_second=-0.04,
        max_horizon_seconds=60.0,
    )
    assert ttd_flat["status"] == "no_crossing"

    # Anomaly score semantics never reuse confidence_drop threshold.
    anom_conf_meta = resolve_metric_threshold(
        metric="confidence",
        baseline=baseline,
        thresholds=thresholds,
        inspection_source={
            "kind": "local_visual",
            "provenance": "upstream",
            "producer": {"score_semantics": "anomaly_score", "decision_threshold": 0.65},
        },
        baseline_generation=2,
    )
    assert not anom_conf_meta["available"]

    # Live workstation check: forecast crossing never triggers LineControl even when auto-stop is enabled.
    station = Workstation(tmp_path / "ttd_line.db")
    try:
        station.line_control.configure(
            {"enabled": True, "consecutive_frames": 2},
            {**station.monitor.latest, "session": station.monitor.session},
        )
        commands_before = station.line_control.history()["items"]
        for k in range(55):
            val = 200.0 - k * 2.5
            latest_stub = {
                **station.monitor.latest,
                "rule_report": {
                    **station.monitor.latest["rule_report"],
                    "metrics": {
                        **station.monitor.latest["rule_report"]["metrics"],
                        "image_quality": {
                            **station.monitor.latest["rule_report"]["metrics"]["image_quality"],
                            "sharpness": val,
                        },
                    },
                },
            }
            station.forecasting.observe_committed_frame(
                latest=latest_stub,
                captured_utc=1_700_000_000.0 + k * 10.0,
                captured_mono=1000.0 + k * 10.0,
            )
        assert station.line_control.snapshot()["state"] == "running"
        assert station.line_control.history()["items"] == commands_before
    finally:
        station.close()


def test_distribution_shift_psi_wasserstein_mmd_fixed_baseline_and_degenerate_handling():
    rng = np.random.default_rng(101)
    tracker = DistributionShiftTracker()

    # 20 reference samples (< 30) -> insufficient_reference_samples.
    short_samples = [
        {"sharpness": 100.0 + i, "brightness": 120.0, "contrast": 35.0, "noise_level": 4.0}
        for i in range(20)
    ]
    tracker.reset_context(
        baseline_generation=1,
        regime_version=None,
        baseline={"sample_count": 20, "quality_samples": short_samples},
        reference_records=[],
        inspection_source={"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
    )
    assert tracker.snapshot()["metrics"]["sharpness"]["status"] == "insufficient_reference_samples"

    # 40 reference samples: edges and bandwidth are frozen at baseline initialization.
    ref_samples = [
        {
            "sharpness": float(100.0 + rng.normal(0.0, 5.0)),
            "brightness": 128.0,  # constant degenerate metric!
            "contrast": float(40.0 + rng.normal(0.0, 2.0)),
            "noise_level": float(5.0 + rng.normal(0.0, 0.3)),
        }
        for _ in range(40)
    ]
    ref_recs = [
        DetectionRecord(timestamp=float(i), detected=False, confidence=float(0.85 + 0.002 * (i % 10)), is_ng=False)
        for i in range(40)
    ]
    tracker.reset_context(
        baseline_generation=2,
        regime_version="v" * 64,
        baseline={"sample_count": 40, "quality_samples": ref_samples},
        reference_records=ref_recs,
        inspection_source={"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
    )
    frozen_edges = tracker._metrics["sharpness"].psi_interior_edges.copy()
    frozen_bw = tracker._metrics["sharpness"].mmd_bandwidth

    for step in range(35):
        tracker.observe_frame(
            {
                "inspection_source": {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
                "rule_report": {
                    "metrics": {
                        "image_quality": {
                            "sharpness": float(130.0 + rng.normal(0.0, 5.0)),
                            "brightness": 140.0,
                            "contrast": 40.0,
                            "noise_level": 5.0,
                        }
                    }
                },
                "detection": {"status": "ok", "confidence": 0.80, "is_ng": False},
            }
        )

    snap = tracker.snapshot()
    sharp = snap["metrics"]["sharpness"]
    assert sharp["status"] == "ok"
    assert sharp["psi"] > 0.1 and sharp["wasserstein"] > 15.0 and sharp["mmd2"] > 0.0
    assert np.array_equal(tracker._metrics["sharpness"].psi_interior_edges, frozen_edges)
    assert tracker._metrics["sharpness"].mmd_bandwidth == frozen_bw

    # Constant brightness baseline reports degraded_baseline with Wasserstein intact and PSI/MMD² null.
    bright = snap["metrics"]["brightness"]
    assert bright["status"] == "degraded_baseline"
    assert bright["psi"] is None and bright["mmd2"] is None
    assert bright["wasserstein"] == pytest.approx(12.0)


def test_human_override_rate_dedup_conflict_cohort_separation_and_lock_free_read(tmp_path):
    station = Workstation(tmp_path / "overrides.db")
    try:
        store = station.monitor.store
        sess = "real-session"
        base_payload = {
            "trigger": "operator_bookmark",
            "baseline_generation": 2,
            "source": "camera",
            "synthetic": False,
            "injected": False,
            "scenario": "none",
            "inspection_source": {
                "kind": "local_visual",
                "provenance": "upstream",
                "producer": {"name": "padim", "version": "1", "provenance": "upstream", "score_semantics": "anomaly_score"},
            },
            "rule_report": {"drift_type": "product", "drift_detected": True},
            "images": {
                "current": {"storage": "sha256", "version": 1, "sha256": "a" * 64, "bytes": 128, "media_type": "image/png"}
            },
        }
        # Frame 1: upstream NG, human OK -> overridden!
        id1 = store.append(
            sess,
            "incident",
            100.0,
            {**base_payload, "frame": 1, "detection": {"status": "ok", "is_ng": True, "confidence": 0.9}},
        )
        store.append(
            sess,
            "incident_assessment",
            101.0,
            {"incident_id": id1, "schema_version": 2, "outcome": "false_alarm", "note": "ok", "product_verdict": "ok"},
        )

        # Frame 2: upstream NG, human NG -> agreed (not overridden)!
        id2 = store.append(
            sess,
            "incident",
            102.0,
            {
                **base_payload,
                "frame": 2,
                "images": {"current": {"storage": "sha256", "version": 1, "sha256": "b" * 64, "bytes": 128, "media_type": "image/png"}},
                "detection": {"status": "ok", "is_ng": True, "confidence": 0.95},
            },
        )
        store.append(
            sess,
            "incident_assessment",
            103.0,
            {"incident_id": id2, "schema_version": 2, "outcome": "confirmed_change", "note": "ng", "product_verdict": "ng"},
        )

        # Frame 3 bookmarked TWICE with conflicting human product verdicts -> deduplicated scope + conflict_count=1!
        frame3_img = {"current": {"storage": "sha256", "version": 1, "sha256": "c" * 64, "bytes": 128, "media_type": "image/png"}}
        id3_a = store.append(
            sess,
            "incident",
            104.0,
            {**base_payload, "frame": 3, "images": frame3_img, "detection": {"status": "ok", "is_ng": False, "confidence": 0.8}},
        )
        id3_b = store.append(
            sess,
            "incident",
            105.0,
            {**base_payload, "frame": 3, "images": frame3_img, "detection": {"status": "ok", "is_ng": False, "confidence": 0.8}},
        )
        store.append(
            sess,
            "incident_assessment",
            106.0,
            {"incident_id": id3_a, "schema_version": 2, "outcome": "false_alarm", "note": "a", "product_verdict": "ok"},
        )
        store.append(
            sess,
            "incident_assessment",
            107.0,
            {"incident_id": id3_b, "schema_version": 2, "outcome": "confirmed_change", "note": "b", "product_verdict": "ng"},
        )

        # Frame 4: legacy v1 assessment only -> stays in unreviewed_count!
        id4 = store.append(
            sess,
            "incident",
            108.0,
            {
                **base_payload,
                "frame": 4,
                "images": {"current": {"storage": "sha256", "version": 1, "sha256": "d" * 64, "bytes": 128, "media_type": "image/png"}},
                "detection": {"status": "timeout", "is_ng": None, "confidence": None},
            },
        )
        store.append(
            sess,
            "incident_assessment",
            109.0,
            {"incident_id": id4, "outcome": "false_alarm", "note": "legacy v1"},
        )

        # Also bookmark a synthetic demo incident -> goes to demo_proxy cohort, NOT production!
        station.monitor.capture_incident("operator_bookmark")

        # Execute compute_override_stats while another thread holds station.lock (proves lock-free read & no PNG hydration!).
        result_holder: dict[str, Any] = {}
        with station.lock:
            worker = threading.Thread(
                target=lambda: result_holder.update(compute_override_stats(store.path))
            )
            worker.start()
            worker.join(timeout=3.0)
            assert not worker.is_alive()

        prod = result_holder["production"]
        assert prod["scope_count"] == 4
        assert prod["upstream_valid_count"] == 3
        assert prod["upstream_unavailable_count"] == 1
        assert prod["human_decisive_count"] == 2
        assert prod["conflict_count"] == 1
        assert prod["unreviewed_count"] == 1
        assert prod["insufficient_count"] == 0
        assert prod["paired_count"] == 2
        assert prod["overridden_count"] == 1
        assert prod["override_rate"] == pytest.approx(0.5)
        assert prod["pair_coverage"] == pytest.approx(0.5)
        assert result_holder["cohorts"]["demo_proxy"]["scope_count"] == 1
    finally:
        station.close()


def test_http_forecasting_get_no_advance_context_reset_and_commit_isolation(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / "fc_api.db", False)) as client:
        station = client.app.state.station
        first = client.get("/api/forecasting").json()
        second = client.get("/api/forecasting").json()
        # Repeated GETs never close open buckets or advance forecaster state.
        assert first["series"]["sharpness"]["open_bucket"] == second["series"]["sharpness"]["open_bucket"]
        assert first["series"]["sharpness"]["history_buckets"] == second["series"]["sharpness"]["history_buckets"]

        # Configuring while running is rejected with 409.
        assert client.post("/api/capture", json={"action": "start"}).status_code == 200
        assert (
            client.post("/api/forecasting/configure", json={"bucket_seconds": 30}).status_code
            == 409
        )
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200

        # Configuring while paused bumps context_epoch and resets open bucket.
        reconfigured = client.post(
            "/api/forecasting/configure",
            json={"bucket_seconds": 30, "horizons": [1, 3, 6]},
        )
        assert reconfigured.status_code == 200
        body = reconfigured.json()
        assert body["config"]["bucket_seconds"] == 30
        assert body["series"]["sharpness"]["open_bucket"] is None

        # Frame commit failure leaves ForecastRuntime untouched.
        with monkeypatch.context() as mp:
            mp.setattr(
                "src.pipeline.commit_observation",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated_db_fail")),
            )
            assert client.post("/api/capture", json={"action": "sample"}).status_code == 409
        after_fail = client.get("/api/forecasting").json()
        assert after_fail["series"]["sharpness"]["open_bucket"] is None

    # Forecast update failure preserves committed frame measurement without setting capture_error.
    with TestClient(create_app(tmp_path / "fc_err.db", False)) as client2:
        st2 = client2.app.state.station
        frames_before = st2.monitor.frame_count
        monkeypatch.setattr(
            st2.forecasting,
            "observe_committed_frame",
            lambda **kw: (_ for _ in ()).throw(RuntimeError("injected_forecast_boom")),
        )
        assert client2.post("/api/capture", json={"action": "sample"}).status_code == 200
        state_after = client2.get("/api/state").json()
        assert state_after["frame_count"] == frames_before + 1
        assert state_after["capture_error"] == ""
        fc_err = client2.get("/api/forecasting").json()
        assert fc_err["status"] == "error"
        assert "injected_forecast_boom" in fc_err["error"]


def test_subprocess_plugin_worker_and_timeout_isolation_without_silent_fallback(monkeypatch):
    # 1. Built-in registered subprocess plugin executes updates and predictions cleanly.
    sub = SubprocessSeriesForecaster(
        "kalman_holt_subprocess_v1",
        series_name="sharpness",
        bucket_seconds=10,
        horizons=[1, 3],
        timeout_seconds=2.0,
    )
    try:
        sub.reset({"session": "s1", "baseline_generation": 1, "context_epoch": 1})
        for k in range(45):
            sub.update(
                ClosedBucket(
                    bucket_index=k,
                    end_bucket_index=k,
                    start_utc=k * 10.0,
                    end_utc=(k + 1) * 10.0,
                    start_mono=k * 10.0,
                    end_mono=(k + 1) * 10.0,
                    total_count=1,
                    valid_count=1,
                    unavailable_count=0,
                    value=100.0 + 0.2 * k,
                    is_gap=False,
                )
            )
        pred = sub.predict([1, 3])
        assert pred["status"] == "ok"
        assert pred["quantiles"][0]["p50"] is not None
    finally:
        sub.close()

    # 2. Hung plugin times out, kills process, and returns `unavailable` without substituting default forecaster.
    monkeypatch.setitem(
        REGISTERED_FORECAST_PLUGINS,
        "test_slow_plugin",
        RegisteredPluginSpec(
            plugin_id="test_slow_plugin",
            name="Slow Test Plugin",
            version="0.1",
            command_factory=lambda: [sys.executable, "-c", "import time; time.sleep(10)"],
        ),
    )
    slow = SubprocessSeriesForecaster(
        "test_slow_plugin",
        series_name="sharpness",
        bucket_seconds=10,
        horizons=[1],
        timeout_seconds=0.15,
    )
    try:
        slow.reset({"session": "s1", "baseline_generation": 1, "context_epoch": 1})
        out = slow.predict([1])
        assert out["status"] == "unavailable"
        assert "timeout" in out["reason"]
        assert slow.needs_reload
    finally:
        slow.close()


def test_real_assessment_v2_override_rate_nonblocking_plugin_horizon3_and_missing_window_aging(
    tmp_path, monkeypatch
):
    # 1. Horizons `[3]` (without `1`) still activates frozen 1-step changepoint & residual bias adapter!
    fc_h3 = InProcessSeriesForecaster(series_name="sharpness", bucket_seconds=10, horizons=[3])
    fc_h3.reset({"context_epoch": 1})
    for k in range(35):
        y = 150.0 if k < 20 else 95.0
        fc_h3.update(
            ClosedBucket(
                bucket_index=k,
                end_bucket_index=k,
                start_utc=k * 10.0,
                end_utc=(k + 1) * 10.0,
                start_mono=k * 10.0,
                end_mono=(k + 1) * 10.0,
                total_count=1,
                valid_count=1,
                unavailable_count=0,
                value=y,
                is_gap=False,
            )
        )
    pred_h3 = fc_h3.predict([3])
    assert pred_h3["changepoint"]["last_detected"] is not None
    assert abs(fc_h3.adapter.bias) > 0.0

    # 2. Missing observations age out old valid values in DistributionShiftTracker!
    tracker = DistributionShiftTracker()
    ref_40 = [{"sharpness": 100.0 + i * 0.5, "brightness": 120.0 + i * 0.2, "contrast": 35.0 + i * 0.1, "noise_level": 4.0 + i * 0.05} for i in range(40)]
    ref_recs = [DetectionRecord(timestamp=float(i), detected=False, confidence=0.85 + 0.001 * i, is_ng=False) for i in range(40)]
    tracker.reset_context(
        baseline_generation=1,
        regime_version=None,
        baseline={"sample_count": 40, "quality_samples": ref_40},
        reference_records=ref_recs,
        inspection_source={"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
    )
    for _ in range(40):
        tracker.observe_frame(
            {
                "inspection_source": {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
                "rule_report": {"metrics": {"image_quality": {"sharpness": 105.0, "brightness": 125.0, "contrast": 36.0, "noise_level": 4.2}}},
                "detection": {"status": "ok", "confidence": 0.86, "is_ng": False},
            }
        )
    assert tracker.snapshot()["metrics"]["confidence"]["status"] == "ok"
    for _ in range(240):
        tracker.observe_frame(
            {
                "inspection_source": {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"},
                "rule_report": {"metrics": {"image_quality": {"sharpness": 105.0, "brightness": 125.0, "contrast": 36.0, "noise_level": 4.2}}},
                "detection": {"status": "timeout", "confidence": None, "is_ng": None},
            }
        )
    conf_after_missing = tracker.snapshot()["metrics"]["confidence"]
    assert conf_after_missing["valid_current_count"] == 16
    assert conf_after_missing["status"] == "insufficient_current_samples"

    # 3. Real HTTP `POST .../assessment` (`assessment_version=2`) is paired by `override_stats`,
    # AND slow subprocess plugin NEVER blocks `Workstation.lock`!
    monkeypatch.setitem(
        REGISTERED_FORECAST_PLUGINS,
        "test_blocking_plugin",
        RegisteredPluginSpec(
            plugin_id="test_blocking_plugin",
            name="Slow Plugin",
            version="0.1",
            command_factory=lambda: [sys.executable, "-c", "import time; time.sleep(5)"],
        ),
    )
    with TestClient(create_app(tmp_path / "real_v2_override.db", False)) as client:
        station = client.app.state.station
        # Record a real-upstream incident and submit AssessmentV2 through the real HTTP endpoint!
        station.monitor.source = "camera"
        station.monitor.inspection_source = {
            "kind": "local_visual",
            "provenance": "upstream",
            "producer": {"name": "padim", "version": "1", "provenance": "upstream", "score_semantics": "anomaly_score"},
        }
        station.monitor.latest = {
            **station.monitor.latest,
            "source": "camera",
            "synthetic": False,
            "injected": False,
            "detection": {"detected": True, "status": "ok", "is_ng": True, "confidence": None, "metadata": {}},
        }
        inc_id = station.monitor.capture_incident("operator_bookmark")
        sess = station.monitor.session
        assess_res = client.post(
            f"/api/sessions/{sess}/incidents/{inc_id}/assessment",
            json={"outcome": "false_alarm", "note": "human checked ok", "product_verdict": "ok"},
        )
        assert assess_res.status_code == 200
        fc_before = client.get("/api/forecasting").json()
        prod_stats = fc_before["override_stats"]["production"]
        assert prod_stats["paired_count"] == 1
        assert prod_stats["overridden_count"] == 1
        assert prod_stats["override_rate"] == pytest.approx(1.0)

        # Configure slow plugin and verify `station.lock` and `/api/forecasting` return immediately without blocking!
        t0 = time.perf_counter()
        cfg = client.post(
            "/api/forecasting/configure",
            json={"forecaster": "plugin", "plugin_id": "test_blocking_plugin", "plugin_timeout_seconds": 0.4},
        )
        assert cfg.status_code == 200
        snap_fast = client.get("/api/forecasting")
        assert snap_fast.status_code == 200
        assert (time.perf_counter() - t0) < 0.35
        got_lock = station.lock.acquire(timeout=0.05)
        assert got_lock
        station.lock.release()


def test_plugin_cache_invalidation_gap_refresh_and_bounded_queue(tmp_path, monkeypatch):
    # 1. Built-in subprocess plugin refreshes `_cached_prediction` to `warmup/0` after >=3 gap buckets,
    # AND synchronously invalidates `_cached_prediction` on `reset_context` before async worker executes!
    EvidenceStore(tmp_path / "plugin_cache.db")
    rt = ForecastRuntime(tmp_path / "plugin_cache.db", enabled=True)
    try:
        src = {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"}
        base = {"sample_count": 35, "quality_samples": [{"sharpness": 100.0, "brightness": 120.0, "contrast": 35.0, "noise_level": 4.0}] * 35}
        rt.configure(
            ForecastConfigureCommand(
                forecaster="plugin",
                plugin_id="kalman_holt_subprocess_v1",
                series=["sharpness"],
                bucket_seconds=10,
                horizons=[1],
                plugin_timeout_seconds=2.0,
            )
        )
        rt.reset_context(
            session="s1",
            baseline_generation=1,
            context_epoch=1,
            regime_version_id=None,
            baseline=base,
            reference_records=None,
            inspection_source=src,
            thresholds=None,
        )
        assert rt._plugin_executor is not None
        assert rt._plugin_executor.flush(timeout=5.0)

        for k in range(65):
            rt.observe_committed_frame(
                latest={
                    "inspection_source": src,
                    "rule_report": {"metrics": {"image_quality": {"sharpness": 100.0 + 0.1 * k}}},
                },
                captured_utc=float(k * 10 + 1),
                captured_mono=float(k * 10 + 1),
            )
        assert rt._plugin_executor.flush(timeout=5.0)
        snap_ok = rt.snapshot_in_lock()["series"]["sharpness"]["envelope"]
        assert snap_ok["status"] == "ok"
        assert snap_ok["valid_bucket_count"] >= 60

        # Feed missing-value buckets (3+ consecutive gap buckets close when bucket 69 opens):
        for k in range(65, 70):
            rt.observe_committed_frame(
                latest={"inspection_source": src, "rule_report": {"metrics": {"image_quality": {}}}},
                captured_utc=float(k * 10 + 1),
                captured_mono=float(k * 10 + 1),
            )
        assert rt._plugin_executor.flush(timeout=5.0)
        snap_gap = rt.snapshot_in_lock()["series"]["sharpness"]["envelope"]
        assert snap_gap["status"] == "warmup"
        assert snap_gap["valid_bucket_count"] == 0
        assert snap_gap["gap_reset_count"] == 1

        # Re-warm to `ok` again, then call `reset_context` and inspect IMMEDIATELY (without flushing worker):
        for k in range(70, 136):
            rt.observe_committed_frame(
                latest={
                    "inspection_source": src,
                    "rule_report": {"metrics": {"image_quality": {"sharpness": 98.0 + 0.05 * k}}},
                },
                captured_utc=float(k * 10 + 1),
                captured_mono=float(k * 10 + 1),
            )
        assert rt._plugin_executor.flush(timeout=5.0)
        assert rt.snapshot_in_lock()["series"]["sharpness"]["envelope"]["status"] == "ok"

        rt.reset_context(
            session="s1",
            baseline_generation=1,
            context_epoch=2,
            regime_version_id=None,
            baseline=base,
            reference_records=None,
            inspection_source=src,
            thresholds=None,
        )
        # Immediately synchronous — before background thread runs!
        snap_reset_immediate = rt.snapshot_in_lock()["series"]["sharpness"]["envelope"]
        assert snap_reset_immediate["context"]["context_epoch"] == 2
        assert snap_reset_immediate["status"] == "warmup"
        assert snap_reset_immediate["valid_bucket_count"] == 0
    finally:
        rt.close()

    # 2. Bounded `_BoundedPluginWorker` never accumulates unbounded pending tasks when plugin stalls.
    monkeypatch.setitem(
        REGISTERED_FORECAST_PLUGINS,
        "test_stall_bounded",
        RegisteredPluginSpec(
            plugin_id="test_stall_bounded",
            name="Stall Bounded",
            version="0.1",
            command_factory=lambda: [sys.executable, "-c", "import time; time.sleep(10)"],
        ),
    )
    EvidenceStore(tmp_path / "plugin_bounded.db")
    rt_bounded = ForecastRuntime(tmp_path / "plugin_bounded.db", enabled=True)
    try:
        src = {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"}
        base = {"sample_count": 35, "quality_samples": [{"sharpness": 100.0}] * 35}
        rt_bounded.configure(
            ForecastConfigureCommand(
                forecaster="plugin",
                plugin_id="test_stall_bounded",
                series=["sharpness"],
                bucket_seconds=10,
                horizons=[1],
                plugin_timeout_seconds=3.0,
            )
        )
        rt_bounded.reset_context(
            session="s1",
            baseline_generation=1,
            context_epoch=1,
            regime_version_id=None,
            baseline=base,
            reference_records=None,
            inspection_source=src,
            thresholds=None,
        )
        for k in range(320):
            rt_bounded.observe_committed_frame(
                latest={
                    "inspection_source": src,
                    "rule_report": {"metrics": {"image_quality": {"sharpness": 100.0}}},
                },
                captured_utc=float(k * 10 + 1),
                captured_mono=float(k * 10 + 1),
            )
            assert rt_bounded._plugin_executor.pending_count() <= 64
            assert rt_bounded._plugin_executor.pending_bucket_count() <= 256
        env_overflow = rt_bounded.snapshot_in_lock()["series"]["sharpness"]["envelope"]
        assert env_overflow["status"] == "unavailable"
        assert env_overflow["reason"] == "plugin_queue_overflow"

        # Mixed cleanup + step submissions also obey strict total slot ceiling `<= 64`:
        for _ in range(100):
            rt_bounded._plugin_executor.submit_cleanup(lambda: None)
            rt_bounded._plugin_executor.submit_step(lambda: None)
            assert rt_bounded._plugin_executor.pending_count() <= 64
    finally:
        rt_bounded.close()


def test_api_configure_adaptation_and_conformal_flags_and_plugin_forwarding(tmp_path):
    app = create_app(database=tmp_path / "cfg_flags.db")
    with TestClient(app) as client:
        assert client.post("/api/capture", json={"action": "pause"}).status_code == 200
        initial = client.get("/api/forecasting").json()
        assert initial["config"]["enable_adaptation"] is True
        assert initial["config"]["enable_conformal"] is True
        assert any(
            p["plugin_id"] == "kalman_holt_subprocess_v1"
            for p in initial["registered_plugins"]
        )

        updated = client.post(
            "/api/forecasting/configure",
            json={
                "bucket_seconds": 30,
                "horizons": [1, 3, 6],
                "series": ["sharpness", "brightness"],
                "forecaster": "kalman_holt_v1",
                "enable_adaptation": False,
                "enable_conformal": False,
            },
        )
        assert updated.status_code == 200
        snap = updated.json()
        assert snap["config"]["bucket_seconds"] == 30
        assert snap["config"]["enable_adaptation"] is False
        assert snap["config"]["enable_conformal"] is False
        assert (
            snap["forecaster_identity"]["config_sha256"]
            != initial["forecaster_identity"]["config_sha256"]
        )
        assert (
            snap["forecaster_identity"]["parameters"]["adaptation"]["enabled"]
            is False
        )
        assert (
            snap["forecaster_identity"]["parameters"]["conformal"]["enabled"]
            is False
        )

    # Verify subprocess plugin also receives `enable_adaptation=False, enable_conformal=False`
    EvidenceStore(tmp_path / "plugin_flags.db")
    rt = ForecastRuntime(tmp_path / "plugin_flags.db", enabled=True)
    try:
        src = {"kind": "reference_residual_demo", "provenance": "synthetic_fixture"}
        base = {"sample_count": 35, "quality_samples": [{"sharpness": 100.0}] * 35}
        rt.configure(
            ForecastConfigureCommand(
                forecaster="plugin",
                plugin_id="kalman_holt_subprocess_v1",
                series=["sharpness"],
                bucket_seconds=10,
                horizons=[1],
                enable_adaptation=False,
                enable_conformal=False,
                plugin_timeout_seconds=3.0,
            )
        )
        rt.reset_context(
            session="s-flags",
            baseline_generation=1,
            context_epoch=1,
            regime_version_id=None,
            baseline=base,
            reference_records=None,
            inspection_source=src,
            thresholds=None,
        )
        for k in range(36):
            rt.observe_committed_frame(
                latest={
                    "inspection_source": src,
                    "rule_report": {
                        "metrics": {"image_quality": {"sharpness": 100.0 + k * 0.5}}
                    },
                },
                captured_utc=float(k * 10 + 1),
                captured_mono=float(k * 10 + 1),
            )
        assert rt._plugin_executor.flush(timeout=5.0)
        env = rt.snapshot_in_lock()["series"]["sharpness"]["envelope"]
        assert env["status"] == "ok"
        assert env["quantiles"][0]["reason"] == "conformal_disabled"
        assert env["quantiles"][0]["p50"] is not None
        assert env["quantiles"][0]["p10"] is None
        assert env["quantiles"][0]["p90"] is None
    finally:
        rt.close()
