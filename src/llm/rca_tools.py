"""Bounded, deterministic, read-only local evidence tools for Agentic RCA (Slice 36).

Strictly enforces read-only, bounded queries over workstation SQLite projections and
in-memory forecasting summaries. Never executes arbitrary SQL, shell commands, file reads,
model mutations, or line-control actions. Includes a clean pluggable protocol stub for
compact multimodal crop inspection (`MultimodalCropInspector`) that explicitly reports
`unavailable` when no external multimodal runtime is attached.
"""

from __future__ import annotations

import math
import time
from typing import Any, Literal, Protocol

from src.fault_cases import retrieve_similar_fault_cases
from src.storage import EvidenceStore

RcaToolName = Literal[
    "query_recent_metric_trends",
    "search_station_fault_cases",
    "query_station_change_context",
    "query_peer_station_status",
    "inspect_crop_multimodal",
]

ALLOWED_RCA_TOOLS: tuple[RcaToolName, ...] = (
    "query_recent_metric_trends",
    "search_station_fault_cases",
    "query_station_change_context",
    "query_peer_station_status",
    "inspect_crop_multimodal",
)

RCA_SCOPE_BOUNDARY = (
    "本地 Agentic RCA 工具仅执行有界只读取证（趋势聚合、历史故障案例检索、近期工况／记忆库变更核查与局部裁剪候选定位），"
    "不控制产线设备，不修改阈值或模型资产；未接入外部多模态或集中网关时显式返回 unavailable。"
)

MAX_TREND_ROWS = 400
MAX_TOOL_CALLS = 5

DRIFT_LABELS_ZH = {
    "none": "未触发规则",
    "optical": "光学变化",
    "illumination": "光照变化",
    "mechanical": "位置／稳定性变化",
    "product": "检测结果变化",
    "unknown": "原因待核验",
}
GRID_LABELS_ZH = {
    "top_left": "左上",
    "top_center": "中上",
    "top_right": "右上",
    "middle_left": "左中",
    "center": "中央",
    "middle_right": "右中",
    "bottom_left": "左下",
    "bottom_center": "中下",
    "bottom_right": "右下",
}
CHANGE_KIND_LABELS_ZH = {
    "baseline": "重建正常基线",
    "regime_activated": "切换生产工况模板",
    "vision_memory_adapted": "记忆库免重训适配",
}


class MultimodalCropInspector(Protocol):
    """Reserved pluggable interface for compact edge VLM inspection on top hotspot crops."""

    name: str

    def inspect_crop(self, *, crop_spec: dict[str, Any], session: str, incident_id: int) -> dict[str, Any]: ...


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _summarize_series(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"status": "empty", "count": 0}
    first = values[0]
    latest = values[-1]
    delta = latest - first
    span = max(abs(first), 1e-3)
    rel = delta / span
    if len(values) < 2 or abs(rel) < 0.03:
        direction = "flat"
    elif delta > 0:
        direction = "rising"
    else:
        direction = "falling"
    return {
        "status": "ok",
        "count": len(values),
        "first": round(first, 5),
        "latest": round(latest, 5),
        "min": round(min(values), 5),
        "max": round(max(values), 5),
        "delta": round(delta, 5),
        "direction": direction,
    }


def query_recent_metric_trends(
    store: EvidenceStore,
    session: str,
    *,
    reference_utc: float | None = None,
    before_event_id: int | None = None,
    window_hours: float = 24.0,
    forecasting: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only bounded aggregation of recent metric & incident trends in `session`."""
    clamped_hours = float(min(max(window_hours, 0.25), 168.0))
    anchor = float(reference_utc if reference_utc is not None else time.time())
    cutoff = anchor - clamped_hours * 3600.0

    with store.connect() as db:
        db.execute("BEGIN")
        if before_event_id is not None:
            frame_rows = db.execute(
                "SELECT created, payload FROM events "
                "WHERE session=? AND kind='frame' AND created>=? AND created<=? AND id<=? "
                "ORDER BY id DESC LIMIT ?",
                (session, cutoff, anchor, int(before_event_id) + 1, MAX_TREND_ROWS),
            ).fetchall()
            incident_rows = db.execute(
                "SELECT id, created, COALESCE(json_extract(payload, '$.rule_report.drift_type'), json_extract(payload, '$.alert.drift_type')) "
                "FROM events WHERE session=? AND kind='incident' AND created>=? AND created<=? AND id<=? "
                "ORDER BY id DESC LIMIT 100",
                (session, cutoff, anchor, int(before_event_id)),
            ).fetchall()
        else:
            frame_rows = db.execute(
                "SELECT created, payload FROM events "
                "WHERE session=? AND kind='frame' AND created>=? AND created<=? "
                "ORDER BY id DESC LIMIT ?",
                (session, cutoff, anchor, MAX_TREND_ROWS),
            ).fetchall()
            incident_rows = db.execute(
                "SELECT id, created, COALESCE(json_extract(payload, '$.rule_report.drift_type'), json_extract(payload, '$.alert.drift_type')) "
                "FROM events WHERE session=? AND kind='incident' AND created>=? AND created<=? "
                "ORDER BY id DESC LIMIT 100",
                (session, cutoff, anchor),
            ).fetchall()

    import json

    sharpness_vals: list[float] = []
    brightness_vals: list[float] = []
    shift_vals: list[float] = []
    ng_rate_vals: list[float] = []
    anomaly_vals: list[float] = []
    confidence_vals: list[float] = []

    for _, raw in reversed(frame_rows):
        payload = json.loads(raw)
        rule = payload.get("rule_report") if isinstance(payload.get("rule_report"), dict) else {}
        rmetrics = rule.get("metrics") if isinstance(rule.get("metrics"), dict) else {}
        img_q = rmetrics.get("image_quality") if isinstance(rmetrics.get("image_quality"), dict) else {}
        cons = rmetrics.get("consistency") if isinstance(rmetrics.get("consistency"), dict) else {}
        reg = (
            rmetrics.get("image_drift", {}).get("registration")
            if isinstance(rmetrics.get("image_drift"), dict)
            and isinstance(rmetrics.get("image_drift", {}).get("registration"), dict)
            else {}
        )
        metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else payload
        s = _finite(img_q.get("sharpness") if "sharpness" in img_q else metrics.get("sharpness"))
        b = _finite(img_q.get("brightness") if "brightness" in img_q else metrics.get("brightness"))
        sh = _finite(reg.get("shift_pixels"))
        if sh is None:
            sx = _finite(reg.get("shift_x"))
            sy = _finite(reg.get("shift_y"))
            if sx is not None and sy is not None:
                sh = float(math.hypot(sx, sy))
        if sh is None:
            sh = _finite(payload.get("shift_pixels"))
        det_sum = payload.get("detection_summary") if isinstance(payload.get("detection_summary"), dict) else {}
        ng = _finite(cons.get("ng_rate") if "ng_rate" in cons else det_sum.get("ng_rate", payload.get("ng_rate")))

        det = payload.get("detection") if isinstance(payload.get("detection"), dict) else {}
        det_ok = det.get("status") in (None, "ok")
        det_meta = det.get("metadata") if isinstance(det.get("metadata"), dict) else {}
        det_res = det_meta.get("result") if isinstance(det_meta.get("result"), dict) else {}
        insp_src = payload.get("inspection_source") if isinstance(payload.get("inspection_source"), dict) else {}
        prod_meta = (
            det_meta.get("producer")
            if isinstance(det_meta.get("producer"), dict)
            else (insp_src.get("producer") if isinstance(insp_src.get("producer"), dict) else {})
        )
        semantics = str(prod_meta.get("score_semantics") or "")

        sc: float | None = None
        conf: float | None = None
        if det_ok:
            if "anomaly_score" in det_res and det_res.get("anomaly_score") is not None:
                sc = _finite(det_res.get("anomaly_score"))
            elif "anomaly_score" in det and det.get("anomaly_score") is not None:
                sc = _finite(det.get("anomaly_score"))
            elif semantics == "anomaly_score":
                sc = _finite(det.get("confidence"))
            else:
                conf = _finite(det.get("confidence"))

        if s is not None:
            sharpness_vals.append(s)
        if b is not None:
            brightness_vals.append(b)
        if sh is not None:
            shift_vals.append(sh)
        if ng is not None:
            ng_rate_vals.append(ng)
        if sc is not None:
            anomaly_vals.append(sc)
        if conf is not None:
            confidence_vals.append(conf)

    drift_counts: dict[str, int] = {}
    for _, _, dtype in incident_rows:
        key = str(dtype or "unknown")
        drift_counts[key] = drift_counts.get(key, 0) + 1

    forecast_digest: dict[str, Any] = {"status": "unavailable"}
    if isinstance(forecasting, dict):
        series = forecasting.get("series") if isinstance(forecasting.get("series"), dict) else {}
        changepoints = [
            name for name, item in series.items() if isinstance(item, dict) and item.get("changepoint_detected")
        ]
        dist = forecasting.get("distribution_shift") if isinstance(forecasting.get("distribution_shift"), dict) else {}
        forecast_digest = {
            "status": forecasting.get("status", "unavailable"),
            "changepoint_metrics": changepoints,
            "distribution_shift": dist.get("metrics", {}),
        }

    return {
        "tool": "query_recent_metric_trends",
        "status": "ok" if (frame_rows or incident_rows) else "empty",
        "window_hours": clamped_hours,
        "sampled_frames": len(frame_rows),
        "recent_incidents_in_window": len(incident_rows),
        "drift_type_counts": drift_counts,
        "metrics": {
            "sharpness": _summarize_series(sharpness_vals),
            "brightness": _summarize_series(brightness_vals),
            "shift_pixels": _summarize_series(shift_vals),
            "ng_rate": _summarize_series(ng_rate_vals),
            "anomaly_score": _summarize_series(anomaly_vals),
            "detection_confidence": _summarize_series(confidence_vals),
        },
        "forecast_summary": forecast_digest,
    }


def search_station_fault_cases(
    store: EvidenceStore,
    snapshot: dict[str, Any],
    *,
    session: str,
    incident_id: int | None = None,
    incident_payload: dict[str, Any] | None = None,
    top_k: int = 3,
) -> dict[str, Any]:
    """Read-only CBR retrieval with strict real-capture vs synthetic provenance boundary."""
    bounded_k = min(max(int(top_k), 1), 5)
    matches = retrieve_similar_fault_cases(
        store,
        snapshot,
        session=session,
        incident_id=incident_id,
        incident_payload=incident_payload,
        top_k=bounded_k,
    )
    return {
        "tool": "search_station_fault_cases",
        "status": "ok" if matches else "empty",
        "matched_count": len(matches),
        "cases": matches,
    }


def query_station_change_context(
    store: EvidenceStore,
    session: str,
    *,
    before_utc: float | None = None,
    before_event_id: int | None = None,
) -> dict[str, Any]:
    """Read-only lookup of recent baseline resets, regime switches, memory adaptations, and line latches."""
    ceiling = float(before_utc if before_utc is not None else time.time())
    import json

    with store.connect() as db:
        db.execute("BEGIN")
        if before_event_id is not None:
            change_rows = db.execute(
                "SELECT id, kind, created, payload FROM events "
                "WHERE session=? AND kind IN ('baseline','regime_activated','vision_memory_adapted') "
                "AND created<=? AND id<? ORDER BY id DESC LIMIT 10",
                (session, ceiling, int(before_event_id)),
            ).fetchall()
        else:
            change_rows = db.execute(
                "SELECT id, kind, created, payload FROM events "
                "WHERE session=? AND kind IN ('baseline','regime_activated','vision_memory_adapted') "
                "AND created<=? ORDER BY id DESC LIMIT 10",
                (session, ceiling),
            ).fetchall()
        cmd_rows = db.execute(
            "SELECT id, created, command, result, error, confirmation "
            "FROM line_commands WHERE session=? AND created<=? ORDER BY created DESC LIMIT 5",
            (session, ceiling),
        ).fetchall()

    changes = []
    for eid, kind, created, raw in change_rows:
        payload = json.loads(raw)
        entry: dict[str, Any] = {"event_id": eid, "kind": kind, "created": created}
        if kind == "baseline":
            entry["generation"] = payload.get("generation")
            entry["note"] = str(payload.get("note") or "")[:120]
        elif kind == "regime_activated":
            entry["regime_id"] = payload.get("regime_id")
            entry["version_id"] = payload.get("version_id")
            entry["actor"] = payload.get("actor")
        elif kind == "vision_memory_adapted":
            entry["parent_model_id"] = payload.get("parent_model_id")
            entry["new_model_id"] = payload.get("new_model_id")
            entry["incident_id"] = payload.get("incident_id")
            entry["actor"] = payload.get("actor")
        changes.append(entry)

    commands = []
    for cid, created, raw_cmd, result, error, raw_conf in cmd_rows:
        cmd = json.loads(raw_cmd)
        conf = json.loads(raw_conf) if raw_conf else None
        commands.append(
            {
                "command_id": cid,
                "created": created,
                "action": cmd.get("action"),
                "trigger": cmd.get("trigger"),
                "result": result,
                "error": error,
                "confirmed": conf is not None,
                "simulated": True,
            }
        )

    return {
        "tool": "query_station_change_context",
        "status": "ok" if (changes or commands) else "empty",
        "recent_changes": changes,
        "recent_line_commands": commands,
    }


def query_peer_station_status(
    peer_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bounded read-only peer station summary; never fabricates peer health on standalone edges."""
    if not isinstance(peer_summary, dict) or not peer_summary.get("observations"):
        return {
            "tool": "query_peer_station_status",
            "status": "unavailable",
            "reason": "standalone_or_no_peer_feed",
            "note": "当前单工位运行未挂载同产线邻近工位只读摘要；如需跨工位横向差分归因请查看集中运维台（Fleet）工位总览。",
        }
    return {
        "tool": "query_peer_station_status",
        "status": "ok",
        "coverage": peer_summary.get("coverage"),
        "observations": peer_summary.get("observations", [])[:5],
        "is_observational_clue": True,
    }


def inspect_crop_multimodal_stub(
    snapshot: dict[str, Any],
    *,
    session: str,
    incident_id: int | None = None,
    inspector: MultimodalCropInspector | None = None,
) -> dict[str, Any]:
    """Compute exact 640x480 hotspot crop geometry and invoke optional pluggable VLM adapter if present."""
    spatial = snapshot.get("spatial_evidence") if isinstance(snapshot.get("spatial_evidence"), dict) else {}
    clusters = spatial.get("top_clusters") if isinstance(spatial.get("top_clusters"), list) else []
    crop_candidate: dict[str, Any] | None = None
    if clusters and isinstance(clusters[0], dict):
        top = clusters[0]
        bbox_norm = top.get("bbox_norm")
        if isinstance(bbox_norm, list) and len(bbox_norm) == 4:
            bx, by, bw, bh = (float(v) for v in bbox_norm)
            pad = 0.04
            x0 = max(0, int(round((bx - pad) * 640)))
            y0 = max(0, int(round((by - pad) * 480)))
            x1 = min(640, max(x0 + 32, int(round((bx + bw + pad) * 640))))
            y1 = min(480, max(y0 + 32, int(round((by + bh + pad) * 480))))
            crop_candidate = {
                "frame_size": [640, 480],
                "crop_rect_px": [x0, y0, x1 - x0, y1 - y0],
                "grid_cell": top.get("grid_cell"),
                "peak_score": top.get("peak_score"),
                "elongation": top.get("elongation"),
                "in_roi": top.get("in_roi"),
            }

    if inspector is None:
        return {
            "tool": "inspect_crop_multimodal",
            "status": "unavailable",
            "connected": False,
            "reason": "multimodal_adapter_not_configured",
            "crop_candidate": crop_candidate,
            "note": "紧凑多模态局部裁剪复核接口已预留（已定位候选异常框），当前未接入外部多模态运行时，禁止编造图像内容描述。",
        }

    if crop_candidate is None or incident_id is None:
        return {
            "tool": "inspect_crop_multimodal",
            "status": "unavailable",
            "connected": True,
            "provider": inspector.name,
            "reason": "no_hotspot_crop_candidate",
            "crop_candidate": None,
        }

    result = inspector.inspect_crop(crop_spec=crop_candidate, session=session, incident_id=incident_id)
    return {
        "tool": "inspect_crop_multimodal",
        "status": "ok",
        "connected": True,
        "provider": inspector.name,
        "crop_candidate": crop_candidate,
        "observation": result,
    }


def select_rca_tools_for_snapshot(snapshot: dict[str, Any]) -> list[RcaToolName]:
    """Deterministic tool planner selecting bounded read-only RCA tools for an incident."""
    planned: list[RcaToolName] = [
        "query_recent_metric_trends",
        "search_station_fault_cases",
        "query_station_change_context",
    ]
    alert = snapshot.get("alert") if isinstance(snapshot.get("alert"), dict) else {}
    drift_type = str(alert.get("drift_type") or "")
    spatial = snapshot.get("spatial_evidence") if isinstance(snapshot.get("spatial_evidence"), dict) else {}
    if drift_type in ("product", "illumination", "unknown") or not drift_type:
        planned.append("query_peer_station_status")
    if spatial.get("status") == "ok" and spatial.get("top_clusters"):
        planned.append("inspect_crop_multimodal")
    return planned[:MAX_TOOL_CALLS]


def execute_bounded_rca_tools(
    store: EvidenceStore,
    snapshot: dict[str, Any],
    *,
    session: str,
    incident_id: int | None = None,
    incident_payload: dict[str, Any] | None = None,
    incident_created: float | None = None,
    requested_tools: list[str] | None = None,
    window_hours: float = 24.0,
    peer_summary: dict[str, Any] | None = None,
    multimodal_inspector: MultimodalCropInspector | None = None,
) -> dict[str, Any]:
    """Execute whitelisted read-only RCA tools with strict call-count & latency accounting."""
    if requested_tools is None:
        tools_to_run: list[RcaToolName] = select_rca_tools_for_snapshot(snapshot)
    else:
        if len(requested_tools) > MAX_TOOL_CALLS:
            raise ValueError(f"单次只读 RCA 取证最多调用 {MAX_TOOL_CALLS} 个工具")
        deduped: list[RcaToolName] = []
        for raw_name in requested_tools:
            if raw_name not in ALLOWED_RCA_TOOLS:
                raise ValueError(f"禁止调用未授权的 RCA 工具：{raw_name}")
            if raw_name not in deduped:
                deduped.append(raw_name)  # type: ignore[arg-type]
        tools_to_run = deduped

    forecasting = (
        snapshot.get("forecasting")
        if isinstance(snapshot.get("forecasting"), dict)
        else None
    )
    tool_results: list[dict[str, Any]] = []
    summary_clues: list[str] = []

    for tool_name in tools_to_run:
        t0 = time.monotonic()
        if tool_name == "query_recent_metric_trends":
            output = query_recent_metric_trends(
                store,
                session,
                reference_utc=incident_created,
                before_event_id=incident_id,
                window_hours=window_hours,
                forecasting=forecasting,
            )
            inc_cnt = output.get("recent_incidents_in_window", 0)
            if inc_cnt >= 2:
                dist_zh = "、".join(
                    f"{DRIFT_LABELS_ZH.get(k, k)} {v} 次"
                    for k, v in output["drift_type_counts"].items()
                )
                summary_clues.append(
                    f"近 {output['window_hours']:.1f}h 会话窗口内共记录 {inc_cnt} 次异常告警（{dist_zh}）。"
                )
            for m_key, label in (("sharpness", "清晰度"), ("brightness", "亮度"), ("ng_rate", "NG 率")):
                m_info = output["metrics"].get(m_key, {})
                if m_info.get("status") == "ok" and m_info.get("direction") in ("rising", "falling"):
                    summary_clues.append(
                        f"{label}近期呈{'上升' if m_info['direction'] == 'rising' else '下降'}趋势"
                        f"（{m_info['first']} → {m_info['latest']}）。"
                    )
        elif tool_name == "search_station_fault_cases":
            output = search_station_fault_cases(
                store,
                snapshot,
                session=session,
                incident_id=incident_id,
                incident_payload=incident_payload,
            )
            if output["matched_count"] > 0:
                top_case = output["cases"][0]
                summary_clues.append(
                    f"匹配到 {output['matched_count']} 条本机已验证故障案例（最高相似度 {top_case['similarity']:.2f}，历史有效处置：{top_case['disposition_action']}）。"
                )
        elif tool_name == "query_station_change_context":
            output = query_station_change_context(
                store,
                session,
                before_utc=incident_created,
                before_event_id=incident_id,
            )
            if output["recent_changes"]:
                latest_chg = output["recent_changes"][0]
                chg_zh = CHANGE_KIND_LABELS_ZH.get(latest_chg["kind"], latest_chg["kind"])
                summary_clues.append(
                    f"告警前最近一次工位配置／状态变更为「{chg_zh}」（事件 #{latest_chg['event_id']}）。"
                )
        elif tool_name == "query_peer_station_status":
            output = query_peer_station_status(peer_summary)
        else:
            output = inspect_crop_multimodal_stub(
                snapshot,
                session=session,
                incident_id=incident_id,
                inspector=multimodal_inspector,
            )
            crop = output.get("crop_candidate")
            if isinstance(crop, dict):
                rect = crop["crop_rect_px"]
                cell_raw = str(crop.get("grid_cell") or "")
                cell_zh = GRID_LABELS_ZH.get(cell_raw, cell_raw or "未知")
                summary_clues.append(
                    f"已定位主异常连通簇裁剪框 [{rect[0]}, {rect[1]}, {rect[2]}×{rect[3]}px]（方位：{cell_zh}）。"
                )
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        tool_results.append({**output, "elapsed_ms": elapsed_ms})

    return {
        "schema_version": "spark-rca-tools-v1",
        "executed_at": time.time(),
        "session": session,
        "incident_id": incident_id,
        "planned_tools": list(tools_to_run),
        "tool_results": tool_results,
        "summary_clues": summary_clues,
        "read_only": True,
        "scope_boundary": RCA_SCOPE_BOUNDARY,
    }
