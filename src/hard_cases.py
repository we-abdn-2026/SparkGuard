"""Lossless incident-to-SharedAssets hard-case enrollment with strict lineage."""

import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import time
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from src.acquisition import HardCaseConflictError, acquisition_io, hard_case_ids
from src.dataset_checks import batch_key
from src.evidence_attachments import EvidenceAttachmentError, verify_png_bytes
from src.human_facts import IncidentNotFoundError, project_assessment
from src.monitoring.image_analyzer import ImageQualityAnalyzer

if TYPE_CHECKING:
    from src.api.service import Workstation
    from src.asset_io import SharedAssets
    from src.storage import EvidenceStore

RESERVED_CONDITION_KEYS = frozenset(
    {"capture_source", "capture_batch_id", "capture_session", "incident_id"}
)


class HardCaseCompletionUnknownError(RuntimeError):
    """Raised when the shared asset is published on disk, but the DB completion event failed."""

    def __init__(
        self,
        message: str,
        *,
        batch_id: str,
        sample_id: str,
        assessment_id: int,
        image_sha256: str,
    ):
        super().__init__(message)
        self.batch_id = batch_id
        self.sample_id = sample_id
        self.assessment_id = assessment_id
        self.image_sha256 = image_sha256


def read_incident_current_png(store: "EvidenceStore", raw_images: Any) -> bytes:
    """Read and strictly verify raw `images.current` PNG bytes without re-encoding."""
    if not isinstance(raw_images, dict) or raw_images.get("current") is None:
        raise RuntimeError("事件缺少当前帧冻结图像，无法加入难例池")
    current = raw_images["current"]
    if isinstance(current, dict):
        return store.attachments.read_png_bytes(current, slot="current")
    if isinstance(current, str):
        try:
            png_bytes = base64.b64decode(current.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise EvidenceAttachmentError("历史内联事件图像编码损坏") from exc
        if base64.b64encode(png_bytes).decode("ascii") != current:
            raise EvidenceAttachmentError("历史内联事件图像非规范编码")
        verify_png_bytes(png_bytes)
        return png_bytes
    raise EvidenceAttachmentError("事件图像槽位格式无效 (current)")


def resolve_incident_origin_and_lineage(
    session: str,
    incident_id: int,
    incident_payload: dict[str, Any],
) -> tuple[str, str, dict[str, str], dict[str, Any], dict[str, Any]]:
    source = incident_payload.get("source")
    if source not in ("synthetic", "camera", "video", "dataset"):
        raise RuntimeError(
            "insufficient_origin: 事件采集来源未知，无法确认真实／合成来源声明"
        )

    injected = bool(incident_payload.get("injected"))
    raw_scenario = incident_payload.get("scenario")
    scenario = raw_scenario.strip() if isinstance(raw_scenario, str) and raw_scenario.strip() else "none"
    if len(scenario) > 200:
        scenario = scenario[:200]

    raw_sample = incident_payload.get("sample")
    sample = raw_sample if isinstance(raw_sample, dict) else None

    if sample is not None:
        sample_origin = sample.get("origin")
        if sample_origin not in ("real", "synthetic"):
            raise RuntimeError(
                "insufficient_origin: 样本缺少可核验的真实／合成来源声明，拒绝默认按真实样本入池"
            )
        origin = "synthetic" if incident_payload.get("synthetic") is True else sample_origin
        sample_pert_raw = sample.get("perturbation")
        sample_pert = (
            sample_pert_raw.strip()
            if isinstance(sample_pert_raw, str) and sample_pert_raw.strip()
            else "none"
        )
        perturbation = (
            scenario
            if (injected and scenario != "none" and sample_pert == "none")
            else sample_pert
        )[:200]

        conditions: dict[str, str] = {}
        raw_conditions = sample.get("conditions")
        if isinstance(raw_conditions, dict):
            for key, value in raw_conditions.items():
                if len(conditions) >= 22:
                    break
                if (
                    isinstance(key, str)
                    and isinstance(value, str)
                    and key.strip()
                    and value.strip()
                    and key.strip() not in RESERVED_CONDITION_KEYS
                ):
                    conditions[key.strip()[:200]] = value.strip()[:200]

        dataset_id = sample.get("dataset_id")
        if isinstance(sample.get("lineage"), dict) and sample.get("lineage"):
            root_lineage = deepcopy(sample["lineage"])
        else:
            root_lineage = {
                "kind": "dataset",
                "source_id": str(dataset_id or session),
                "sample_id": str(sample.get("id") or f"incident-{incident_id}"),
                "batch_key": batch_key(sample) if isinstance(sample.get("batch"), str) else f"session:{session}",
            }
        source_provenance = {
            "kind": "dataset_replay_incident",
            "dataset_id": dataset_id,
            "sample_id": sample.get("id"),
            "sample_batch": sample.get("batch"),
            "source": source,
            "synthetic": bool(incident_payload.get("synthetic")),
            "injected": injected,
            "scenario": scenario,
        }
        return origin, perturbation, conditions, source_provenance, root_lineage

    if source == "synthetic" or incident_payload.get("synthetic") is True:
        origin = "synthetic"
    elif source == "camera" and incident_payload.get("synthetic") is False:
        origin = "real"
    else:
        raise RuntimeError(
            "insufficient_origin: 本地视频或缺少来源声明的事件无法自动确认真实／合成属性，不能默认按真实样本入池"
        )

    perturbation = (scenario if (injected and scenario != "none") else "none")[:200]
    root_lineage = {
        "kind": "incident_hard_case",
        "source_id": f"{session}:{incident_id}",
        "sample_id": "current",
        "batch_key": f"session:{session}",
    }
    source_provenance = {
        "kind": "live_incident",
        "source": source,
        "synthetic": bool(incident_payload.get("synthetic")),
        "injected": injected,
        "scenario": scenario,
    }
    return origin, perturbation, {}, source_provenance, root_lineage


def inspect_incident_hard_case(
    *,
    store: "EvidenceStore",
    shared_assets: "SharedAssets | None",
    session: str,
    incident_id: int,
    hydrated_incident_payload: dict[str, Any],
    latest_assessment_id: int | None,
) -> tuple[str | None, dict[str, Any]]:
    """Derive current image SHA-256 and hard-case status for incident bundle reads."""
    current_sha256: str | None = None
    images = hydrated_incident_payload.get("images")
    if isinstance(images, dict) and isinstance(images.get("current"), str):
        try:
            raw_bytes = base64.b64decode(images["current"].encode("ascii"), validate=True)
            current_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        except (ValueError, UnicodeEncodeError):
            current_sha256 = None

    try:
        resolve_incident_origin_and_lineage(session, incident_id, hydrated_incident_payload)
        origin_status = "ok"
        origin_detail = ""
    except RuntimeError as exc:
        origin_status = "insufficient_origin"
        origin_detail = str(exc)

    enrolled_events = store.all_events(session, kind="hard_case_enrolled", incident_id=incident_id)
    intent_events = store.all_events(session, kind="hard_case_intent", incident_id=incident_id)

    asset_entry: dict[str, Any] | None = None
    asset_error = ""
    if shared_assets is not None and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session) and incident_id >= 1:
        try:
            with shared_assets.read_scope():
                asset_entry = shared_assets.acquisition.find_incident_hard_case(session, incident_id)
        except (ValueError, RuntimeError, OSError) as exc:
            asset_error = str(exc)

    if asset_entry is not None:
        record = asset_entry["record"]
        has_completion = any(
            item["payload"].get("batch_id") == asset_entry["batch_id"]
            and item["payload"].get("sample_id") == asset_entry["sample_id"]
            and item["payload"].get("assessment_id") == record.get("assessment_id")
            for item in enrolled_events
        )
        enrolled_assessment_id = record.get("assessment_id")
        return current_sha256, {
            "status": "enrolled" if has_completion else "verification_required",
            "batch_id": asset_entry["batch_id"],
            "sample_id": asset_entry["sample_id"],
            "assessment_id": enrolled_assessment_id,
            "image_sha256": record.get("image_sha256"),
            "enrolled_by": record.get("enrolled_by"),
            "enrolled_at": record.get("enrolled_at"),
            "matches_latest_assessment": (
                latest_assessment_id is not None and enrolled_assessment_id == latest_assessment_id
            ),
            "origin_status": origin_status,
            "origin_detail": origin_detail,
            "error": asset_error,
        }

    if enrolled_events or intent_events:
        latest_ref = (enrolled_events or intent_events)[-1]["payload"]
        return current_sha256, {
            "status": "verification_required",
            "batch_id": latest_ref.get("batch_id"),
            "sample_id": latest_ref.get("sample_id"),
            "assessment_id": latest_ref.get("assessment_id"),
            "image_sha256": latest_ref.get("image_sha256"),
            "enrolled_by": latest_ref.get("actor"),
            "enrolled_at": None,
            "matches_latest_assessment": (
                latest_assessment_id is not None
                and latest_ref.get("assessment_id") == latest_assessment_id
            ),
            "origin_status": origin_status,
            "origin_detail": origin_detail,
            "error": asset_error or "共享难例样本缺失或待核对",
        }

    return current_sha256, {
        "status": "not_enrolled",
        "batch_id": None,
        "sample_id": None,
        "assessment_id": None,
        "image_sha256": None,
        "enrolled_by": None,
        "enrolled_at": None,
        "matches_latest_assessment": None,
        "origin_status": origin_status,
        "origin_detail": origin_detail,
        "error": asset_error,
    }


def enroll_incident_hard_case(
    station: "Workstation",
    *,
    session: str,
    incident_id: int,
    assessment_id: int,
    image_sha256: str,
    actor: str,
) -> dict[str, Any]:
    """Execute the 8-step lossless hard-case publication protocol."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session) or incident_id < 1:
        raise ValueError("无效的会话或事件编号")

    # Step 1: Acquire SharedAssets write token (honors workspace-backup freeze).
    token = station.shared_assets.begin_write()
    published_new_asset = False
    try:
        # Step 2: Short lock to verify workstation state and capture EvidenceStore identity.
        with station.lock:
            if station.profile == "lab":
                raise RuntimeError("Lab 事件只读，不支持难例入池")
            if station.maintenance_busy:
                raise RuntimeError("存储维护进行中，请等待完成后再操作")
            store = station.monitor.store

        # Step 3: Lock-free consistent read snapshot and lossless attachment verification.
        with store.attachments.lifecycle.shared(), store.connect() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT id, kind, created, payload FROM events WHERE session=? AND id=?",
                (session, incident_id),
            ).fetchone()
            if row is None:
                raise IncidentNotFoundError("Evidence event does not exist in this session")
            if row[1] != "incident":
                raise IncidentNotFoundError("Not an incident")
            incident_created = float(row[2])
            incident_payload = json.loads(row[3])
            if not isinstance(incident_payload, dict):
                raise RuntimeError("事件记录结构损坏，无法入池")

            latest_assessment_row = db.execute(
                "SELECT e.id, e.created, e.payload FROM event_projection p "
                "JOIN events e ON e.id = p.event_id "
                "WHERE p.session = ? AND p.kind = 'incident_assessment' AND p.incident_id = ? "
                "ORDER BY p.event_id DESC LIMIT 1",
                (session, incident_id),
            ).fetchone()
            target_assessment_row = db.execute(
                "SELECT e.id, e.created, e.payload FROM event_projection p "
                "JOIN events e ON e.id = p.event_id "
                "WHERE p.session = ? AND p.kind = 'incident_assessment' "
                "  AND p.incident_id = ? AND p.event_id = ?",
                (session, incident_id, assessment_id),
            ).fetchone()

            enrolled_rows = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT e.payload FROM event_projection p "
                    "JOIN events e ON e.id = p.event_id "
                    "WHERE p.session = ? AND p.kind = 'hard_case_enrolled' AND p.incident_id = ? "
                    "ORDER BY p.event_id",
                    (session, incident_id),
                ).fetchall()
            ]
            png_bytes = read_incident_current_png(store, incident_payload.get("images"))

        actual_sha256 = hashlib.sha256(png_bytes).hexdigest()
        if actual_sha256 != image_sha256:
            raise RuntimeError("事件冻结图像摘要与请求不一致，拒绝入池")

        decoded = cv2.imdecode(np.frombuffer(png_bytes, np.uint8), cv2.IMREAD_COLOR)
        if decoded is None or decoded.shape != (480, 640, 3):
            raise RuntimeError("事件冻结图像尺寸不符合 640x480 BGR 资产规范，拒绝入池")
        image_quality = ImageQualityAnalyzer().analyze(decoded).to_dict()

        origin, perturbation, conditions, source_provenance, root_lineage = (
            resolve_incident_origin_and_lineage(session, incident_id, incident_payload)
        )
        batch_id, sample_id = hard_case_ids(session, incident_id)

        # Check existing published asset under `A` before enforcing latest-assessment gate,
        # so partial-failure repair remains recoverable even if a newer assessment was saved later.
        with station.shared_assets.io_lock, acquisition_io():
            existing = station.acquisition.find_incident_hard_case(session, incident_id)

        if existing is not None:
            record = existing["record"]
            bound_assessment_id = int(record.get("assessment_id"))
            if record.get("image_sha256") != actual_sha256:
                raise HardCaseConflictError(
                    "该事件已按其他图像摘要入池，拒绝覆盖已有难例样本",
                    batch_id=batch_id,
                    sample_id=sample_id,
                    existing={
                        "batch_id": batch_id,
                        "sample_id": sample_id,
                        "assessment_id": bound_assessment_id,
                        "image_sha256": record.get("image_sha256"),
                    },
                )
            already_recorded = any(
                item.get("batch_id") == batch_id
                and item.get("sample_id") == sample_id
                and item.get("assessment_id") == bound_assessment_id
                for item in enrolled_rows
            )
            if assessment_id != bound_assessment_id:
                # If the previous enrollment left `hard_case_enrolled` unwritten (partial failure),
                # allow repairing the bound `bound_assessment_id` even when caller passed the newer latest assessment_id,
                # as long as `assessment_id` is a valid latest assessment on this incident; otherwise report conflict.
                if (
                    not already_recorded
                    and latest_assessment_row is not None
                    and int(latest_assessment_row[0]) == assessment_id
                ):
                    assessment_id = bound_assessment_id
                else:
                    raise HardCaseConflictError(
                        "该事件已按其他人工评估入池，拒绝覆盖已有难例样本",
                        batch_id=batch_id,
                        sample_id=sample_id,
                        existing={
                            "batch_id": batch_id,
                            "sample_id": sample_id,
                            "assessment_id": bound_assessment_id,
                            "image_sha256": record.get("image_sha256"),
                        },
                    )
            product_verdict = (
                "ng" if (record.get("label") or {}).get("defect") == "defect" else "ok"
            )
            if already_recorded:
                return {
                    "status": "enrolled",
                    "created": False,
                    "batch_id": batch_id,
                    "sample_id": sample_id,
                    "assessment_id": bound_assessment_id,
                    "image_sha256": actual_sha256,
                    "origin": record["origin"],
                    "perturbation": record["perturbation"],
                    "label": record["label"],
                }
        else:
            if (
                latest_assessment_row is None
                or target_assessment_row is None
                or int(latest_assessment_row[0]) != assessment_id
            ):
                raise RuntimeError(
                    "评估记录不属于该事件或已不是最新人工结论，请刷新后使用最新结论入池"
                )
            assessment_snapshot = project_assessment(json.loads(latest_assessment_row[2]))
            assert assessment_snapshot is not None
            product_verdict = assessment_snapshot.get("product_verdict")
            if product_verdict not in ("ok", "ng"):
                raise RuntimeError("难例入池要求最新人工结论具备明确的产品判定（OK 或 NG）")
            # Step 4: Persist enrollment intent before mutating SharedAssets.
            store.append(
                session,
                "hard_case_intent",
                time.time(),
                {
                    "incident_id": incident_id,
                    "batch_id": batch_id,
                    "sample_id": sample_id,
                    "assessment_id": assessment_id,
                    "image_sha256": actual_sha256,
                    "actor": actor[:200],
                },
            )
            # Step 5: Inside `A`, re-check idempotency, stage raw PNG + metadata, and publish atomically.
            captured_at = datetime.fromtimestamp(incident_created, tz=timezone.utc).isoformat()
            enrolled_at = datetime.now(timezone.utc).isoformat()
            with station.shared_assets.io_lock, acquisition_io():
                batch_id, sample_id, record, created = (
                    station.acquisition.save_incident_hard_case(
                        source_session=session,
                        incident_id=incident_id,
                        source=str(incident_payload["source"]),
                        source_frame=int(incident_payload["frame"]),
                        source_generation=int(incident_payload["baseline_generation"]),
                        captured_at=captured_at,
                        content=png_bytes,
                        image_sha256=actual_sha256,
                        origin=origin,
                        perturbation=perturbation,
                        conditions=conditions,
                        product_verdict=product_verdict,
                        assessment_id=assessment_id,
                        assessment_snapshot=assessment_snapshot,
                        source_provenance=source_provenance,
                        root_lineage=root_lineage,
                        image_quality=image_quality,
                        enrolled_by=actor,
                        enrolled_at=enrolled_at,
                    )
                )
                published_new_asset = created

        # Step 7: Append completion record (Step 6 revision bump + Step 8 token release run in finally).
        try:
            store.append(
                session,
                "hard_case_enrolled",
                time.time(),
                {
                    "incident_id": incident_id,
                    "batch_id": batch_id,
                    "sample_id": sample_id,
                    "assessment_id": assessment_id,
                    "image_sha256": actual_sha256,
                    "origin": record["origin"],
                    "perturbation": record["perturbation"],
                    "product_verdict": product_verdict,
                    "actor": actor[:200],
                },
            )
        except (sqlite3.Error, OSError) as exc:
            raise HardCaseCompletionUnknownError(
                "难例样本已写入共享资产池，但生产事件完成记录保存失败；请重试同请求补齐记录或人工核对",
                batch_id=batch_id,
                sample_id=sample_id,
                assessment_id=assessment_id,
                image_sha256=actual_sha256,
            ) from exc

        return {
            "status": "enrolled",
            "created": published_new_asset,
            "batch_id": batch_id,
            "sample_id": sample_id,
            "assessment_id": assessment_id,
            "image_sha256": actual_sha256,
            "origin": record["origin"],
            "perturbation": record["perturbation"],
            "label": record["label"],
        }
    finally:
        # Step 6 & 8: Bump SharedAssets revision once if a new file was published, and release write token.
        station.shared_assets.end_write(token, bump_revision=published_new_asset)
