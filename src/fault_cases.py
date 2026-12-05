"""Workstation Case-Based Reasoning (CBR) fault-case publication and retrieval.

Only operator/admin-verified confirmed changes with a concrete disposition action
and verified recovery may enter `fault_cases`. Real capture and synthetic/demo
cases remain strictly partitioned during similarity retrieval.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
import re
import time
from typing import TYPE_CHECKING, Any

from src.hard_cases import resolve_incident_origin_and_lineage
from src.human_facts import IncidentNotFoundError, project_assessment

if TYPE_CHECKING:
    from src.api.service import Workstation
    from src.storage import EvidenceStore

FINGERPRINT_VERSION = "fault-fingerprint-v1"

FINGERPRINT_DIMENSIONS: tuple[tuple[str, float], ...] = (
    ("sharpness_change", 0.35),
    ("brightness_change", 0.25),
    ("contrast_change", 0.25),
    ("shift_norm_px", 12.0),
    ("registration_response", 0.50),
    ("ng_rate_delta", 0.30),
    ("exceed_area_ratio", 0.10),
    ("peak_to_median_ratio", 4.0),
    ("edge_halo_ratio", 0.60),
    ("top_elongation", 4.0),
    ("shallow_to_deep_ratio", 2.0),
    ("spatial_iou", 0.70),
    ("centroid_drift_norm", 0.20),
    ("forecast_urgency", 1.0),
)


class FaultCaseQualificationError(ValueError):
    """Raised when an incident does not meet verified fault-case publication gates."""


class FaultCaseConflictError(RuntimeError):
    """Raised when the requested assessment_id is stale or superseded."""


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _clamp(value: float, lo: float = -3.0, hi: float = 3.0) -> float:
    return max(lo, min(hi, value))


def compute_fault_fingerprint(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Extract a deterministic 14-D masked normalized feature vector from a snapshot."""
    metrics = snapshot.get("current_metrics") if isinstance(snapshot.get("current_metrics"), dict) else {}
    changes = metrics.get("relative_changes") if isinstance(metrics.get("relative_changes"), dict) else {}
    registration = metrics.get("registration") if isinstance(metrics.get("registration"), dict) else {}
    consistency = metrics.get("consistency") if isinstance(metrics.get("consistency"), dict) else {}
    baseline = snapshot.get("baseline") if isinstance(snapshot.get("baseline"), dict) else {}
    base_consistency = baseline.get("consistency") if isinstance(baseline.get("consistency"), dict) else {}

    shift_x = _finite_float(registration.get("shift_x")) or 0.0
    shift_y = _finite_float(registration.get("shift_y")) or 0.0
    shift_norm = math.hypot(shift_x, shift_y)
    reg_resp = _finite_float(registration.get("response"))

    cur_ng = _finite_float(consistency.get("ng_rate"))
    base_ng = _finite_float(base_consistency.get("ng_rate"))
    unavailable = bool((snapshot.get("detection_availability") or {}).get("unavailable", 0))
    ng_delta = (
        (cur_ng - base_ng)
        if (not unavailable and cur_ng is not None and base_ng is not None)
        else None
    )

    spatial = snapshot.get("spatial_evidence") if isinstance(snapshot.get("spatial_evidence"), dict) else {}
    layer = spatial.get("layer_decomposition") if isinstance(spatial.get("layer_decomposition"), dict) else {}
    cross_frame = spatial.get("cross_frame") if isinstance(spatial.get("cross_frame"), dict) else {}
    clusters = spatial.get("top_clusters") if isinstance(spatial.get("top_clusters"), list) else []
    top_cluster = clusters[0] if clusters and isinstance(clusters[0], dict) else {}

    forecasting = snapshot.get("forecasting") if isinstance(snapshot.get("forecasting"), dict) else {}
    fc_series = forecasting.get("series") if isinstance(forecasting.get("series"), dict) else {}
    ttd_candidates: list[float] = []
    cp_count = 0
    for s_item in fc_series.values():
        if not isinstance(s_item, dict):
            continue
        if s_item.get("changepoint_detected"):
            cp_count += 1
        ttd_obj = s_item.get("time_to_threshold") if isinstance(s_item.get("time_to_threshold"), dict) else {}
        t_mid = _finite_float(ttd_obj.get("T_mid_seconds"))
        if t_mid is not None and t_mid >= 0.0:
            ttd_candidates.append(t_mid)
    min_ttd = min(ttd_candidates) if ttd_candidates else None
    if min_ttd is not None:
        forecast_urgency: float | None = 1.0 / (1.0 + (min_ttd / 300.0))
    elif fc_series:
        forecast_urgency = min(1.0, 0.35 * float(cp_count))
    else:
        forecast_urgency = None

    raw_features: dict[str, float | None] = {
        "sharpness_change": _finite_float(changes.get("sharpness_change")),
        "brightness_change": _finite_float(changes.get("brightness_change")),
        "contrast_change": _finite_float(changes.get("contrast_change")),
        "shift_norm_px": shift_norm if reg_resp is not None else None,
        "registration_response": reg_resp,
        "ng_rate_delta": ng_delta,
        "exceed_area_ratio": _finite_float(spatial.get("exceed_area_ratio")),
        "peak_to_median_ratio": (
            max(0.0, (_finite_float(spatial.get("peak_to_median_ratio")) or 1.0) - 1.0)
            if _finite_float(spatial.get("peak_to_median_ratio")) is not None
            else None
        ),
        "edge_halo_ratio": _finite_float(spatial.get("edge_halo_ratio")),
        "top_elongation": (
            max(0.0, (_finite_float(top_cluster.get("elongation")) or 1.0) - 1.0)
            if _finite_float(top_cluster.get("elongation")) is not None
            else None
        ),
        "shallow_to_deep_ratio": _finite_float(layer.get("shallow_to_deep_ratio")),
        "spatial_iou": _finite_float(cross_frame.get("spatial_iou")),
        "centroid_drift_norm": _finite_float(cross_frame.get("centroid_drift_norm")),
        "forecast_urgency": forecast_urgency,
    }

    vector: list[float] = []
    mask: list[int] = []
    rounded_raw: dict[str, float | None] = {}
    for name, scale in FINGERPRINT_DIMENSIONS:
        val = raw_features.get(name)
        if val is None:
            vector.append(0.0)
            mask.append(0)
            rounded_raw[name] = None
        else:
            vector.append(round(_clamp(val / scale), 6))
            mask.append(1)
            rounded_raw[name] = round(val, 6)

    return {
        "schema_version": 1,
        "fingerprint_version": FINGERPRINT_VERSION,
        "dimensions": [name for name, _ in FINGERPRINT_DIMENSIONS],
        "vector": vector,
        "mask": mask,
        "raw": rounded_raw,
    }


def fingerprint_similarity(left: dict[str, Any], right: dict[str, Any]) -> tuple[float, int]:
    """Compute bounded similarity in [0, 1] and shared dimension count."""
    v1 = left.get("vector")
    m1 = left.get("mask")
    v2 = right.get("vector")
    m2 = right.get("mask")
    if (
        not isinstance(v1, list)
        or not isinstance(m1, list)
        or not isinstance(v2, list)
        or not isinstance(m2, list)
        or len(v1) != len(v2)
        or len(m1) != len(m2)
        or not v1
    ):
        return 0.0, 0

    sq_sum = 0.0
    shared = 0
    for a, ma, b, mb in zip(v1, m1, v2, m2):
        if ma == 1 and mb == 1 and isinstance(a, (int, float)) and isinstance(b, (int, float)):
            diff = float(a) - float(b)
            sq_sum += diff * diff
            shared += 1
    if shared < 3:
        return 0.0, shared
    rms_dist = math.sqrt(sq_sum / float(shared))
    similarity = 1.0 / (1.0 + rms_dist)
    return round(similarity, 4), shared


def resolve_snapshot_origin(
    snapshot: dict[str, Any],
    *,
    session: str | None = None,
    incident_id: int | None = None,
    incident_payload: dict[str, Any] | None = None,
) -> str | None:
    """Resolve strict `'real'` vs `'synthetic'` provenance without defaulting unknown to `'real'`."""
    if incident_payload is not None and session is not None and incident_id is not None:
        try:
            origin, *_ = resolve_incident_origin_and_lineage(session, incident_id, incident_payload)
            return origin if origin in ("real", "synthetic") else None
        except RuntimeError:
            return None

    source = snapshot.get("source")
    synthetic = snapshot.get("synthetic")
    insp_prov = (snapshot.get("inspection_source") or {}).get("provenance")
    if source == "synthetic" or synthetic is True or insp_prov == "synthetic_fixture":
        return "synthetic"
    if source == "camera" and synthetic is False:
        return "real"
    return None


def _evaluate_qualification(
    *,
    session: str,
    incident_id: int,
    incident_payload: dict[str, Any],
    latest_assessment_id: int | None,
    latest_assessment: dict[str, Any] | None,
    has_recovered_event: bool,
) -> dict[str, Any]:
    try:
        origin, *_ = resolve_incident_origin_and_lineage(session, incident_id, incident_payload)
        origin_ok = origin in ("real", "synthetic")
        origin_detail = ""
    except RuntimeError as exc:
        origin = None
        origin_ok = False
        origin_detail = str(exc)

    if latest_assessment_id is None or latest_assessment is None:
        return {
            "qualified": False,
            "reason": "请先提交包含结构化判定的最新人工结论",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }

    projected = project_assessment(latest_assessment) or {}
    if projected.get("assessment_version") != 2:
        return {
            "qualified": False,
            "reason": "故障案例入库要求 v2 结构化人工结论（含处置动作与恢复核验）",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }
    if projected.get("outcome") != "confirmed_change":
        return {
            "qualified": False,
            "reason": "仅人工确认为真实变化（confirmed_change）的事件可沉淀为故障案例",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }
    if projected.get("drift_verdict") != "drift" and projected.get("product_verdict") != "ng":
        return {
            "qualified": False,
            "reason": "需明确判定成像漂移（drift）或产品异常（ng）后方可沉淀为故障案例",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }
    disp = projected.get("disposition_action")
    action = disp.get("action") if isinstance(disp, dict) else None
    if not action or action == "none":
        return {
            "qualified": False,
            "reason": "需记录实际有效处置动作（不能为 none）后方可沉淀为故障案例",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }
    rec = projected.get("recovery_observation")
    rec_status = rec.get("status") if isinstance(rec, dict) else None
    if rec_status != "recovered" and not has_recovered_event:
        return {
            "qualified": False,
            "reason": "需经连续帧自动恢复事件或人工恢复观察确认已恢复（recovered）后方可入库",
            "origin": origin,
            "origin_status": "ok" if origin_ok else "insufficient_origin",
            "origin_detail": origin_detail,
        }
    if not origin_ok:
        return {
            "qualified": False,
            "reason": origin_detail or "事件采集来源无法确认真实／合成属性，拒绝入库",
            "origin": None,
            "origin_status": "insufficient_origin",
            "origin_detail": origin_detail,
        }
    return {
        "qualified": True,
        "reason": "",
        "origin": origin,
        "origin_status": "ok",
        "origin_detail": "",
    }


def _row_to_fault_case(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        case_id,
        created,
        session,
        incident_id,
        assessment_id,
        active,
        origin,
        drift_type,
        outcome,
        product_verdict,
        drift_verdict,
        disposition_action,
        recovery_status,
        fingerprint_json,
        summary_json,
        published_by,
    ) = row
    summary = json.loads(summary_json)
    fingerprint = json.loads(fingerprint_json)
    return {
        "case_id": case_id,
        "created": float(created),
        "session": session,
        "incident_id": int(incident_id),
        "assessment_id": int(assessment_id),
        "active": bool(active),
        "origin": origin,
        "drift_type": drift_type,
        "outcome": outcome,
        "product_verdict": product_verdict,
        "drift_verdict": drift_verdict,
        "disposition_action": disposition_action,
        "recovery_status": recovery_status,
        "published_by": published_by,
        "summary": summary,
        "fingerprint": fingerprint,
    }


def inspect_incident_fault_case(
    *,
    store: "EvidenceStore",
    session: str,
    incident_id: int,
    hydrated_incident_payload: dict[str, Any],
    latest_assessment_id: int | None,
    latest_assessment_payload: dict[str, Any] | None,
    lifecycle_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Inspect whether an incident is already published or eligible for CBR publication."""
    has_recovered_event = any(
        item.get("kind") == "incident_recovered" for item in lifecycle_events
    )
    qual = _evaluate_qualification(
        session=session,
        incident_id=incident_id,
        incident_payload=hydrated_incident_payload,
        latest_assessment_id=latest_assessment_id,
        latest_assessment=latest_assessment_payload,
        has_recovered_event=has_recovered_event,
    )
    with store.connect() as db:
        row = db.execute(
            "SELECT case_id, created, assessment_id, active, origin, disposition_action, "
            "recovery_status, published_by, summary_json "
            "FROM fault_cases WHERE session = ? AND incident_id = ? "
            "ORDER BY created DESC, case_id DESC LIMIT 1",
            (session, incident_id),
        ).fetchone()

    if row is not None:
        case_id, created, published_assessment_id, active_flag, origin, disp_action, rec_status, published_by, summary_raw = row
        summary = json.loads(summary_raw)
        matches_latest = (
            bool(active_flag)
            and latest_assessment_id is not None
            and int(published_assessment_id) == int(latest_assessment_id)
        )
        return {
            "status": "published" if matches_latest else "superseded_assessment",
            "qualified": bool(qual["qualified"]),
            "qualification_reason": qual["reason"],
            "case_id": case_id,
            "created": float(created),
            "assessment_id": int(published_assessment_id),
            "matches_latest_assessment": matches_latest,
            "origin": origin,
            "origin_status": qual["origin_status"],
            "origin_detail": qual["origin_detail"],
            "disposition_action": disp_action,
            "recovery_status": rec_status,
            "recovery_seconds": summary.get("recovery_seconds"),
            "published_by": published_by,
        }

    return {
        "status": "not_published",
        "qualified": bool(qual["qualified"]),
        "qualification_reason": qual["reason"],
        "case_id": None,
        "created": None,
        "assessment_id": None,
        "matches_latest_assessment": None,
        "origin": qual["origin"],
        "origin_status": qual["origin_status"],
        "origin_detail": qual["origin_detail"],
        "disposition_action": None,
        "recovery_status": None,
        "recovery_seconds": None,
        "published_by": None,
    }


def _compute_recovery_seconds(
    incident_created: float,
    recovery_observation: dict[str, Any] | None,
    recovered_event_created: float | None,
) -> float | None:
    if recovered_event_created is not None and recovered_event_created >= incident_created:
        return round(float(recovered_event_created - incident_created), 2)
    if isinstance(recovery_observation, dict) and isinstance(recovery_observation.get("observed_at"), str):
        try:
            obs_dn = datetime.fromisoformat(recovery_observation["observed_at"])
            if obs_dn.tzinfo is not None and obs_dn.utcoffset() is not None:
                obs_ts = obs_dn.timestamp()
                if obs_ts >= incident_created:
                    return round(float(obs_ts - incident_created), 2)
        except ValueError:
            return None
    return None


def publish_fault_case(
    station: "Workstation",
    *,
    session: str,
    incident_id: int,
    assessment_id: int,
    actor: str,
) -> dict[str, Any]:
    """Verify qualification gates and atomically publish a workstation fault case."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session) or incident_id < 1 or assessment_id < 1:
        raise ValueError("无效的会话、事件或人工结论编号")

    with station.lock:
        if station.profile == "lab":
            raise RuntimeError("Lab 事件只读，不支持发布工位故障案例")
        if station.maintenance_busy:
            raise RuntimeError("存储维护进行中，请等待完成后再操作")
        store = station.monitor.store

    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute(
                "SELECT id, kind, created, payload FROM events WHERE session = ? AND id = ?",
                (session, incident_id),
            ).fetchone()
            if row is None:
                raise IncidentNotFoundError("Evidence event does not exist in this session")
            if row[1] != "incident":
                raise IncidentNotFoundError("Not an incident")
            incident_created = float(row[2])
            incident_payload = json.loads(row[3])
            if not isinstance(incident_payload, dict):
                raise RuntimeError("事件记录结构损坏，无法发布故障案例")

            latest_row = db.execute(
                "SELECT e.id, e.created, e.payload FROM event_projection p "
                "JOIN events e ON e.id = p.event_id "
                "WHERE p.session = ? AND p.kind = 'incident_assessment' AND p.incident_id = ? "
                "ORDER BY p.event_id DESC LIMIT 1",
                (session, incident_id),
            ).fetchone()
            if latest_row is None:
                raise FaultCaseQualificationError("事件尚未提交人工结论，无法沉淀为故障案例")
            latest_id = int(latest_row[0])
            assessment_created = float(latest_row[1])
            latest_payload = json.loads(latest_row[2])
            if latest_id != int(assessment_id):
                raise FaultCaseConflictError(
                    f"人工结论已更新（当前最新编号 #{latest_id}），请刷新核对后再发布故障案例"
                )

            existing = db.execute(
                "SELECT * FROM fault_cases WHERE session = ? AND incident_id = ? AND assessment_id = ?",
                (session, incident_id, assessment_id),
            ).fetchone()
            if existing is not None:
                record = _row_to_fault_case(existing)
                db.commit()
                return {**record, "already_published": True}

            recovered_row = db.execute(
                "SELECT e.created FROM event_projection p "
                "JOIN events e ON e.id = p.event_id "
                "WHERE p.session = ? AND p.kind = 'incident_recovered' AND p.incident_id = ? "
                "ORDER BY p.event_id DESC LIMIT 1",
                (session, incident_id),
            ).fetchone()
            recovered_created = float(recovered_row[0]) if recovered_row is not None else None

            qual = _evaluate_qualification(
                session=session,
                incident_id=incident_id,
                incident_payload=incident_payload,
                latest_assessment_id=latest_id,
                latest_assessment=latest_payload,
                has_recovered_event=recovered_created is not None,
            )
            if not qual["qualified"]:
                raise FaultCaseQualificationError(qual["reason"])

            origin = str(qual["origin"])
            projected = project_assessment(latest_payload) or {}
            snapshot = incident_payload.get("snapshot")
            if not isinstance(snapshot, dict):
                raise RuntimeError("事件缺少模型快照，无法提取故障特征指纹")

            fingerprint = compute_fault_fingerprint(snapshot)
            rule_report = incident_payload.get("rule_report") if isinstance(incident_payload.get("rule_report"), dict) else {}
            drift_type = str(rule_report.get("drift_type") or "unknown")
            disp = projected.get("disposition_action") or {}
            disp_action = str(disp.get("action") or "other")
            disp_note = str(disp.get("note") or "").strip()[:500]
            rec_obs = projected.get("recovery_observation") if isinstance(projected.get("recovery_observation"), dict) else None
            rec_status = (
                "recovered"
                if (rec_obs and rec_obs.get("status") == "recovered") or recovered_created is not None
                else str((rec_obs or {}).get("status") or "not_observed")
            )
            recovery_seconds = _compute_recovery_seconds(
                incident_created=incident_created,
                recovery_observation=rec_obs,
                recovered_event_created=recovered_created,
            )

            spatial = snapshot.get("spatial_evidence") if isinstance(snapshot.get("spatial_evidence"), dict) else {}
            top_clusters = spatial.get("top_clusters") if isinstance(spatial.get("top_clusters"), list) else []
            primary_grid = top_clusters[0].get("grid_cell") if top_clusters and isinstance(top_clusters[0], dict) else None

            case_seed = json.dumps(
                {"session": session, "incident_id": incident_id, "assessment_id": assessment_id},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            case_id = "fc-" + hashlib.sha256(case_seed).hexdigest()[:16]
            now = time.time()
            published_by = (actor or "local-operator").strip()[:200]

            summary = {
                "confirmed_note": str(projected.get("note") or "")[:500],
                "disposition_note": disp_note,
                "recovery_note": str((rec_obs or {}).get("note") or "")[:500],
                "recovery_seconds": recovery_seconds,
                "frame": incident_payload.get("frame"),
                "baseline_generation": incident_payload.get("baseline_generation"),
                "primary_grid_cell": primary_grid,
                "persistence_clue": ((spatial.get("cross_frame") or {}).get("persistence_clue") if isinstance(spatial, dict) else None),
            }

            db.execute(
                "UPDATE fault_cases SET active = 0 WHERE session = ? AND incident_id = ? AND assessment_id != ?",
                (session, incident_id, assessment_id),
            )
            db.execute(
                "INSERT INTO fault_cases ("
                "case_id, created, session, incident_id, assessment_id, active, origin, drift_type, "
                "outcome, product_verdict, drift_verdict, disposition_action, recovery_status, "
                "fingerprint_json, summary_json, published_by"
                ") VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    case_id,
                    now,
                    session,
                    incident_id,
                    assessment_id,
                    origin,
                    drift_type,
                    str(projected.get("outcome")),
                    str(projected.get("product_verdict")),
                    str(projected.get("drift_verdict")),
                    disp_action,
                    rec_status,
                    json.dumps(fingerprint, ensure_ascii=False, sort_keys=True, allow_nan=False),
                    json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False),
                    published_by,
                ),
            )
            store.append(
                session,
                "fault_case_published",
                now,
                {
                    "incident_id": incident_id,
                    "assessment_id": assessment_id,
                    "case_id": case_id,
                    "origin": origin,
                    "drift_type": drift_type,
                    "disposition_action": disp_action,
                    "recovery_status": rec_status,
                    "recovery_seconds": recovery_seconds,
                    "published_by": published_by,
                },
                connection=db,
            )
            row_after = db.execute(
                "SELECT * FROM fault_cases WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            assert row_after is not None
            record = _row_to_fault_case(row_after)
            db.commit()
            return {**record, "already_published": False}
        except BaseException:
            db.rollback()
            raise


def list_fault_cases(
    store: "EvidenceStore",
    *,
    origin: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List active verified workstation fault cases ordered newest-first (excluding superseded assessments)."""
    bounded_limit = max(1, min(int(limit), 200))
    active_join = (
        "SELECT fc.* FROM fault_cases fc "
        "LEFT JOIN incident_projection ip "
        "ON ip.session = fc.session AND ip.incident_id = fc.incident_id "
        "WHERE fc.active = 1 AND (ip.incident_id IS NULL OR ip.latest_assessment_id = fc.assessment_id)"
    )
    with store.connect() as db:
        if origin in ("real", "synthetic"):
            rows = db.execute(
                active_join + " AND fc.origin = ? ORDER BY fc.created DESC, fc.case_id DESC LIMIT ?",
                (origin, bounded_limit),
            ).fetchall()
        else:
            rows = db.execute(
                active_join + " ORDER BY fc.created DESC, fc.case_id DESC LIMIT ?",
                (bounded_limit,),
            ).fetchall()
    return [_row_to_fault_case(row) for row in rows]


def retrieve_similar_fault_cases(
    store: "EvidenceStore",
    snapshot: dict[str, Any],
    *,
    session: str | None = None,
    incident_id: int | None = None,
    incident_payload: dict[str, Any] | None = None,
    top_k: int = 3,
    min_similarity: float = 0.35,
) -> list[dict[str, Any]]:
    """Retrieve Top-K verified workstation fault cases matching provenance and feature fingerprint."""
    origin = resolve_snapshot_origin(
        snapshot,
        session=session,
        incident_id=incident_id,
        incident_payload=incident_payload,
    )
    if origin not in ("real", "synthetic"):
        return []

    query_fp = compute_fault_fingerprint(snapshot)
    with store.connect() as db:
        rows = db.execute(
            "SELECT fc.* FROM fault_cases fc "
            "LEFT JOIN incident_projection ip "
            "ON ip.session = fc.session AND ip.incident_id = fc.incident_id "
            "WHERE fc.origin = ? AND fc.active = 1 "
            "AND (ip.incident_id IS NULL OR ip.latest_assessment_id = fc.assessment_id) "
            "ORDER BY fc.created DESC, fc.case_id DESC LIMIT 250",
            (origin,),
        ).fetchall()

    candidates: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_fault_case(row)
        if session is not None and incident_id is not None:
            if item["session"] == session and item["incident_id"] == int(incident_id):
                continue
        sim, shared_dims = fingerprint_similarity(query_fp, item["fingerprint"])
        if sim < min_similarity:
            continue
        summary = item["summary"]
        candidates.append(
            {
                "case_id": item["case_id"],
                "similarity": sim,
                "shared_dimensions": shared_dims,
                "origin": item["origin"],
                "session": item["session"],
                "incident_id": item["incident_id"],
                "created": item["created"],
                "drift_type": item["drift_type"],
                "product_verdict": item["product_verdict"],
                "drift_verdict": item["drift_verdict"],
                "disposition_action": item["disposition_action"],
                "disposition_note": summary.get("disposition_note", ""),
                "confirmed_note": summary.get("confirmed_note", ""),
                "recovery_status": item["recovery_status"],
                "recovery_seconds": summary.get("recovery_seconds"),
                "primary_grid_cell": summary.get("primary_grid_cell"),
            }
        )

    candidates.sort(key=lambda entry: (-entry["similarity"], -entry["created"], entry["case_id"]))
    return deepcopy(candidates[: max(1, min(int(top_k), 5))])
