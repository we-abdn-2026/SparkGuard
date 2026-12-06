"""One-click full-load synthetic showcase environment for Spark Guard V2.

Creates an isolated demo workspace (never touching default production/Lab DBs),
seeds real synthetic regimes, warmed-up streaming forecasting + PSI/MMD shift,
heatmap-bearing incidents, 4D human assessments, CBR fault memory, hard-case
enrollment, and a completed Lab rolling-origin forecast backtest, then serves
the single-port dual-workspace app.

All seeded samples remain explicitly tagged as `synthetic` / `synthetic_clock`
and never represent real factory acceptance.
"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import time
import uuid

import cv2
import numpy as np
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.api.app import create_app
from src.fault_cases import publish_fault_case
from src.forecasting.contracts import (
    BucketPolicySpec,
    ClockPolicySpec,
    ForecastBacktestCommand,
    ForecasterSpec,
    SyntheticDegradationSpec,
)
from src.frame_processing import measure_observation
from src.hard_cases import enroll_incident_hard_case
from src.human_facts import DispositionAction, RecoveryEvidenceRef, RecoveryObservation
from src.inspection.camera import DummyCamera
from src.regimes import (
    ActivateRegimeCommand,
    CreateRegimeCommand,
    CurrentBaselineSource,
    ExpectedObservationContext,
    PublishedDatasetSource,
    RegimeMetadata,
)


def _with_sensor_jitter(reference: np.ndarray, seed: int) -> np.ndarray:
    """Add tiny deterministic camera-sensor jitter so normal baselines have non-zero natural spread."""
    rng = np.random.default_rng(seed)
    alpha = float(rng.uniform(0.975, 1.025))
    beta = float(rng.uniform(-2.5, 2.5))
    sigma = float(rng.uniform(0.8, 2.2))
    jittered = reference.astype(np.float32) * alpha + beta + rng.normal(0.0, sigma, reference.shape)
    return np.clip(jittered, 0, 255).astype(np.uint8)


def _create_showcase_dataset(output: Path) -> Path:
    """Create a 70-sample synthetic PCB dataset (35 baseline + 35 evaluation)."""
    output.mkdir(parents=True, exist_ok=True)
    camera = DummyCamera()
    camera.open()
    _, reference = camera.read()
    camera.close()
    samples = []
    for index in range(70):
        image = _with_sensor_jitter(reference, 202600 + index)
        perturbation, cause = "none", "none"
        if 45 <= index < 58:
            image = cv2.GaussianBlur(image, (25, 25), 6)
            perturbation, cause = "focus_change", "optical"
        elif index >= 58:
            image = cv2.convertScaleAbs(image, alpha=0.58)
            perturbation, cause = "light_fade", "illumination"
        filename = f"showcase-{index:03d}.png"
        if not cv2.imwrite(str(output / filename), image):
            raise RuntimeError("Cannot write showcase dataset image")
        samples.append(
            {
                "id": f"showcase-{index:03d}",
                "batch": "showcase-ref" if index < 35 else "showcase-eval",
                "path": filename,
                "split": "baseline" if index < 35 else "evaluation",
                "origin": "synthetic",
                "perturbation": perturbation,
                "conditions": {"fixture": "DummyCamera PCB", "mode": "showcase_demo"},
                "label": {
                    "defect": "unknown",
                    "cause": cause,
                    "note": "合成演示场景标签，仅用于功能展示，不构成真实缺陷真值。",
                },
            }
        )
    manifest_path = output / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "PCB V2 综合合成演示集",
                "description": "35 帧基线 + 35 帧评估（含正常、软件失焦、光照衰减），满足偏移统计满窗与单端口 Lab 回放／时序回测演示。",
                "samples": samples,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return manifest_path


def _context_for(station) -> ExpectedObservationContext:
    ctx = station.observation_context()
    return ExpectedObservationContext(
        session=ctx["session"],
        baseline_generation=ctx["baseline_generation"],
        context_epoch=ctx["context_epoch"],
    )


def _recover_alert(station, max_frames: int = 16) -> None:
    station.scenario = "none"
    for _ in range(max_frames):
        station.sample()
        if not station.monitor.alerts.snapshot().get("active"):
            break


def _trigger_new_incident(station, scenario: str, intensity: float, previous_ids: set[int]) -> dict:
    station.scenario = scenario
    station.intensity = intensity
    for _ in range(6):
        station.sample()
        incidents = station.monitor.store.all_events(station.monitor.session, kind="incident")
        if incidents and incidents[-1]["id"] not in previous_ids:
            return incidents[-1]
    incident_id = station.monitor.capture_incident()
    return station.monitor.store.event(station.monitor.session, incident_id)


def seed_showcase_workstations(station, lab, staging_dir: Path) -> dict:
    """Populate live Production + Lab instances with genuine end-to-end V2 synthetic evidence."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    summary: dict = {"origin": "synthetic", "scope": "interactive_showcase_only"}

    # 1. Import a 50-sample synthetic dataset into shared assets so Lab & Regimes can use it.
    manifest_path = _create_showcase_dataset(staging_dir / "dataset-src")
    with station.shared_assets.write_scope():
        dataset_summary = station.datasets.import_manifest(manifest_path)
    dataset_id = dataset_summary["id"]
    summary["dataset_id"] = dataset_id

    # 1.5 Recalibrate with 35 naturally jittered reference frames so PSI/Wasserstein/RBF-MMD2 are valid & ok.
    with station.lock:
        ref_base = station.monitor.read()
        ref_images = [_with_sensor_jitter(ref_base, 2026500 + idx) for idx in range(35)]
        station.monitor.calibrate(
            reference_images=ref_images,
            note="演示基线（35 帧带自然传感器微抖动的合成参考）",
        )
        station.on_context_changed()

    # 2. Register two immutable production regimes and explicitly activate Regime 1.
    regime_a_id = str(uuid.uuid4())
    regime_a = station.regimes.create_regime(
        station,
        CreateRegimeCommand(
            regime_id=regime_a_id,
            metadata=RegimeMetadata(
                recipe_code="PCB-A102-STD",
                name="A102 标准环光取景（合成演示）",
                description="默认标准照明与焦段参考包，用于展示多工况管理与特征建议。",
            ),
            reference_source=CurrentBaselineSource(kind="current_baseline"),
            expected_context=_context_for(station),
        ),
        actor="showcase-admin",
    )
    regime_b_id = str(uuid.uuid4())
    regime_b = station.regimes.create_regime(
        station,
        CreateRegimeCommand(
            regime_id=regime_b_id,
            metadata=RegimeMetadata(
                recipe_code="PCB-B204-ALT",
                name="B204 备用批次参考（合成演示）",
                description="基于共享合成数据集发布的第二套不可变工况参考包。",
            ),
            reference_source=PublishedDatasetSource(
                kind="published_dataset", dataset_id=dataset_id
            ),
        ),
        actor="showcase-admin",
    )
    regime_a_version_id = (
        regime_a.get("latest_version") or regime_a["versions"][0]
    )["version_id"]
    station.regimes.activate_regime(
        station,
        regime_a_id,
        ActivateRegimeCommand(
            version_id=regime_a_version_id,
            expected_context=_context_for(station),
            note="演示初始化：激活 A102 标准工况",
        ),
        actor="showcase-admin",
    )
    summary["regimes"] = [regime_a_id, regime_b_id]

    # 3. Warm up streaming forecasting (Kalman + Holt + Conformal + TTD) & PSI/Wasserstein/MMD2
    #    using 86 genuinely measured synthetic observations spaced 10s apart in the past.
    bucket_sec = int(station.forecasting.config.bucket_seconds)
    total_buckets = 86
    now_utc = time.time()
    now_mono = time.monotonic()
    start_utc = now_utc - (total_buckets + 1) * bucket_sec
    start_mono = now_mono - (total_buckets + 1) * bucket_sec
    with station.lock:
        monitor = station.monitor
        base_frame = monitor.read()
        for step in range(total_buckets):
            # Keep first 50 buckets stable to calibrate conformal residuals, then ramp gentle optical decay.
            if step < 50:
                scenario_name, intensity_val = "none", 0.0
            else:
                progress = (step - 49) / float(total_buckets - 49)
                intensity_val = round(0.08 + 0.34 * progress, 3)
                scenario_name = "focus_change"
            measured = measure_observation(
                monitor,
                base_frame.copy(),
                scenario=scenario_name,
                intensity=intensity_val,
                detection_record=None,
            )
            station.forecasting.observe_committed_frame(
                latest=measured.latest,
                captured_utc=start_utc + step * bucket_sec,
                captured_mono=start_mono + step * bucket_sec,
            )
        # Sample 18 normal frames into live history so Monitor & Baseline distributions are rich.
        station.scenario = "none"
        for _ in range(18):
            station.sample()

    seen_incidents: set[int] = set()

    # 4. Trigger Incident 1 (Focus Drift) -> Recover -> 4D Assessment -> Publish CBR + Hard-Case.
    with station.lock:
        inc1 = _trigger_new_incident(station, "focus_change", 0.85, seen_incidents)
        seen_incidents.add(inc1["id"])
        _recover_alert(station)
        now_dt = datetime.now(timezone.utc)
        assess1_id = station.monitor.record_incident_assessment(
            station.monitor.session,
            inc1["id"],
            "confirmed_change",
            "合成演示：镜头失焦导致清晰度骤降，清洁并重新对焦后连续帧恢复正常。",
            actor="showcase-operator",
            product_verdict="ok",
            drift_verdict="drift",
            disposition_action=DispositionAction(
                action="clean_optics",
                note="清洁镜头并核验对焦环锁紧",
                performed_at=now_dt,
            ),
            recovery_observation=RecoveryObservation(
                status="recovered",
                observed_at=now_dt,
                evidence=[
                    RecoveryEvidenceRef(
                        session=station.monitor.session,
                        baseline_generation=station.monitor.baseline_generation,
                        frame=station.monitor.frame_count,
                    )
                ],
                note="连续帧清晰度回升至基线范围内",
            ),
        )
    fault_case = publish_fault_case(
        station,
        session=station.monitor.session,
        incident_id=inc1["id"],
        assessment_id=assess1_id,
        actor="showcase-operator",
    )
    inc1_hydrated = station.monitor.store.event(station.monitor.session, inc1["id"])
    import base64
    import hashlib

    inc1_img_sha = hashlib.sha256(
        base64.b64decode(inc1_hydrated["payload"]["images"]["current"])
    ).hexdigest()
    hard_case = enroll_incident_hard_case(
        station,
        session=station.monitor.session,
        incident_id=inc1["id"],
        assessment_id=assess1_id,
        image_sha256=inc1_img_sha,
        actor="showcase-operator",
    )
    summary["incident_confirmed_id"] = inc1["id"]
    summary["fault_case_id"] = fault_case["case_id"]
    summary["hard_case_batch_id"] = hard_case["batch_id"]

    # 5. Trigger Incident 2 (Light Fade) -> Recover -> False Alarm + OK (feeds override rate stats).
    with station.lock:
        inc2 = _trigger_new_incident(station, "light_fade", 0.72, seen_incidents)
        seen_incidents.add(inc2["id"])
        _recover_alert(station)
        station.monitor.record_incident_assessment(
            station.monitor.session,
            inc2["id"],
            "false_alarm",
            "合成演示：短时光照波动触发误报，复核确认产品本体合格（用于展示误报推翻统计）。",
            actor="showcase-operator",
            product_verdict="ok",
            drift_verdict="no_drift",
            disposition_action=DispositionAction(
                action="inspect",
                note="现场目视核验产品无异常",
                performed_at=datetime.now(timezone.utc),
            ),
        )
    summary["incident_false_alarm_id"] = inc2["id"]

    # 6. Trigger Incident 3 (Product Defect) -> Leave Pending with Heatmap + Spatial Evidence + CBR match.
    with station.lock:
        inc3 = _trigger_new_incident(station, "product_defect", 0.92, seen_incidents)
        seen_incidents.add(inc3["id"])
        station.scenario = "none"
    summary["incident_pending_id"] = inc3["id"]

    # 7. Populate Lab: run a complete fixed replay AND a completed rolling-origin forecast backtest.
    with lab.lock:
        lab.prepare_replay(dataset_id)
        total_eval = len(lab.replay["samples"])
        for _ in range(total_eval):
            lab.sample()
    summary["lab_replay_session"] = lab.monitor.session

    backtest_job = lab.forecast_backtests.submit(
        ForecastBacktestCommand(
            dataset_id=dataset_id,
            series=["sharpness", "brightness"],
            horizons=[1, 3, 6],
            bucket_policy=BucketPolicySpec(bucket_seconds=10),
            clock_policy=ClockPolicySpec(
                mode="synthetic_clock",
                synthetic_start_utc="2026-01-01T00:00:00+00:00",
                synthetic_step_seconds=10.0,
            ),
            initial_training_buckets=10,
            origin_stride=1,
            forecaster_specs=[
                ForecasterSpec(spec_id="kalman_holt_full", algorithm="kalman_holt_v1"),
                ForecasterSpec(
                    spec_id="kalman_only",
                    algorithm="kalman_v1",
                    enable_adaptation=False,
                ),
                ForecasterSpec(
                    spec_id="damped_holt_only",
                    algorithm="damped_holt_v1",
                    enable_adaptation=False,
                ),
            ],
            synthetic_degradation=SyntheticDegradationSpec(
                kind="linear_drift",
                target_series="sharpness",
                start_bucket_offset=4,
                magnitude=-18.0,
                seed=2026,
            ),
        )
    )
    deadline = time.monotonic() + 30.0
    job_status = backtest_job
    while time.monotonic() < deadline:
        job_status = lab.forecast_backtests.get_job(backtest_job["job_id"])
        if job_status["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    if job_status["status"] != "succeeded":
        raise RuntimeError(f"演示时序回测未成功：{job_status}")
    summary["lab_backtest_job_id"] = job_status["job_id"]
    summary["lab_backtest_report_id"] = job_status["report_id"]
    return summary


def create_showcase_app(root_dir: Path, *, serve_frontend: bool = True):
    database = (root_dir / "evidence.db").resolve()
    base_app = create_app(database=database, serve_frontend=serve_frontend)
    original_lifespan = base_app.router.lifespan_context

    @asynccontextmanager
    async def showcase_lifespan(app):
        async with original_lifespan(app):
            summary = seed_showcase_workstations(
                app.state.station, app.state.lab, root_dir / "staging"
            )
            app.state.showcase_summary = summary
            yield

    base_app.router.lifespan_context = showcase_lifespan
    return base_app


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8506, help="Showcase HTTP port (default: 8506)")
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT / "data/showcase",
        help="Isolated showcase data directory (default: data/showcase)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset existing showcase directory before seeding",
    )
    parser.add_argument(
        "--seed-only",
        action="store_true",
        help="Seed the showcase database and print summary without starting uvicorn",
    )
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if not args.seed_only and not (ROOT / "frontend/dist/index.html").is_file():
        parser.error("Build the frontend first: npm run build --prefix frontend")

    root_dir = args.root.expanduser().resolve()
    if root_dir == (ROOT / "data/db").resolve() or root_dir == (ROOT / "data/lab").resolve():
        parser.error("Showcase directory must not overlap default production or Lab data directories")
    if root_dir.exists():
        if not args.reset:
            parser.error(
                f"Showcase directory already exists: {root_dir} (pass --reset to rebuild fresh)"
            )
        shutil.rmtree(root_dir)
    root_dir.mkdir(parents=True, exist_ok=True)

    if args.seed_only:
        from fastapi.testclient import TestClient

        app = create_showcase_app(root_dir, serve_frontend=False)
        with TestClient(app):
            print(json.dumps(app.state.showcase_summary, ensure_ascii=False, indent=2))
        return 0

    app = create_showcase_app(root_dir, serve_frontend=True)
    url = f"http://127.0.0.1:{args.port}"
    print(f"\nSpark Guard V2 满载合成演示已准备就绪：{url}", flush=True)
    print("推荐体验路径（全部数据均明确标为 synthetic 演示）：", flush=True)
    print(f"  1. 实时监测 / 工况切换 / 满窗时序预测与 TTD：{url}/#monitor", flush=True)
    print(f"  2. 热力图叠加 / 空间语义 / RCA 取证 / CBR 故障库：{url}/#review", flush=True)
    print(f"  3. 多工况管理与 PSI/Wasserstein/MMD² 偏移表：{url}/#baseline", flush=True)
    print(f"  4. v4 几何多边形 ROI 绘制器与视觉管理：{url}/#settings/vision", flush=True)
    print(f"  5. 班次交接简报与合规审计证据包：{url}/#settings/maintenance", flush=True)
    print(f"  6. 单端口研发实验台 · 时序滚动回测报告：{url}/#lab/evaluation/forecasting\n", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
