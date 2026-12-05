"""Traceable shift quality and maintenance handover briefing (Slice 38).

Clusters incidents within a bounded shift window into root-cause episodes by
`(baseline_generation, drift_type, primary_grid_cell, provenance_domain)` without crossing
baseline resets or regime activations, summarizing lifecycle outcomes, human assessments,
disposition actions, hard-case/CBR enrollments, simulated line-control events, and
actionable handover todos with full event ID & SHA-256 traceability.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import TYPE_CHECKING, Any

from src.human_facts import project_assessment

if TYPE_CHECKING:
    from src.api.history import HistoryContext

EPISODE_MAX_GAP_SECONDS = 1800.0
DRIFT_LABELS_ZH = {
    "none": "未触发规则",
    "optical": "光学变化",
    "illumination": "光照变化",
    "mechanical": "位置／稳定性变化",
    "product": "检测结果变化",
    "unknown": "原因待核验",
}
LIFECYCLE_LABELS_ZH = {
    "active": "告警持续",
    "unresolved": "待关闭核实",
    "recovered": "已恢复",
    "closed": "已关闭",
    "bookmark": "人工书签",
}
SHIFT_BRIEFING_BOUNDARY = (
    "班次交接简报由确定性事件账本与投影表只读派生，保留全部原始事件 ID 可追溯性；"
    "未复核事件与未知状态控制命令显式列入待交接清单，合成扰动与真实采集严格分开统计。"
)


def _canonical_sha256(data: Any) -> str:
    encoded = json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _incident_provenance_domain(
    source: str | None,
    injected: Any,
    synthetic_flag: Any = None,
    sample_origin: str | None = None,
    sample_perturbation: str | None = None,
) -> str:
    src = str(source or "unknown")
    if src == "synthetic":
        return "synthetic"
    if bool(synthetic_flag):
        return "synthetic"
    if injected not in (None, False, 0, "", "none"):
        return "synthetic"
    if sample_origin == "synthetic":
        return "synthetic"
    if sample_perturbation not in (None, "", "none"):
        return "synthetic"
    return "real_or_replay"


def _resolve_lifecycle_state(
    *,
    session: str,
    active_session: str,
    active_alert: dict[str, Any],
    incident_id: int,
    trigger: str | None,
    terminal_kind: str | None,
) -> str:
    if terminal_kind == "incident_recovered":
        return "recovered"
    if terminal_kind == "incident_closed":
        return "closed"
    if trigger == "operator_bookmark":
        return "bookmark"
    episode = active_alert.get("episode") if isinstance(active_alert.get("episode"), dict) else {}
    if (
        session == active_session
        and bool(active_alert.get("active"))
        and episode.get("incident_id") == incident_id
    ):
        return "active"
    return "unresolved"


def build_shift_briefing(
    context: "HistoryContext",
    *,
    station_id: str,
    session: str | None = None,
    hours: float = 8.0,
    start_utc: float | None = None,
    end_utc: float | None = None,
) -> dict[str, Any]:
    """Build a traceable shift handover briefing outside the workstation capture lock."""
    target_session = session or context.session
    clamped_hours = float(min(max(hours, 0.25), 168.0))
    resolved_end = float(end_utc if end_utc is not None else time.time())
    resolved_start = float(
        start_utc if start_utc is not None else (resolved_end - clamped_hours * 3600.0)
    )
    if resolved_start >= resolved_end:
        raise ValueError("班次简报起始时间必须早于结束时间")

    store = context.store
    with store.connect() as db:
        db.execute("BEGIN")
        session_exists = db.execute(
            "SELECT 1 FROM session_projection WHERE session=?",
            (target_session,),
        ).fetchone()
        if session_exists is None and target_session != context.session:
            raise ValueError("目标会话不存在")

        incident_rows = db.execute(
            "SELECT p.incident_id, p.created, p.frame, p.source, p.injected, "
            "p.baseline_generation, p.trigger, p.drift_type, "
            "p.latest_assessment_id, p.latest_assessment_payload, "
            "p.latest_terminal_kind, "
            "json_extract(e.payload, '$.snapshot.spatial_evidence.top_clusters[0].grid_cell'), "
            "json_extract(e.payload, '$.synthetic'), "
            "json_extract(e.payload, '$.sample.origin'), "
            "json_extract(e.payload, '$.sample.perturbation') "
            "FROM incident_projection p "
            "JOIN events e ON e.id = p.incident_id "
            "WHERE p.session=? AND p.created>=? AND p.created<=? "
            "ORDER BY p.created ASC, p.incident_id ASC",
            (target_session, resolved_start, resolved_end),
        ).fetchall()

        carryover_incident_rows = db.execute(
            "SELECT p.incident_id, p.created, p.frame, p.trigger, p.drift_type, "
            "p.latest_assessment_id, p.latest_terminal_kind "
            "FROM incident_projection p "
            "WHERE p.session=? AND p.created<? AND (p.latest_terminal_kind IS NULL OR p.latest_assessment_id IS NULL) "
            "ORDER BY p.created ASC, p.incident_id ASC",
            (target_session, resolved_start),
        ).fetchall()

        aux_rows = db.execute(
            "SELECT id, kind, created, payload FROM events "
            "WHERE session=? AND created>=? AND created<=? AND kind IN "
            "('baseline','regime_activated','vision_memory_adapted','hard_case_enrolled','fault_case_published','model_error') "
            "ORDER BY created ASC, id ASC",
            (target_session, resolved_start, resolved_end),
        ).fetchall()

        cmd_rows = db.execute(
            "SELECT id, created, command, result, feedback, error, confirmation "
            "FROM line_commands WHERE session=? AND created>=? AND created<=? "
            "ORDER BY created ASC, id ASC",
            (target_session, resolved_start, resolved_end),
        ).fetchall()

        carryover_cmd_rows = db.execute(
            "SELECT id, created, result "
            "FROM line_commands WHERE session=? AND created<? AND result IN ('unknown','pending') AND confirmation IS NULL "
            "ORDER BY created ASC, id ASC",
            (target_session, resolved_start),
        ).fetchall()

    # Track context barriers (`baseline` / `regime_activated`) so episodes never merge across them
    barriers: list[tuple[float, int, str]] = []
    adaptations_and_regimes: list[dict[str, Any]] = []
    hard_cases_by_incident: dict[int, list[str]] = {}
    fault_cases_by_incident: dict[int, list[str]] = {}
    model_errors: list[dict[str, Any]] = []
    hard_case_count = 0
    fault_case_count = 0
    adaptation_count = 0
    regime_switch_count = 0

    for eid, kind, created, raw in aux_rows:
        payload = json.loads(raw)
        if kind in ("baseline", "regime_activated"):
            barriers.append((float(created), int(eid), str(kind)))
        if kind == "regime_activated":
            regime_switch_count += 1
            adaptations_and_regimes.append(
                {
                    "event_id": eid,
                    "kind": kind,
                    "created": created,
                    "regime_id": payload.get("regime_id"),
                    "version_id": payload.get("version_id"),
                    "actor": payload.get("actor"),
                }
            )
        elif kind == "vision_memory_adapted":
            adaptation_count += 1
            adaptations_and_regimes.append(
                {
                    "event_id": eid,
                    "kind": kind,
                    "created": created,
                    "parent_model_id": payload.get("parent_model_id"),
                    "new_model_id": payload.get("new_model_id"),
                    "incident_id": payload.get("incident_id"),
                    "actor": payload.get("actor"),
                }
            )
        elif kind == "hard_case_enrolled":
            hard_case_count += 1
            inc_id = payload.get("incident_id")
            sample_id = str(payload.get("sample_id") or f"event-{eid}")
            if isinstance(inc_id, int):
                hard_cases_by_incident.setdefault(inc_id, []).append(sample_id)
        elif kind == "fault_case_published":
            fault_case_count += 1
            inc_id = payload.get("incident_id")
            case_id = str(payload.get("case_id") or f"event-{eid}")
            if isinstance(inc_id, int):
                fault_cases_by_incident.setdefault(inc_id, []).append(case_id)
        elif kind == "model_error":
            model_errors.append(
                {
                    "event_id": eid,
                    "created": created,
                    "incident_id": payload.get("incident_id"),
                    "error": str(payload.get("error") or "")[:200],
                }
            )

    def _crossed_barrier(t_prev: float, id_prev: int, t_curr: float, id_curr: int) -> bool:
        for b_time, b_id, _ in barriers:
            if (b_time > t_prev or (b_time == t_prev and b_id > id_prev)) and (
                b_time < t_curr or (b_time == t_curr and b_id < id_curr)
            ):
                return True
        return False

    episodes: list[dict[str, Any]] = []
    handoff_todos: list[dict[str, Any]] = []

    provenance_counts = {"synthetic": 0, "real_or_replay": 0}
    outcome_totals = {
        "confirmed_change": 0,
        "false_alarm": 0,
        "insufficient_evidence": 0,
        "unassessed": 0,
    }

    current_ep: dict[str, Any] | None = None

    for row in incident_rows:
        (
            inc_id,
            created,
            frame,
            source,
            injected,
            base_gen,
            trigger,
            drift_type,
            latest_ass_id,
            raw_ass,
            terminal_kind,
            grid_cell,
            synthetic_flag,
            sample_origin,
            sample_perturbation,
        ) = row
        inc_id = int(inc_id)
        created_f = float(created)
        frame_i = int(frame or 0)
        gen_i = int(base_gen or 0)
        dtype_s = str(drift_type or "unknown")
        grid_s = str(grid_cell) if isinstance(grid_cell, str) and grid_cell else None
        prov_dom = _incident_provenance_domain(
            source,
            injected,
            synthetic_flag=synthetic_flag,
            sample_origin=sample_origin,
            sample_perturbation=sample_perturbation,
        )
        provenance_counts[prov_dom] += 1

        lifecycle_state = _resolve_lifecycle_state(
            session=target_session,
            active_session=context.session,
            active_alert=context.alert,
            incident_id=inc_id,
            trigger=trigger,
            terminal_kind=terminal_kind,
        )

        projected_ass = project_assessment(json.loads(raw_ass)) if raw_ass else None
        if projected_ass is not None:
            outcome_key = str(projected_ass.get("outcome") or "insufficient_evidence")
            if outcome_key in outcome_totals:
                outcome_totals[outcome_key] += 1
        else:
            outcome_key = "unassessed"
            outcome_totals["unassessed"] += 1

        dtype_zh = DRIFT_LABELS_ZH.get(dtype_s, dtype_s)
        life_zh = LIFECYCLE_LABELS_ZH.get(lifecycle_state, lifecycle_state)
        if lifecycle_state in ("active", "unresolved"):
            handoff_todos.append(
                {
                    "kind": "unresolved_incident",
                    "priority": "high" if lifecycle_state == "active" else "medium",
                    "incident_id": inc_id,
                    "drift_type": dtype_s,
                    "lifecycle_state": lifecycle_state,
                    "created": created_f,
                    "summary": f"事件 #{inc_id}（{dtype_zh}）处于「{life_zh}」状态，需下一班次继续跟进恢复情况。",
                }
            )
        if projected_ass is None:
            handoff_todos.append(
                {
                    "kind": "pending_human_assessment",
                    "priority": "medium",
                    "incident_id": inc_id,
                    "drift_type": dtype_s,
                    "lifecycle_state": lifecycle_state,
                    "created": created_f,
                    "summary": f"事件 #{inc_id}（{dtype_zh}，第 {frame_i} 帧）尚未完成人工复核登记。",
                }
            )

        can_merge = (
            current_ep is not None
            and current_ep["baseline_generation"] == gen_i
            and current_ep["drift_type"] == dtype_s
            and current_ep["provenance_domain"] == prov_dom
            and current_ep["primary_grid_cell"] == grid_s
            and (created_f - current_ep["last_created"]) <= EPISODE_MAX_GAP_SECONDS
            and not _crossed_barrier(
                current_ep["last_created"],
                current_ep["incident_ids"][-1],
                created_f,
                inc_id,
            )
        )

        if not can_merge:
            current_ep = {
                "episode_id": f"ep-{len(episodes) + 1:03d}",
                "drift_type": dtype_s,
                "baseline_generation": gen_i,
                "primary_grid_cell": grid_s,
                "provenance_domain": prov_dom,
                "sources": [str(source or "unknown")],
                "incident_count": 0,
                "incident_ids": [],
                "first_created": created_f,
                "last_created": created_f,
                "frame_span": [frame_i, frame_i],
                "lifecycle_counts": {
                    "active": 0,
                    "recovered": 0,
                    "closed": 0,
                    "unresolved": 0,
                    "bookmark": 0,
                },
                "assessment_counts": {
                    "confirmed_change": 0,
                    "false_alarm": 0,
                    "insufficient_evidence": 0,
                    "unassessed": 0,
                },
                "disposition_actions": [],
                "actors": [],
                "hard_case_ids": [],
                "fault_case_ids": [],
            }
            episodes.append(current_ep)

        assert current_ep is not None
        current_ep["incident_count"] += 1
        current_ep["incident_ids"].append(inc_id)
        current_ep["last_created"] = created_f
        current_ep["frame_span"][0] = min(current_ep["frame_span"][0], frame_i)
        current_ep["frame_span"][1] = max(current_ep["frame_span"][1], frame_i)
        src_s = str(source or "unknown")
        if src_s not in current_ep["sources"]:
            current_ep["sources"].append(src_s)
        current_ep["lifecycle_counts"][lifecycle_state] = (
            current_ep["lifecycle_counts"].get(lifecycle_state, 0) + 1
        )
        current_ep["assessment_counts"][outcome_key] = (
            current_ep["assessment_counts"].get(outcome_key, 0) + 1
        )
        if projected_ass is not None:
            disp = projected_ass.get("disposition_action")
            if isinstance(disp, dict) and disp.get("action"):
                act_name = str(disp["action"])
                if act_name not in current_ep["disposition_actions"]:
                    current_ep["disposition_actions"].append(act_name)
            actor = projected_ass.get("actor")
            if isinstance(actor, str) and actor and actor not in current_ep["actors"]:
                current_ep["actors"].append(actor)
        for hc_id in hard_cases_by_incident.get(inc_id, ()):
            if hc_id not in current_ep["hard_case_ids"]:
                current_ep["hard_case_ids"].append(hc_id)
        for fc_id in fault_cases_by_incident.get(inc_id, ()):
            if fc_id not in current_ep["fault_case_ids"]:
                current_ep["fault_case_ids"].append(fc_id)

    line_control_events: list[dict[str, Any]] = []
    line_unknown_count = 0
    for cid, created, raw_cmd, result, raw_fb, error, raw_conf in cmd_rows:
        cmd = json.loads(raw_cmd)
        fb = json.loads(raw_fb) if raw_fb else None
        conf = json.loads(raw_conf) if raw_conf else None
        is_unconfirmed_attention = result in ("unknown", "pending") and conf is None
        if result in ("unknown", "pending"):
            line_unknown_count += 1
        entry = {
            "command_id": cid,
            "created": created,
            "action": cmd.get("action"),
            "trigger": cmd.get("trigger"),
            "result": result,
            "acknowledged": bool(fb.get("acknowledged")) if isinstance(fb, dict) else False,
            "error": error,
            "confirmed_by": conf.get("actor") if isinstance(conf, dict) else None,
            "confirmation_note": conf.get("note") if isinstance(conf, dict) else None,
            "simulated": True,
        }
        line_control_events.append(entry)
        if is_unconfirmed_attention:
            handoff_todos.append(
                {
                    "kind": "unconfirmed_line_command",
                    "priority": "high",
                    "command_id": cid,
                    "created": float(created),
                    "summary": f"模拟停线／复位命令 {cid[:8]} 结果为 {result} 且尚未人工核对确认。",
                }
            )

    for merr in model_errors:
        handoff_todos.append(
            {
                "kind": "model_review_error",
                "priority": "low",
                "event_id": merr["event_id"],
                "incident_id": merr["incident_id"],
                "created": float(merr["created"]),
                "summary": f"复核任务记录错误（事件 #{merr['event_id']}）：{merr['error']}",
            }
        )

    # Include open carryover items created BEFORE `resolved_start` so cross-shift backlog never disappears!
    for c_row in carryover_incident_rows:
        c_id, c_created, c_frame, c_trigger, c_dtype, c_ass_id, c_term_kind = c_row
        c_id_i = int(c_id)
        c_dtype_s = str(c_dtype or "unknown")
        c_dtype_zh = DRIFT_LABELS_ZH.get(c_dtype_s, c_dtype_s)
        c_life = _resolve_lifecycle_state(
            session=target_session,
            active_session=context.session,
            active_alert=context.alert,
            incident_id=c_id_i,
            trigger=c_trigger,
            terminal_kind=c_term_kind,
        )
        c_life_zh = LIFECYCLE_LABELS_ZH.get(c_life, c_life)
        if c_life in ("active", "unresolved"):
            handoff_todos.append(
                {
                    "kind": "unresolved_incident",
                    "carryover": True,
                    "priority": "high" if c_life == "active" else "medium",
                    "incident_id": c_id_i,
                    "drift_type": c_dtype_s,
                    "lifecycle_state": c_life,
                    "created": float(c_created),
                    "summary": f"跨班遗留：事件 #{c_id_i}（{c_dtype_zh}）仍处于「{c_life_zh}」状态，需继续跟进恢复情况。",
                }
            )
        if c_ass_id is None:
            handoff_todos.append(
                {
                    "kind": "pending_human_assessment",
                    "carryover": True,
                    "priority": "medium",
                    "incident_id": c_id_i,
                    "drift_type": c_dtype_s,
                    "lifecycle_state": c_life,
                    "created": float(c_created),
                    "summary": f"跨班遗留：事件 #{c_id_i}（{c_dtype_zh}，第 {int(c_frame or 0)} 帧）尚未完成人工复核登记。",
                }
            )

    for cc_id, cc_created, cc_res in carryover_cmd_rows:
        handoff_todos.append(
            {
                "kind": "unconfirmed_line_command",
                "carryover": True,
                "priority": "high",
                "command_id": cc_id,
                "created": float(cc_created),
                "summary": f"跨班遗留：模拟停线／复位命令 {str(cc_id)[:8]} 结果为 {cc_res} 且尚未人工核对确认。",
            }
        )

    totals = {
        "incidents": len(incident_rows),
        "episodes": len(episodes),
        "assessed": len(incident_rows) - outcome_totals["unassessed"],
        "pending_assessment": outcome_totals["unassessed"],
        "confirmed_changes": outcome_totals["confirmed_change"],
        "false_alarms": outcome_totals["false_alarm"],
        "insufficient_evidence": outcome_totals["insufficient_evidence"],
        "hard_cases_enrolled": hard_case_count,
        "fault_cases_published": fault_case_count,
        "memory_adaptations": adaptation_count,
        "regime_switches": regime_switch_count,
        "line_commands_total": len(line_control_events),
        "line_commands_attention": line_unknown_count,
        "handoff_todo_count": len(handoff_todos),
    }

    digest_basis = {
        "station_id": station_id,
        "session": target_session,
        "window_start_utc": round(resolved_start, 3),
        "window_end_utc": round(resolved_end, 3),
        "provenance_summary": provenance_counts,
        "totals": totals,
        "episodes": episodes,
        "adaptations_and_regimes": adaptations_and_regimes,
        "line_control_events": line_control_events,
        "handoff_todos": handoff_todos,
    }

    return {
        "schema_version": "spark-shift-briefing-v1",
        "generated_at": time.time(),
        "station_id": station_id,
        "session": target_session,
        "window": {
            "start_utc": resolved_start,
            "end_utc": resolved_end,
            "hours": round((resolved_end - resolved_start) / 3600.0, 3),
        },
        "provenance_summary": {
            "synthetic_incidents": provenance_counts["synthetic"],
            "real_or_replay_incidents": provenance_counts["real_or_replay"],
            "contains_synthetic": provenance_counts["synthetic"] > 0,
        },
        "totals": totals,
        "episodes": episodes,
        "adaptations_and_regimes": adaptations_and_regimes,
        "line_control_events": line_control_events,
        "handoff_todos": handoff_todos,
        "briefing_sha256": _canonical_sha256(digest_basis),
        "scope_boundary": SHIFT_BRIEFING_BOUNDARY,
    }
