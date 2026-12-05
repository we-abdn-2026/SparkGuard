"""Leak-free rolling-origin forecasting backtest engine and bounded Lab async job runner."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
from pathlib import Path
import platform
import threading
import time
from typing import TYPE_CHECKING, Any
import uuid

import numpy as np
import scipy

from src.datasets import digest
from src.forecasting.bucketing import SeriesBucketer
from src.forecasting.contracts import (
    ClosedBucket,
    FORECAST_CONTRACT_VERSION,
    FORECAST_SCHEMA_VERSION,
    ForecastBacktestCommand,
    ForecasterSpec,
    SERIES_UNITS,
    SyntheticDegradationSpec,
)
from src.forecasting.identity import (
    build_forecast_evaluation_identity,
    build_forecaster_identity,
)
from src.forecasting.plugins import SubprocessSeriesForecaster, get_registered_plugin
from src.forecasting.reports import ForecastReportStore
from src.forecasting.runtime import InProcessSeriesForecaster
from src.inspection.results import detection_record
from src.monitoring import DetectionRecord
from src.monitoring.image_analyzer import ImageQualityAnalyzer
from src.monitoring.measurement import grayscale, reference_detection
from src.sqlite_store import connect

if TYPE_CHECKING:
    from src.asset_io import SharedAssets


def parse_strict_capture_utc(raw: Any) -> float:
    """Parse timezone-aware ISO-8601 capture timestamp; reject missing, naive or synthetic indices."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("真实时间回测要求每个样本具备非空 captured_at 时间戳")
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"样本 captured_at 不是有效的 ISO-8601 时间戳：{raw!r}") from exc
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(f"真实时间回测要求样本 captured_at 包含显式时区：{raw!r}")
    ts = dt.timestamp()
    if not math.isfinite(ts):
        raise ValueError("样本时间戳非有限数值")
    return float(ts)


def _pinball_loss(actual: float, pred_q: float, quantile: float) -> float:
    diff = actual - pred_q
    return float(max(quantile * diff, (quantile - 1.0) * diff))


def _smape_term(actual: float, pred: float) -> float:
    denom = abs(actual) + abs(pred)
    if denom == 0.0:
        return 0.0
    return float(2.0 * abs(actual - pred) / denom)


def _latency_summary(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {"count": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    arr = np.asarray(samples_ms, dtype=np.float64)
    return {
        "count": int(arr.size),
        "p50_ms": round(float(np.quantile(arr, 0.50)), 4),
        "p95_ms": round(float(np.quantile(arr, 0.95)), 4),
        "max_ms": round(float(np.max(arr)), 4),
    }


def _apply_test_segment_degradation(
    buckets: list[ClosedBucket],
    *,
    test_start_bucket_pos: int,
    spec: SyntheticDegradationSpec,
) -> tuple[list[ClosedBucket], dict[str, Any]]:
    """Apply reproducible synthetic degradation strictly inside the evaluation/test segment."""
    rng = np.random.default_rng(spec.seed)
    inject_pos = test_start_bucket_pos + int(spec.start_bucket_offset)
    out: list[ClosedBucket] = []
    injected_at_utc: float | None = None
    injected_bucket_index: int | None = None

    for pos, b in enumerate(buckets):
        if pos < inject_pos or b.is_gap or b.value is None:
            out.append(b)
            continue
        if injected_at_utc is None:
            injected_at_utc = b.end_utc
            injected_bucket_index = b.bucket_index
        rel = pos - inject_pos + 1
        if spec.kind == "linear_drift":
            delta = float(spec.magnitude) * (float(rel) / 10.0)
        elif spec.kind == "step_shift":
            delta = float(spec.magnitude)
        else:
            delta = float(rng.normal(loc=0.0, scale=max(1e-6, abs(float(spec.magnitude)))))
        new_val = float(b.value) + delta
        if spec.target_series in ("ng_rate", "confidence"):
            new_val = max(0.0, min(1.0, new_val))
        out.append(
            ClosedBucket(
                bucket_index=b.bucket_index,
                end_bucket_index=b.end_bucket_index,
                start_utc=b.start_utc,
                end_utc=b.end_utc,
                start_mono=b.start_mono,
                end_mono=b.end_mono,
                total_count=b.total_count,
                valid_count=b.valid_count,
                unavailable_count=b.unavailable_count,
                value=new_val,
                is_gap=False,
                gap_span=b.gap_span,
            )
        )

    meta = {
        "simulated": True,
        "kind": spec.kind,
        "target_series": spec.target_series,
        "start_bucket_offset": spec.start_bucket_offset,
        "magnitude": spec.magnitude,
        "seed": spec.seed,
        "injected_bucket_index": injected_bucket_index,
        "injected_at_utc": None if injected_at_utc is None else round(injected_at_utc, 6),
    }
    return out, meta


def _instantiate_candidate(
    spec: ForecasterSpec,
    *,
    series_name: str,
    bucket_seconds: int,
    horizons: list[int],
) -> Any:
    if spec.algorithm == "plugin":
        assert spec.plugin_id is not None
        return SubprocessSeriesForecaster(
            spec.plugin_id,
            series_name=series_name,
            bucket_seconds=bucket_seconds,
            horizons=horizons,
            timeout_seconds=spec.plugin_timeout_seconds,
            enable_adaptation=spec.enable_adaptation,
            enable_conformal=spec.enable_conformal,
        )
    return InProcessSeriesForecaster(
        series_name=series_name,
        bucket_seconds=bucket_seconds,
        horizons=horizons,
        algorithm=spec.algorithm,
        enable_adaptation=spec.enable_adaptation,
        enable_conformal=spec.enable_conformal,
    )


def validate_backtest_inputs(
    command: ForecastBacktestCommand,
    shared_assets: "SharedAssets",
) -> dict[str, Any]:
    """Validate dataset, result package, plugins and real/synthetic clock policy before queueing."""
    for spec in command.forecaster_specs:
        if spec.algorithm == "plugin" and spec.plugin_id:
            get_registered_plugin(spec.plugin_id)

    with shared_assets.read_scope(map_os_error=True):
        manifest = shared_assets.datasets.load(command.dataset_id)
        package = shared_assets.results.load(command.result_id) if command.result_id else None

    if package is not None and package.get("dataset_id") != command.dataset_id:
        raise ValueError("检测结果包与所选数据集不匹配")

    samples = manifest.get("samples") or []
    if len(samples) < 6:
        raise ValueError("回测数据集样本数量过少（至少需要 6 个样本）")

    if command.clock_policy.mode == "real_capture_time":
        parsed_times = [parse_strict_capture_utc(s.get("captured_at")) for s in samples]
        base_times = [
            t for s, t in zip(samples, parsed_times) if s.get("split") == "baseline"
        ]
        eval_times = [
            t for s, t in zip(samples, parsed_times) if s.get("split") == "evaluation"
        ]
        if base_times and eval_times and min(eval_times) < max(base_times):
            raise ValueError("真实时间回测拒绝：评估分区采集时间早于基线分区末尾，存在时间倒流")
    else:
        parse_strict_capture_utc(command.clock_policy.synthetic_start_utc)

    semantics = (
        ((package or {}).get("producer") or {}).get("score_semantics")
        if package is not None
        else "decision_confidence"
    )
    if "anomaly_score" in command.series and semantics != "anomaly_score":
        raise ValueError("当前检测源分数语义不是 anomaly_score，无法回测 anomaly_score 序列")
    if "confidence" in command.series and semantics == "anomaly_score":
        raise ValueError("当前检测源为异常分数语义（anomaly_score），不能冒充置信度回测 confidence")

    return {"manifest": manifest, "package": package}


def execute_rolling_origin_backtest(
    command: ForecastBacktestCommand,
    shared_assets: "SharedAssets",
) -> dict[str, Any]:
    """Execute leak-free rolling-origin evaluation outside Lab and production locks."""
    eval_identity = build_forecast_evaluation_identity()

    with shared_assets.read_scope(map_os_error=True):
        manifest = shared_assets.datasets.load(command.dataset_id)
        package = shared_assets.results.load(command.result_id) if command.result_id else None
        raw_samples = list(manifest["samples"])
        images = [shared_assets.datasets.image(command.dataset_id, s) for s in raw_samples]

    clock_simulated = command.clock_policy.mode == "synthetic_clock"
    if clock_simulated:
        start_utc = parse_strict_capture_utc(command.clock_policy.synthetic_start_utc)
        step = float(command.clock_policy.synthetic_step_seconds)
        ordered_indices = [
            *[i for i, s in enumerate(raw_samples) if s.get("split") == "baseline"],
            *[i for i, s in enumerate(raw_samples) if s.get("split") != "baseline"],
        ]
        timed_entries = [
            (
                start_utc + pos * step,
                pos * step,
                idx,
                raw_samples[idx],
                images[idx],
            )
            for pos, idx in enumerate(ordered_indices)
        ]
    else:
        parsed = [
            (parse_strict_capture_utc(s.get("captured_at")), idx, s, images[idx])
            for idx, s in enumerate(raw_samples)
        ]
        parsed.sort(key=lambda item: (0 if item[2].get("split") == "baseline" else 1, item[0], item[1]))
        t0 = parsed[0][0]
        timed_entries = [
            (utc_ts, utc_ts - t0, orig_idx, samp, img)
            for utc_ts, orig_idx, samp, img in parsed
        ]

    analyzer = ImageQualityAnalyzer()
    ref_gray = grayscale(timed_entries[0][4])
    semantics = (
        ((package or {}).get("producer") or {}).get("score_semantics")
        if package is not None
        else "decision_confidence"
    )

    per_sample_series: list[tuple[float, float, dict[str, Any], dict[str, float | None]]] = []
    baseline_sample_ids: list[str] = []
    evaluation_sample_ids: list[str] = []

    for utc_ts, mono_ts, orig_idx, samp, img in timed_entries:
        if samp.get("split") == "baseline":
            baseline_sample_ids.append(str(samp["id"]))
        else:
            evaluation_sample_ids.append(str(samp["id"]))
        iq = analyzer.analyze(img).to_dict()
        rec: DetectionRecord = (
            detection_record(package, samp, orig_idx)
            if package is not None
            else reference_detection(img, ref_gray, utc_ts)
        )
        det_ok = rec.status == "ok"
        raw_anom = (
            ((rec.metadata or {}).get("result") or {}).get("anomaly_score")
            if isinstance(rec.metadata, dict)
            else None
        )
        if raw_anom is None:
            raw_anom = rec.confidence
        vals: dict[str, float | None] = {
            "sharpness": float(iq["sharpness"]),
            "brightness": float(iq["brightness"]),
            "contrast": float(iq["contrast"]),
            "noise_level": float(iq["noise_level"]),
            "confidence": float(rec.confidence)
            if (
                det_ok
                and semantics != "anomaly_score"
                and rec.confidence is not None
                and math.isfinite(float(rec.confidence))
            )
            else None,
            "anomaly_score": float(raw_anom)
            if (
                det_ok
                and semantics == "anomaly_score"
                and raw_anom is not None
                and math.isfinite(float(raw_anom))
            )
            else None,
            "ng_rate": (1.0 if bool(rec.is_ng) else 0.0)
            if (det_ok and rec.is_ng in (True, False))
            else None,
        }
        per_sample_series.append((utc_ts, mono_ts, samp, vals))

    bucket_sec = int(command.bucket_policy.bucket_seconds)
    series_buckets: dict[str, list[ClosedBucket]] = {}
    bucket_cohorts: dict[int, str] = {}
    labeled_changepoints_utc: list[float] = []
    prev_cause = "none"

    for utc_ts, _, samp, _ in per_sample_series:
        cause = str((samp.get("label") or {}).get("cause") or "unknown")
        if samp.get("split") == "evaluation" and cause not in ("none", "unknown") and cause != prev_cause:
            labeled_changepoints_utc.append(utc_ts)
        if cause != "unknown":
            prev_cause = cause

    # Build deterministic capture-time bucket sequence per series.
    for s_idx, s_name in enumerate(command.series):
        bucketer = SeriesBucketer(bucket_sec, max_history=100_000)
        all_closed: list[ClosedBucket] = []
        for utc_ts, mono_ts, samp, vals in per_sample_series:
            if s_idx == 0 and bucketer.anchor_mono is not None:
                b_idx = math.floor((mono_ts - bucketer.anchor_mono) / float(bucket_sec))
            elif s_idx == 0:
                b_idx = 0
            else:
                b_idx = -1
            if s_idx == 0 and b_idx >= 0:
                is_sim_sample = (
                    clock_simulated
                    or samp.get("origin") == "synthetic"
                    or samp.get("perturbation", "none") != "none"
                    or package is None
                    or (package.get("producer") or {}).get("provenance") == "synthetic_fixture"
                )
                prev_c = bucket_cohorts.get(b_idx)
                bucket_cohorts[b_idx] = (
                    "synthetic_or_simulated"
                    if (is_sim_sample or prev_c == "synthetic_or_simulated")
                    else "real_capture"
                )
            all_closed.extend(
                bucketer.ingest(
                    captured_utc=utc_ts,
                    captured_mono=mono_ts,
                    value=vals.get(s_name),
                )
            )
        all_closed.extend(bucketer.flush_open_for_offline())
        series_buckets[s_name] = all_closed

    first_series_list = series_buckets[command.series[0]]
    total_bucket_entries = len(first_series_list)
    if total_bucket_entries <= command.initial_training_buckets:
        raise ValueError(
            f"有效时间桶总数（{total_bucket_entries}）不高于初始训练桶数（{command.initial_training_buckets}），"
            f"请减小 initial_training_buckets、调整 bucket_seconds 或使用更多样本"
        )

    simulation_meta: dict[str, Any] | None = None
    if command.synthetic_degradation is not None:
        deg = command.synthetic_degradation
        degraded, simulation_meta = _apply_test_segment_degradation(
            series_buckets[deg.target_series],
            test_start_bucket_pos=command.initial_training_buckets,
            spec=deg,
        )
        series_buckets[deg.target_series] = degraded
        for b in degraded[command.initial_training_buckets + deg.start_bucket_offset :]:
            bucket_cohorts[b.bucket_index] = "synthetic_or_simulated"

    # Evaluate each candidate under identical origins and targets with zero future leakage.
    candidate_results: list[dict[str, Any]] = []
    horizons = list(command.horizons)
    origin_positions = list(
        range(
            command.initial_training_buckets - 1,
            total_bucket_entries - 1,
            command.origin_stride,
        )
    )

    for spec in command.forecaster_specs:
        update_times_ms: list[float] = []
        predict_times_ms: list[float] = []
        per_series_reports: dict[str, Any] = {}
        plugin_desc: dict[str, Any] | None = None

        for s_name in command.series:
            b_seq = series_buckets[s_name]
            candidate = _instantiate_candidate(
                spec,
                series_name=s_name,
                bucket_seconds=bucket_sec,
                horizons=horizons,
            )
            try:
                if plugin_desc is None and spec.algorithm == "plugin":
                    plugin_desc = candidate.descriptor()
                candidate.reset(
                    {
                        "session": "lab-backtest",
                        "baseline_generation": 1,
                        "context_epoch": 1,
                        "series": s_name,
                    }
                )

                # Accumulators per horizon & per cohort
                def _make_acc() -> dict[str, Any]:
                    return {
                        "planned_targets": 0,
                        "issued_predictions": 0,
                        "calibrated_predictions": 0,
                        "valid_actuals": 0,
                        "paired_count": 0,
                        "calibrated_paired_count": 0,
                        "warmup_count": 0,
                        "gap_target_count": 0,
                        "failed_count": 0,
                        "abs_errors": [],
                        "smapes": [],
                        "pinball_10": [],
                        "pinball_50": [],
                        "pinball_90": [],
                        "hits_80": [],
                        "hits_90": [],
                    }

                horizon_acc: dict[int, dict[str, Any]] = {h: _make_acc() for h in horizons}
                cohort_acc: dict[str, dict[int, dict[str, Any]]] = {
                    "real_capture": {h: _make_acc() for h in horizons},
                    "synthetic_or_simulated": {h: _make_acc() for h in horizons},
                }

                # Sealed predictions waiting for future bucket index arrival: target_bucket_index -> list
                sealed_waiting: dict[int, list[dict[str, Any]]] = {}
                detected_cp_times_utc: list[float] = []
                last_cp_seen_bucket: int | None = None
                max_bucket_idx = b_seq[-1].end_bucket_index

                origin_pos_set = set(origin_positions)
                for pos, cur_bucket in enumerate(b_seq):
                    # Score any sealed predictions whose target index has now arrived <= cur_bucket.end_bucket_index
                    arrived_targets = [
                        t_idx
                        for t_idx in list(sealed_waiting.keys())
                        if t_idx <= cur_bucket.end_bucket_index
                    ]
                    for t_idx in sorted(arrived_targets):
                        waiting_items = sealed_waiting.pop(t_idx)
                        actual_b = (
                            cur_bucket
                            if (not cur_bucket.is_gap and cur_bucket.bucket_index == t_idx)
                            else None
                        )
                        cohort_key = bucket_cohorts.get(t_idx, "synthetic_or_simulated")
                        for item in waiting_items:
                            h = item["horizon"]
                            for acc in (horizon_acc[h], cohort_acc[cohort_key][h]):
                                if actual_b is None or actual_b.is_gap or actual_b.value is None:
                                    acc["gap_target_count"] += 1
                                else:
                                    y_true = float(actual_b.value)
                                    acc["valid_actuals"] += 1
                                    q_entry = item["quantile_entry"]
                                    st = item["envelope_status"]
                                    if st in ("unavailable", "error") or q_entry is None:
                                        acc["failed_count"] += 1
                                    elif q_entry.get("p50") is None:
                                        acc["warmup_count"] += 1
                                    else:
                                        p50 = float(q_entry["p50"])
                                        acc["paired_count"] += 1
                                        acc["abs_errors"].append(abs(y_true - p50))
                                        acc["smapes"].append(_smape_term(y_true, p50))
                                        acc["pinball_50"].append(_pinball_loss(y_true, p50, 0.50))
                                        p10 = q_entry.get("p10")
                                        p90 = q_entry.get("p90")
                                        i90 = q_entry.get("interval90")
                                        if (
                                            p10 is not None
                                            and p90 is not None
                                            and isinstance(i90, list)
                                            and len(i90) == 2
                                        ):
                                            p10_f, p90_f = float(p10), float(p90)
                                            p05_f, p95_f = float(i90[0]), float(i90[1])
                                            acc["calibrated_paired_count"] += 1
                                            acc["pinball_10"].append(_pinball_loss(y_true, p10_f, 0.10))
                                            acc["pinball_90"].append(_pinball_loss(y_true, p90_f, 0.90))
                                            acc["hits_80"].append(p10_f <= y_true <= p90_f)
                                            acc["hits_90"].append(p05_f <= y_true <= p95_f)

                    # Feed ONLY the current bucket `cur_bucket` to the candidate (no future lookahead!).
                    t0_ns = time.perf_counter_ns()
                    candidate.update(cur_bucket)
                    update_times_ms.append((time.perf_counter_ns() - t0_ns) / 1_000_000.0)

                    # Inspect changepoint clue if emitted on this bucket
                    if not cur_bucket.is_gap:
                        snap_cp = candidate.predict([horizons[0]]).get("changepoint") or {}
                        last_det = snap_cp.get("last_detected")
                        if (
                            isinstance(last_det, dict)
                            and last_det.get("bucket_index") != last_cp_seen_bucket
                        ):
                            last_cp_seen_bucket = int(last_det["bucket_index"])
                            detected_cp_times_utc.append(float(last_det["detected_at_utc"]))

                    if pos in origin_pos_set and not cur_bucket.is_gap:
                        t1_ns = time.perf_counter_ns()
                        pred_out = candidate.predict(horizons)
                        predict_times_ms.append((time.perf_counter_ns() - t1_ns) / 1_000_000.0)
                        q_by_h = {
                            int(q["horizon_buckets"]): q
                            for q in (pred_out.get("quantiles") or [])
                        }
                        origin_k = cur_bucket.bucket_index
                        for h in horizons:
                            target_k = origin_k + h
                            if target_k > max_bucket_idx:
                                continue
                            c_key = bucket_cohorts.get(target_k, "synthetic_or_simulated")
                            q_e = q_by_h.get(h)
                            for acc in (horizon_acc[h], cohort_acc[c_key][h]):
                                acc["planned_targets"] += 1
                                if q_e is not None and q_e.get("p50") is not None:
                                    acc["issued_predictions"] += 1
                                if (
                                    q_e is not None
                                    and q_e.get("p10") is not None
                                    and q_e.get("p90") is not None
                                    and q_e.get("interval90") is not None
                                ):
                                    acc["calibrated_predictions"] += 1
                            sealed_waiting.setdefault(target_k, []).append(
                                {
                                    "origin_bucket": origin_k,
                                    "horizon": h,
                                    "envelope_status": pred_out.get("status", "error"),
                                    "quantile_entry": q_e,
                                }
                            )
            finally:
                candidate.close()

            def _finalize_acc(acc: dict[str, Any]) -> dict[str, Any]:
                paired = acc["paired_count"]
                cal_paired = acc["calibrated_paired_count"]
                return {
                    "planned_targets": acc["planned_targets"],
                    "issued_predictions": acc["issued_predictions"],
                    "calibrated_predictions": acc["calibrated_predictions"],
                    "valid_actuals": acc["valid_actuals"],
                    "paired_count": paired,
                    "calibrated_paired_count": cal_paired,
                    "warmup_count": acc["warmup_count"],
                    "gap_target_count": acc["gap_target_count"],
                    "failed_count": acc["failed_count"],
                    "mae": round(float(np.mean(acc["abs_errors"])), 6) if paired > 0 else None,
                    "smape": round(float(np.mean(acc["smapes"])), 6) if paired > 0 else None,
                    "pinball_q10": round(float(np.mean(acc["pinball_10"])), 6)
                    if cal_paired > 0
                    else None,
                    "pinball_q50": round(float(np.mean(acc["pinball_50"])), 6)
                    if paired > 0
                    else None,
                    "pinball_q90": round(float(np.mean(acc["pinball_90"])), 6)
                    if cal_paired > 0
                    else None,
                    "coverage_80": round(
                        sum(1 for x in acc["hits_80"] if x) / cal_paired, 4
                    )
                    if cal_paired > 0
                    else None,
                    "coverage_90": round(
                        sum(1 for x in acc["hits_90"] if x) / cal_paired, 4
                    )
                    if cal_paired > 0
                    else None,
                }

            cutoff_utc = round(b_seq[-1].end_utc, 6)
            if labeled_changepoints_utc:
                delays: list[float] = []
                missed = 0
                for cp_t in labeled_changepoints_utc:
                    later = [d for d in detected_cp_times_utc if d >= cp_t]
                    if later:
                        delays.append(later[0] - cp_t)
                    else:
                        missed += 1
                real_cp_eval: dict[str, Any] = {
                    "status": "evaluated",
                    "labeled_count": len(labeled_changepoints_utc),
                    "detected_count": len(delays),
                    "missed_count": missed,
                    "mean_delay_seconds": round(float(np.mean(delays)), 3) if delays else None,
                    "observation_cutoff_utc": cutoff_utc,
                }
            else:
                real_cp_eval = {
                    "status": "not_labeled",
                    "labeled_count": 0,
                    "detected_count": len(detected_cp_times_utc),
                    "missed_count": None,
                    "mean_delay_seconds": None,
                    "observation_cutoff_utc": cutoff_utc,
                }

            sim_cp_eval: dict[str, Any] | None = None
            if (
                simulation_meta is not None
                and simulation_meta.get("target_series") == s_name
                and simulation_meta.get("injected_at_utc") is not None
            ):
                inj_t = float(simulation_meta["injected_at_utc"])
                later_sim = [d for d in detected_cp_times_utc if d >= inj_t]
                sim_cp_eval = {
                    "simulated": True,
                    "injected_at_utc": inj_t,
                    "detected_at_utc": round(later_sim[0], 6) if later_sim else None,
                    "delay_seconds": round(later_sim[0] - inj_t, 3) if later_sim else None,
                    "missed": not bool(later_sim),
                    "observation_cutoff_utc": cutoff_utc,
                }

            per_series_reports[s_name] = {
                "unit": SERIES_UNITS.get(s_name, "相对量"),
                "total_bucket_entries": len(b_seq),
                "gap_bucket_entries": sum(1 for b in b_seq if b.is_gap),
                "horizons": {str(h): _finalize_acc(horizon_acc[h]) for h in horizons},
                "cohorts": {
                    c_name: {str(h): _finalize_acc(c_map[h]) for h in horizons}
                    for c_name, c_map in cohort_acc.items()
                },
                "changepoint_evaluation": {
                    "declared_labels": real_cp_eval,
                    "synthetic_injected": sim_cp_eval,
                },
            }

        cand_identity = build_forecaster_identity(
            algorithm=spec.algorithm,
            bucket_seconds=bucket_sec,
            horizons=horizons,
            enable_adaptation=spec.enable_adaptation,
            enable_conformal=spec.enable_conformal,
            plugin_descriptor=plugin_desc,
        )
        candidate_results.append(
            {
                "spec": spec.model_dump(),
                "forecaster_identity": cand_identity,
                "series": per_series_reports,
                "cpu_step_latency": {
                    "update": _latency_summary(update_times_ms),
                    "predict": _latency_summary(predict_times_ms),
                },
            }
        )

    dataset_digest = digest(manifest)
    result_digest = digest(package) if package is not None else None
    has_synthetic_samples = any(
        s.get("origin") == "synthetic" or s.get("perturbation", "none") != "none"
        for s in raw_samples
    )

    return {
        "schema_version": FORECAST_SCHEMA_VERSION,
        "forecast_contract_version": FORECAST_CONTRACT_VERSION,
        "forecast_source_sha256": eval_identity["forecast_source_sha256"],
        "forecast_evaluation_source_sha256": eval_identity[
            "forecast_evaluation_source_sha256"
        ],
        "created_utc": round(time.time(), 6),
        "dataset": {
            "dataset_id": command.dataset_id,
            "name": manifest.get("name", ""),
            "manifest_sha256": dataset_digest,
            "sample_count": len(raw_samples),
            "baseline_ids": baseline_sample_ids,
            "evaluation_ids": evaluation_sample_ids,
            "contains_synthetic_or_perturbed": has_synthetic_samples,
        },
        "inspection_results": {
            "result_id": command.result_id,
            "package_sha256": result_digest,
            "mode": "external_results" if package is not None else "reference_residual_demo",
            "provenance": (package.get("producer") or {}).get("provenance")
            if package is not None
            else "synthetic_fixture",
            "score_semantics": semantics,
        },
        "protocol": {
            "bucket_seconds": bucket_sec,
            "initial_training_buckets": command.initial_training_buckets,
            "origin_stride": command.origin_stride,
            "origin_count": len(origin_positions),
            "origin_bucket_positions": origin_positions,
            "horizons": horizons,
            "clock_policy": command.clock_policy.model_dump(),
            "time_provenance": (
                "synthetic_clock_simulation"
                if clock_simulated
                else "declared_sample_capture_time"
            ),
            "synthetic_degradation": simulation_meta,
            "leak_free_guarantees": [
                "origins_consume_only_past_and_current_closed_buckets",
                "calibration_and_adaptation_consume_only_matured_targets",
                "identical_buckets_origins_and_targets_across_candidates",
            ],
        },
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
        },
        "candidates": candidate_results,
    }


class ForecastBacktestRunner:
    """Lab-private async rolling-origin backtest queue (max 1 running + 1 waiting job)."""

    def __init__(self, lab_database: Path, shared_assets: "SharedAssets") -> None:
        self.database = Path(lab_database).resolve()
        self.shared_assets = shared_assets
        self.reports = ForecastReportStore(self.database.parent / "forecast-reports")
        self._lock = threading.Lock()
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="lab-forecast-backtest",
        )
        self._mark_interrupted_jobs()

    def _mark_interrupted_jobs(self) -> None:
        now = time.time()
        with connect(self.database) as db:
            db.execute(
                "UPDATE forecast_backtest_jobs "
                "SET status = 'interrupted_after_restart', "
                "    updated = ?, "
                "    error = CASE WHEN error = '' "
                "                 THEN '工作站进程已重启，未终态时序回测任务不会自动重跑' "
                "                 ELSE error END "
                "WHERE status IN ('pending', 'running')",
                (now,),
            )

    def submit(self, command: ForecastBacktestCommand) -> dict[str, Any]:
        # Validate dataset, result package, plugins and capture-time rules before persisting job intent.
        validate_backtest_inputs(command, self.shared_assets)

        job_id = uuid.uuid4().hex
        now = time.time()
        spec_json = json.dumps(command.model_dump(), ensure_ascii=False, allow_nan=False)

        with self._lock:
            if self._closed:
                raise RuntimeError("Lab 回测执行器正在关闭")
            with connect(self.database) as db:
                active = int(
                    db.execute(
                        "SELECT COUNT(*) FROM forecast_backtest_jobs "
                        "WHERE status IN ('pending', 'running')"
                    ).fetchone()[0]
                )
                if active >= 2:
                    raise RuntimeError(
                        "当前 Lab 实例已有 1 个运行中及 1 个等待中的时序回测任务，请等待完成后再提交"
                    )
                db.execute(
                    "INSERT INTO forecast_backtest_jobs("
                    "id, created, updated, status, spec_json, report_id, error"
                    ") VALUES (?, ?, ?, 'pending', ?, NULL, '')",
                    (job_id, now, now, spec_json),
                )
            self._executor.submit(self._run_job, job_id, command)

        return {"job_id": job_id, "status": "pending"}

    def _run_job(self, job_id: str, command: ForecastBacktestCommand) -> None:
        with self._lock:
            if self._closed:
                return
            with connect(self.database) as db:
                row = db.execute(
                    "SELECT status FROM forecast_backtest_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if not row or row[0] != "pending":
                    return
                db.execute(
                    "UPDATE forecast_backtest_jobs SET status = 'running', updated = ? WHERE id = ?",
                    (time.time(), job_id),
                )

        try:
            report_payload = execute_rolling_origin_backtest(command, self.shared_assets)
            sealed = self.reports.save_sealed(report_payload)
            with connect(self.database) as db:
                db.execute(
                    "UPDATE forecast_backtest_jobs "
                    "SET status = 'succeeded', updated = ?, report_id = ?, error = '' "
                    "WHERE id = ?",
                    (time.time(), sealed["report_sha256"], job_id),
                )
        except Exception as exc:
            with connect(self.database) as db:
                db.execute(
                    "UPDATE forecast_backtest_jobs "
                    "SET status = 'failed', updated = ?, error = ? "
                    "WHERE id = ?",
                    (time.time(), str(exc)[:2000], job_id),
                )

    @staticmethod
    def _row_to_job(row: tuple[Any, ...]) -> dict[str, Any]:
        job_id, created, updated, status, spec_raw, report_id, error = row
        return {
            "job_id": str(job_id),
            "created": float(created),
            "updated": float(updated),
            "status": str(status),
            "spec": json.loads(spec_raw),
            "report_id": report_id,
            "error": str(error),
        }

    def list_jobs(self, *, limit: int = 50) -> dict[str, Any]:
        bounded = min(max(int(limit), 1), 100)
        with connect(self.database, readonly=True) as db:
            rows = db.execute(
                "SELECT id, created, updated, status, spec_json, report_id, error "
                "FROM forecast_backtest_jobs "
                "ORDER BY created DESC, id DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return {"items": [self._row_to_job(r) for r in rows]}

    def get_job(self, job_id: str) -> dict[str, Any]:
        with connect(self.database, readonly=True) as db:
            row = db.execute(
                "SELECT id, created, updated, status, spec_json, report_id, error "
                "FROM forecast_backtest_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if not row:
            raise KeyError(job_id)
        return self._row_to_job(row)

    def get_report(self, report_id: str) -> dict[str, Any]:
        return self.reports.load(report_id)

    def has_active_jobs(self) -> bool:
        with connect(self.database, readonly=True) as db:
            count = int(
                db.execute(
                    "SELECT COUNT(*) FROM forecast_backtest_jobs "
                    "WHERE status IN ('pending', 'running')"
                ).fetchone()[0]
            )
        return count > 0

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
