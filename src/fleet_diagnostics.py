"""Cross-station health summary and deterministic differential diagnostics (Slice 35).

Aggregates live per-station imaging, detection/distribution-shift, and runtime health
from online edges without sharing capture locks or state. Differential observations are
strictly candidate diagnostic clues (distinguishing single-station optical/fixture/model
issues from multi-station synchronized batch/process/environment shifts) and NEVER claim
physical root-cause ground truth. Offline/unverified stations and synthetic-vs-real
capture cohorts are strictly separated.
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import httpx

from src.protocol import PROTOCOL_VERSION

DIFFERENTIAL_SCOPE_BOUNDARY = (
    "跨工位横向差分仅提供候选排查方向（区分单机镜头／光源／治具／配方异常与多机同步来料批次／环境变化），"
    "不作为物理根因真值结论；离线或未建基线工位严格保留在对比分母之外，真实采集与合成演示分组隔离。"
)


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _extract_min_ttd_seconds(forecasting: dict[str, Any] | None) -> tuple[float | None, str | None]:
    if not isinstance(forecasting, dict):
        return None, None
    series = forecasting.get("series")
    if not isinstance(series, dict):
        return None, None
    best: float | None = None
    metric_name: str | None = None
    for name, item in series.items():
        if not isinstance(item, dict):
            continue
        envelope = item.get("envelope") if isinstance(item.get("envelope"), dict) else item
        ttd = envelope.get("time_to_threshold")
        if not isinstance(ttd, dict):
            continue
        mid = _finite_float(ttd.get("T_mid_seconds"))
        if mid is not None and mid >= 0.0 and (best is None or mid < best):
            best = round(mid, 1)
            metric_name = str(name)
    return best, metric_name


def _is_synthetic_or_perturbed_state(
    *,
    source: str,
    state: dict[str, Any],
    latest: dict[str, Any],
    baseline: dict[str, Any] | None,
) -> bool:
    if source == "synthetic":
        return True
    if bool(latest.get("synthetic")):
        return True
    injected = latest.get("injected")
    if injected not in (None, False, 0, "", "none"):
        return True
    scenario = state.get("scenario")
    intensity = _finite_float(state.get("intensity"))
    if isinstance(scenario, str) and scenario not in ("", "none") and (intensity is None or intensity > 0.0):
        return True
    sample = latest.get("sample") if isinstance(latest.get("sample"), dict) else {}
    if sample.get("origin") == "synthetic" or sample.get("perturbation") not in (None, "", "none"):
        return True
    if isinstance(baseline, dict):
        prov = baseline.get("provenance") if isinstance(baseline.get("provenance"), dict) else {}
        if prov.get("origin") == "synthetic":
            return True
        origins = prov.get("origins")
        if isinstance(origins, list) and "synthetic" in origins:
            return True
    return False


def summarize_station_telemetry(
    edge: dict[str, Any],
    *,
    state: dict[str, Any] | None,
    forecasting: dict[str, Any] | None,
    error: str = "",
    latency_ms: int | None = None,
    observed_at: float | None = None,
) -> dict[str, Any]:
    """Extract normalized imaging, detection, and runtime domain indicators for one station."""
    if not edge.get("enabled"):
        return {
            "id": edge["id"],
            "name": edge["name"],
            "enabled": False,
            "status": "disabled",
            "error": "",
            "latency_ms": None,
            "observed_at": None,
            "provenance_cohort": None,
            "source": None,
            "has_baseline": False,
            "has_latest_observation": False,
            "regime_id": None,
            "imaging": None,
            "detection": None,
            "runtime": None,
        }

    if state is None:
        return {
            "id": edge["id"],
            "name": edge["name"],
            "enabled": True,
            "status": "offline",
            "error": error or "边缘服务不可用或身份不匹配；未计入横向正常分母",
            "latency_ms": latency_ms,
            "observed_at": None,
            "provenance_cohort": None,
            "source": None,
            "has_baseline": False,
            "has_latest_observation": False,
            "regime_id": None,
            "imaging": None,
            "detection": None,
            "runtime": None,
        }

    source = str(state.get("source") or "unknown")
    baseline = state.get("baseline") if isinstance(state.get("baseline"), dict) else None
    raw_latest = state.get("latest")
    latest = raw_latest if isinstance(raw_latest, dict) else {}
    provenance_cohort = (
        "synthetic_demo"
        if _is_synthetic_or_perturbed_state(
            source=source,
            state=state,
            latest=latest,
            baseline=baseline,
        )
        else "real_or_replay"
    )
    alert = state.get("alert") if isinstance(state.get("alert"), dict) else {}
    context = state.get("context") if isinstance(state.get("context"), dict) else {}
    vision_rt = state.get("vision_runtime") if isinstance(state.get("vision_runtime"), dict) else {}
    line_ctrl = state.get("line_control") if isinstance(state.get("line_control"), dict) else {}
    model_info = state.get("model") if isinstance(state.get("model"), dict) else {}
    insp_src = state.get("inspection_source") if isinstance(state.get("inspection_source"), dict) else {}

    rule_report = latest.get("rule_report") if isinstance(latest.get("rule_report"), dict) else {}
    rule_metrics = rule_report.get("metrics") if isinstance(rule_report.get("metrics"), dict) else {}
    img_q = rule_metrics.get("image_quality") if isinstance(rule_metrics.get("image_quality"), dict) else {}
    base_img_q = (
        baseline.get("image_quality")
        if (baseline is not None and isinstance(baseline.get("image_quality"), dict))
        else {}
    )
    img_drift = rule_metrics.get("image_drift") if isinstance(rule_metrics.get("image_drift"), dict) else {}
    reg = img_drift.get("registration") if isinstance(img_drift.get("registration"), dict) else {}
    cons = rule_metrics.get("consistency") if isinstance(rule_metrics.get("consistency"), dict) else {}
    base_cons = (
        baseline.get("consistency")
        if (baseline is not None and isinstance(baseline.get("consistency"), dict))
        else {}
    )

    episode = alert.get("episode") if isinstance(alert.get("episode"), dict) else {}
    ep_types = episode.get("drift_types") if isinstance(episode.get("drift_types"), list) else []
    alert_active = bool(alert.get("active"))
    drift_type = str(
        rule_report.get("drift_type")
        or (ep_types[-1] if ep_types else None)
        or alert.get("drift_type")
        or "none"
    )
    if alert_active and drift_type == "none" and ep_types:
        drift_type = str(ep_types[-1])

    rel_change = latest.get("relative_change") if isinstance(latest.get("relative_change"), dict) else {}
    sharpness_change = _finite_float(rel_change.get("sharpness"))
    if sharpness_change is None:
        cur_s = _finite_float(img_q.get("sharpness"))
        base_s = _finite_float(base_img_q.get("sharpness"))
        if cur_s is not None and base_s is not None and base_s > 1e-6:
            sharpness_change = (cur_s - base_s) / base_s

    brightness_change = _finite_float(rel_change.get("brightness"))
    if brightness_change is None:
        cur_b = _finite_float(img_q.get("brightness"))
        base_b = _finite_float(base_img_q.get("brightness"))
        if cur_b is not None and base_b is not None and base_b > 1e-6:
            brightness_change = (cur_b - base_b) / base_b

    shift_px = _finite_float(reg.get("shift_pixels"))
    if shift_px is None:
        sx = _finite_float(reg.get("shift_x"))
        sy = _finite_float(reg.get("shift_y"))
        if sx is not None and sy is not None:
            shift_px = float(math.hypot(sx, sy))
    if shift_px is None:
        shift_px = _finite_float(latest.get("shift_pixels"))
    phase_resp = _finite_float(reg.get("response"))
    if phase_resp is None:
        phase_resp = _finite_float(reg.get("phase_response"))
    if phase_resp is None:
        phase_resp = _finite_float(latest.get("phase_response"))
    min_ttd, urgent_metric = _extract_min_ttd_seconds(forecasting)

    imaging_degraded = bool(
        (alert_active and drift_type in ("optical", "illumination", "mechanical"))
        or bool(img_drift.get("drift_detected"))
        or (sharpness_change is not None and sharpness_change <= -0.25)
        or (brightness_change is not None and abs(brightness_change) >= 0.18)
        or (shift_px is not None and shift_px >= 6.0 and (phase_resp is None or phase_resp >= 0.25))
    )

    det_summary = latest.get("detection_summary") if isinstance(latest.get("detection_summary"), dict) else {}
    ng_rate = _finite_float(cons.get("ng_rate"))
    if ng_rate is None:
        ng_rate = _finite_float(det_summary.get("ng_rate"))
    if ng_rate is None:
        ng_rate = _finite_float(latest.get("ng_rate"))

    base_ng_rate = _finite_float(base_cons.get("ng_rate"))
    if base_ng_rate is None and baseline is not None:
        base_ng_rate = _finite_float(baseline.get("ng_rate"))
    ng_rate_delta = (
        round(ng_rate - base_ng_rate, 4)
        if (ng_rate is not None and base_ng_rate is not None)
        else None
    )

    dist_shift = (
        forecasting.get("distribution_shift")
        if isinstance(forecasting, dict) and isinstance(forecasting.get("distribution_shift"), dict)
        else {}
    )
    dist_metrics = dist_shift.get("metrics") if isinstance(dist_shift.get("metrics"), dict) else {}
    anom_metric = dist_metrics.get("anomaly_score") if isinstance(dist_metrics.get("anomaly_score"), dict) else {}
    conf_metric = dist_metrics.get("confidence") if isinstance(dist_metrics.get("confidence"), dict) else {}
    score_psi = _finite_float(anom_metric.get("psi"))
    if score_psi is None:
        score_psi = _finite_float(conf_metric.get("psi"))
    if score_psi is None:
        score_psi = _finite_float(dist_metrics.get("anomaly_score_psi"))

    joint_mmd2 = _finite_float(anom_metric.get("mmd2"))
    if joint_mmd2 is None:
        joint_mmd2 = _finite_float(conf_metric.get("mmd2"))
    if joint_mmd2 is None:
        joint_mmd2 = _finite_float(dist_metrics.get("joint_mmd2"))

    override_stats = (
        forecasting.get("override_stats")
        if isinstance(forecasting, dict) and isinstance(forecasting.get("override_stats"), dict)
        else {}
    )
    prod_ovr = override_stats.get("production") if isinstance(override_stats.get("production"), dict) else {}
    override_cohorts = override_stats.get("cohorts") if isinstance(override_stats.get("cohorts"), dict) else {}
    synth_ovr = (
        override_cohorts.get("synthetic_or_perturbed")
        if isinstance(override_cohorts.get("synthetic_or_perturbed"), dict)
        else {}
    )
    demo_ovr = (
        override_cohorts.get("demo_proxy")
        if isinstance(override_cohorts.get("demo_proxy"), dict)
        else {}
    )
    legacy_fb = (
        forecasting.get("false_alarm_feedback")
        if isinstance(forecasting, dict) and isinstance(forecasting.get("false_alarm_feedback"), dict)
        else {}
    )
    effective_insp_kind = insp_src.get("kind") or (
        "local_visual"
        if vision_rt.get("status") in ("ready", "processing") and vision_rt.get("model_id")
        else None
    )
    # Match `compute_override_stats()` exact cohort priority:
    # 1) `None` / `reference_residual_demo` -> `demo_proxy`
    # 2) synthetic / perturbed -> `synthetic_or_perturbed`
    # 3) real upstream -> `real_upstream` (`production`)
    if effective_insp_kind in (None, "reference_residual_demo"):
        chosen_ovr = demo_ovr if demo_ovr else (synth_ovr if provenance_cohort == "synthetic_demo" else prod_ovr)
    elif provenance_cohort == "synthetic_demo":
        chosen_ovr = synth_ovr if synth_ovr else demo_ovr
    else:
        chosen_ovr = prod_ovr

    insufficient_incidents = 0
    conflict_incidents = 0
    upstream_unavailable_incidents = 0
    if chosen_ovr:
        override_rate = _finite_float(chosen_ovr.get("override_rate"))
        evaluated_incidents = int(chosen_ovr.get("paired_count") or 0)
        unreviewed_incidents = int(chosen_ovr.get("unreviewed_count") or 0)
        insufficient_incidents = int(chosen_ovr.get("insufficient_count") or 0)
        conflict_incidents = int(chosen_ovr.get("conflict_count") or 0)
        upstream_unavailable_incidents = int(chosen_ovr.get("upstream_unavailable_count") or 0)
    elif prod_ovr and provenance_cohort != "synthetic_demo":
        override_rate = _finite_float(prod_ovr.get("override_rate"))
        evaluated_incidents = int(prod_ovr.get("paired_count") or 0)
        unreviewed_incidents = int(prod_ovr.get("unreviewed_count") or 0)
        insufficient_incidents = int(prod_ovr.get("insufficient_count") or 0)
        conflict_incidents = int(prod_ovr.get("conflict_count") or 0)
        upstream_unavailable_incidents = int(prod_ovr.get("upstream_unavailable_count") or 0)
    else:
        override_rate = _finite_float(legacy_fb.get("override_rate"))
        evaluated_incidents = int(
            legacy_fb.get("paired_count")
            if legacy_fb.get("paired_count") is not None
            else (legacy_fb.get("evaluated_incidents") or 0)
        )
        unreviewed_incidents = int(legacy_fb.get("unreviewed_count") or 0)
        insufficient_incidents = int(legacy_fb.get("insufficient_count") or 0)
        conflict_incidents = int(legacy_fb.get("conflict_count") or 0)
        upstream_unavailable_incidents = int(legacy_fb.get("upstream_unavailable_count") or 0)

    real_coh = (
        override_cohorts.get("real_upstream")
        if isinstance(override_cohorts.get("real_upstream"), dict) and override_cohorts.get("real_upstream")
        else prod_ovr
    )
    partition_cohorts = [c for c in (real_coh, synth_ovr, demo_ovr) if isinstance(c, dict) and c]
    if partition_cohorts:
        all_unreviewed_incidents = sum(int(c.get("unreviewed_count") or 0) for c in partition_cohorts)
        all_insufficient_incidents = sum(int(c.get("insufficient_count") or 0) for c in partition_cohorts)
        all_conflict_incidents = sum(int(c.get("conflict_count") or 0) for c in partition_cohorts)
        all_upstream_unavailable_incidents = sum(int(c.get("upstream_unavailable_count") or 0) for c in partition_cohorts)
        cohort_rates = [
            _finite_float(c.get("override_rate"))
            for c in partition_cohorts
            if int(c.get("paired_count") or 0) >= 1 and _finite_float(c.get("override_rate")) is not None
        ]
        max_cohort_override_rate = max((r for r in cohort_rates if r is not None), default=None)
    else:
        all_unreviewed_incidents = unreviewed_incidents
        all_insufficient_incidents = insufficient_incidents
        all_conflict_incidents = conflict_incidents
        all_upstream_unavailable_incidents = upstream_unavailable_incidents
        max_cohort_override_rate = override_rate if evaluated_incidents >= 1 else None

    detection_shifted = bool(
        (alert_active and drift_type == "product")
        or (ng_rate_delta is not None and ng_rate_delta >= 0.15)
        or (score_psi is not None and score_psi >= 0.25)
    )

    latest_det = latest.get("detection") if isinstance(latest.get("detection"), dict) else {}
    det_avail = (
        latest.get("detection_availability")
        if isinstance(latest.get("detection_availability"), dict)
        else {}
    )
    if latest_det:
        latest_det_status = str(latest_det.get("status") or "ok")
    elif det_avail and det_avail.get("available") is False:
        latest_det_status = str(det_avail.get("status") or "unavailable")
    else:
        latest_det_status = "ok"
    latest_det_meta = latest_det.get("metadata") if isinstance(latest_det.get("metadata"), dict) else {}
    latest_det_res = latest_det_meta.get("result") if isinstance(latest_det_meta.get("result"), dict) else {}
    latest_det_error = str(
        latest_det.get("error")
        or latest_det_res.get("error")
        or det_avail.get("reason")
        or ""
    )

    capture_error = str(state.get("capture_error") or "")
    vision_error = str(vision_rt.get("error") or "")
    line_state = str(line_ctrl.get("state") or "running")
    runtime_degraded = bool(
        capture_error
        or vision_error
        or line_state in ("stopped", "unknown", "pending")
        or latest_det_status != "ok"
    )

    has_latest_observation = bool(
        isinstance(raw_latest, dict)
        and raw_latest
        and (
            bool(img_q)
            or sharpness_change is not None
            or brightness_change is not None
            or shift_px is not None
            or ng_rate is not None
            or "detection" in raw_latest
            or "detection_summary" in raw_latest
        )
    )

    return {
        "id": edge["id"],
        "name": edge["name"],
        "enabled": True,
        "status": "online",
        "error": "",
        "latency_ms": latency_ms,
        "observed_at": observed_at,
        "provenance_cohort": provenance_cohort,
        "source": source,
        "has_baseline": baseline is not None,
        "has_latest_observation": has_latest_observation,
        "frame_count": int(state.get("frame_count") or 0),
        "regime_id": context.get("regime_id"),
        "imaging": {
            "alert_active": alert_active,
            "drift_type": drift_type,
            "degraded": imaging_degraded,
            "sharpness_change": round(sharpness_change, 4) if sharpness_change is not None else None,
            "brightness_change": round(brightness_change, 4) if brightness_change is not None else None,
            "shift_pixels": round(shift_px, 3) if shift_px is not None else None,
            "min_ttd_seconds": min_ttd,
            "urgent_metric": urgent_metric,
        },
        "detection": {
            "inspection_kind": insp_src.get("kind"),
            "vision_model_id": vision_rt.get("model_id"),
            "shifted": detection_shifted,
            "ng_rate": round(ng_rate, 4) if ng_rate is not None else None,
            "baseline_ng_rate": round(base_ng_rate, 4) if base_ng_rate is not None else None,
            "ng_rate_delta": ng_rate_delta,
            "score_psi": round(score_psi, 4) if score_psi is not None else None,
            "joint_mmd2": round(joint_mmd2, 6) if joint_mmd2 is not None else None,
            "override_rate": round(override_rate, 4) if override_rate is not None else None,
            "evaluated_incidents": evaluated_incidents,
            "unreviewed_incidents": unreviewed_incidents,
            "insufficient_incidents": insufficient_incidents,
            "conflict_incidents": conflict_incidents,
            "upstream_unavailable_incidents": upstream_unavailable_incidents,
            "all_unreviewed_incidents": all_unreviewed_incidents,
            "all_insufficient_incidents": all_insufficient_incidents,
            "all_conflict_incidents": all_conflict_incidents,
            "all_upstream_unavailable_incidents": all_upstream_unavailable_incidents,
            "max_cohort_override_rate": (
                round(max_cohort_override_rate, 4) if max_cohort_override_rate is not None else None
            ),
            "override_window_start_utc": _finite_float(override_stats.get("window_start_utc")),
            "override_telemetry_available": bool(override_stats or legacy_fb),
        },
        "runtime": {
            "degraded": runtime_degraded,
            "capture_error": capture_error,
            "vision_status": vision_rt.get("status"),
            "vision_error": vision_error,
            "latest_detection_status": latest_det_status,
            "latest_detection_error": latest_det_error,
            "line_state": line_state,
            "model_name": model_info.get("name"),
            "model_connected": bool(model_info.get("connected")),
        },
    }


def compute_differential_observations(stations: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive deterministic cross-station differential clues while preserving coverage denominators."""
    total = len(stations)
    disabled = [s["id"] for s in stations if s["status"] == "disabled"]
    offline = [s["id"] for s in stations if s["status"] == "offline"]
    online = [s for s in stations if s["status"] == "online"]
    uncalibrated_online = [s["id"] for s in online if not s["has_baseline"]]
    calibrated = [s for s in online if s["has_baseline"]]
    missing_observation_online = [
        s["id"]
        for s in calibrated
        if not s.get("has_latest_observation") and not s["runtime"]["degraded"]
    ]
    comparable = [
        s
        for s in calibrated
        if s.get("has_latest_observation") or s["runtime"]["degraded"]
    ]

    observations: list[dict[str, Any]] = []

    if offline:
        observations.append(
            {
                "kind": "partial_station_coverage",
                "severity": "warning",
                "cohort": "fleet",
                "affected_stations": offline,
                "peer_stations": [s["id"] for s in online],
                "summary": f"{len(offline)} 台已启用工位离线或身份未核验，已排除在横向对比分母之外（不视作正常）。",
                "recommended_focus": "优先恢复离线边缘连接或核对服务凭证与工位 ID。",
                "is_observational_clue": True,
            }
        )

    if missing_observation_online:
        observations.append(
            {
                "kind": "insufficient_current_observation",
                "severity": "info",
                "cohort": "fleet",
                "affected_stations": missing_observation_online,
                "peer_stations": [s["id"] for s in comparable],
                "summary": (
                    f"{len(missing_observation_online)} 台已建基线在线工位当前尚无有效采样帧测量或检测观测（latest 为空），"
                    "证据不足，未视作稳定正常并已排除在横向对比分母之外。"
                ),
                "recommended_focus": "请先在对应工位启动采集或执行受控回放采样，获取当前帧测量与检测事实后再进行横向比对。",
                "is_observational_clue": True,
            }
        )

    cohorts: dict[str, list[dict[str, Any]]] = {
        "real_or_replay": [s for s in comparable if s["provenance_cohort"] == "real_or_replay"],
        "synthetic_demo": [s for s in comparable if s["provenance_cohort"] == "synthetic_demo"],
    }
    cohort_labels = {
        "real_or_replay": "真实采集／受控回放组",
        "synthetic_demo": "合成演示组",
    }

    for cohort_key, members in cohorts.items():
        if not members:
            continue
        label = cohort_labels[cohort_key]
        if len(members) < 2:
            observations.append(
                {
                    "kind": "insufficient_peer_denominator",
                    "severity": "info",
                    "cohort": cohort_key,
                    "affected_stations": [m["id"] for m in members],
                    "peer_stations": [],
                    "summary": f"{label}当前仅有 {len(members)} 台已建基线在线工位，同组对比分母不足 2 台，暂不生成跨工位差分线索。",
                    "recommended_focus": "至少需要 2 台同来源组在线且已建立基线的工位方可进行横向比对。",
                    "is_observational_clue": True,
                }
            )
            continue

        imaging_bad = [m for m in members if m["imaging"]["degraded"] or m["runtime"]["degraded"]]
        imaging_ok = [
            m
            for m in members
            if m.get("has_latest_observation")
            and not m["imaging"]["degraded"]
            and not m["runtime"]["degraded"]
        ]
        det_shifted_clean_img = [
            m for m in imaging_ok if m["detection"]["shifted"]
        ]
        override_outliers = [
            m
            for m in members
            if (m["detection"]["override_rate"] is not None and m["detection"]["override_rate"] >= 0.35 and m["detection"]["evaluated_incidents"] >= 2)
        ]

        emitted_for_cohort = False

        # 1. Multi-station physical imaging stable while detection / distribution shifts synchronously
        if len(det_shifted_clean_img) >= 2:
            emitted_for_cohort = True
            affected_ids = [m["id"] for m in det_shifted_clean_img]
            stable_ids = [m["id"] for m in members if m["id"] not in affected_ids]
            observations.append(
                {
                    "kind": "synchronized_upstream_or_batch_shift",
                    "severity": "attention",
                    "cohort": cohort_key,
                    "affected_stations": affected_ids,
                    "peer_stations": stable_ids,
                    "summary": (
                        f"{label}中 {len(affected_ids)} 台工位物理成像指标稳定，但 NG 率或异常分数分布（PSI）同步升高。"
                    ),
                    "recommended_focus": (
                        "候选排查方向：上游来料批次波动、前道共用工艺参数变化或共因环境变化（仅供人工排查线索，不替代现场抽检真值）。"
                    ),
                    "is_observational_clue": True,
                }
            )

        # 2. Single-station local imaging/runtime anomaly while peers remain stable
        if len(imaging_bad) == 1 and len(imaging_ok) >= 1:
            emitted_for_cohort = True
            outlier = imaging_bad[0]
            peers = [m["id"] for m in imaging_ok]
            observations.append(
                {
                    "kind": "single_station_local_anomaly",
                    "severity": "attention",
                    "cohort": cohort_key,
                    "affected_stations": [outlier["id"]],
                    "peer_stations": peers,
                    "summary": (
                        f"{label}中仅工位 {outlier['name']} ({outlier['id']}) 出现成像退化或本机运行异常，其余 {len(peers)} 台同组工位稳定。"
                    ),
                    "recommended_focus": (
                        "候选排查方向：优先核查该工位本机镜头对焦／污渍、局部光源衰减、治具松动或本机视觉进程状态。"
                    ),
                    "is_observational_clue": True,
                }
            )
        elif len(imaging_bad) >= 2:
            emitted_for_cohort = True
            affected_ids = [m["id"] for m in imaging_bad]
            peers = [m["id"] for m in imaging_ok]
            observations.append(
                {
                    "kind": "synchronized_imaging_environment_shift",
                    "severity": "attention",
                    "cohort": cohort_key,
                    "affected_stations": affected_ids,
                    "peer_stations": peers,
                    "summary": (
                        f"{label}中 {len(affected_ids)} 台工位同时出现物理成像或运行状态异常。"
                    ),
                    "recommended_focus": (
                        "候选排查方向：车间环境照明变化、公共供电／气源波动或产线机械共振干扰。"
                    ),
                    "is_observational_clue": True,
                }
            )

        # 3. Single-station isolated detection / override outlier while imaging & peers are stable
        if len(det_shifted_clean_img) == 1 and len(imaging_ok) >= 2:
            emitted_for_cohort = True
            outlier = det_shifted_clean_img[0]
            peers = [m["id"] for m in imaging_ok if m["id"] != outlier["id"]]
            observations.append(
                {
                    "kind": "single_station_detection_outlier",
                    "severity": "info",
                    "cohort": cohort_key,
                    "affected_stations": [outlier["id"]],
                    "peer_stations": peers,
                    "summary": (
                        f"{label}中仅工位 {outlier['name']} ({outlier['id']}) 检出率／分布升高（物理成像稳定），同组其余 {len(peers)} 台工位平稳。"
                    ),
                    "recommended_focus": (
                        "候选排查方向：核对该工位视觉配方版本、判定阈值标定或局部视场边缘微弱反光。"
                    ),
                    "is_observational_clue": True,
                }
            )
        elif len(override_outliers) == 1:
            emitted_for_cohort = True
            outlier = override_outliers[0]
            peers = [m["id"] for m in members if m["id"] != outlier["id"]]
            observations.append(
                {
                    "kind": "single_station_override_spike",
                    "severity": "info",
                    "cohort": cohort_key,
                    "affected_stations": [outlier["id"]],
                    "peer_stations": peers,
                    "summary": (
                        f"{label}中工位 {outlier['name']} ({outlier['id']}) 人工复核误报推翻率偏高（{outlier['detection']['override_rate']:.0%}）。"
                    ),
                    "recommended_focus": "候选排查方向：复核该工位当前工况模板阈值或考虑在确认误报原图上预览记忆库适配。",
                    "is_observational_clue": True,
                }
            )

        if not emitted_for_cohort:
            observations.append(
                {
                    "kind": "cohort_nominal",
                    "severity": "ok",
                    "cohort": cohort_key,
                    "affected_stations": [],
                    "peer_stations": [m["id"] for m in members],
                    "summary": f"{label} {len(members)} 台已建基线在线工位横向物理成像与检出分布一致稳定。",
                    "recommended_focus": "无需额外横向排查。",
                    "is_observational_clue": True,
                }
            )

    return {
        "coverage": {
            "total_stations": total,
            "enabled_stations": total - len(disabled),
            "online_stations": len(online),
            "offline_stations": len(offline),
            "disabled_stations": len(disabled),
            "calibrated_online_stations": len(calibrated),
            "comparable_online_stations": len(comparable),
            "missing_observation_station_ids": missing_observation_online,
            "uncalibrated_online_station_ids": uncalibrated_online,
            "offline_station_ids": offline,
        },
        "observations": observations,
        "scope_boundary": DIFFERENTIAL_SCOPE_BOUNDARY,
    }


def install_diagnostics(app: Any, registry: Any) -> None:
    """Mount read-only `/api/fleet/diagnostics` on the Fleet gateway."""

    def _headers(edge: dict[str, Any]) -> dict[str, str]:
        return {
            "Authorization": "Bearer " + edge["key"],
            "X-Spark-Station-Id": edge["id"],
        }

    async def _checked_edge_json(edge: dict[str, Any], path: str) -> dict[str, Any]:
        response = await app.state.client.get(
            edge["endpoint"] + path,
            headers=_headers(edge),
            timeout=4,
        )
        if response.headers.get("x-spark-station-id") != edge["id"]:
            raise ValueError("边缘身份无法核验")
        response.raise_for_status()
        if response.headers.get("x-spark-protocol") != PROTOCOL_VERSION:
            raise ValueError("边缘协议版本不兼容")
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("边缘响应格式无效")
        return body

    async def _probe_station(edge: dict[str, Any]) -> dict[str, Any]:
        if not edge["enabled"]:
            return summarize_station_telemetry(edge, state=None, forecasting=None)
        started = time.monotonic()
        try:
            state = await _checked_edge_json(edge, "/api/state?history_token=fleet-diag")
            if (
                state.get("station", {}).get("id") != edge["id"]
                or not isinstance(state.get("alert"), dict)
                or not isinstance(state.get("frame_count"), int)
            ):
                raise ValueError("工位状态身份或协议字段不完整")
            forecasting: dict[str, Any] | None = None
            try:
                forecasting = await _checked_edge_json(edge, "/api/forecasting")
            except (httpx.HTTPError, ValueError, TypeError):
                forecasting = None
            latency = round((time.monotonic() - started) * 1000)
            return summarize_station_telemetry(
                edge,
                state=state,
                forecasting=forecasting,
                latency_ms=latency,
                observed_at=time.time(),
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            latency = round((time.monotonic() - started) * 1000)
            return summarize_station_telemetry(
                edge,
                state=None,
                forecasting=None,
                error="边缘服务不可用或身份不匹配；未计入横向正常分母",
                latency_ms=latency,
            )

    @app.get("/api/fleet/diagnostics")
    async def fleet_diagnostics() -> dict[str, Any]:
        stations = await asyncio.gather(*(_probe_station(edge) for edge in registry.stations()))
        differential = compute_differential_observations(list(stations))
        return {
            "queried_at": time.time(),
            "stations": list(stations),
            **differential,
        }
