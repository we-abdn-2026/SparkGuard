"""Structured 4-dimensional human facts and read-only legacy projection."""

from datetime import datetime
import json
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from src.storage import EvidenceStore

class IncidentNotFoundError(LookupError):
    """Raised when an event ID does not exist or is not an incident."""


ProductVerdict = Literal["ok", "ng", "insufficient_evidence", "not_assessed"]
DriftVerdict = Literal["drift", "no_drift", "insufficient_evidence", "not_assessed"]
DispositionActionKind = Literal[
    "none",
    "inspect",
    "clean_optics",
    "adjust_lighting",
    "adjust_fixture",
    "change_recipe",
    "recalibrate",
    "other",
]
RecoveryStatus = Literal[
    "not_observed",
    "observing",
    "recovered",
    "not_recovered",
    "insufficient_evidence",
]

SQLITE_INT64_MAX = (1 << 63) - 1


def _require_tz_aware(value: datetime | None, field_label: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_label}必须包含明确时区偏移")
    return value


class DispositionAction(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: DispositionActionKind
    note: str = Field(default="", max_length=2000)
    performed_at: datetime | None = None

    @field_validator("performed_at")
    @classmethod
    def _aware_performed_at(cls, value: datetime | None) -> datetime | None:
        return _require_tz_aware(value, "处置执行时间")

    def to_payload(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "note": self.note.strip()[:2000],
            "performed_at": self.performed_at.isoformat() if self.performed_at is not None else None,
        }


class RecoveryEvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    baseline_generation: int = Field(ge=0, le=1_000_000, strict=True)
    frame: int | None = Field(default=None, ge=0, le=100_000_000, strict=True)
    event_id: int | None = Field(default=None, ge=1, le=SQLITE_INT64_MAX, strict=True)

    @model_validator(mode="after")
    def _has_locator(self) -> "RecoveryEvidenceRef":
        if self.frame is None and self.event_id is None:
            raise ValueError("恢复观察证据引用至少需要指定 frame 或 event_id")
        return self

    def to_payload(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "baseline_generation": self.baseline_generation,
            "frame": self.frame,
            "event_id": self.event_id,
        }


class RecoveryObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    status: RecoveryStatus
    note: str = Field(default="", max_length=2000)
    observed_at: datetime | None = None
    evidence: list[RecoveryEvidenceRef] = Field(default_factory=list, max_length=20)

    @field_validator("observed_at")
    @classmethod
    def _aware_observed_at(cls, value: datetime | None) -> datetime | None:
        return _require_tz_aware(value, "恢复观察时间")

    def to_payload(self, verified_evidence: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "status": self.status,
            "note": self.note.strip()[:2000],
            "observed_at": self.observed_at.isoformat() if self.observed_at is not None else None,
            "evidence": verified_evidence,
        }


def has_structured_fields(
    product_verdict: ProductVerdict | None,
    drift_verdict: DriftVerdict | None,
    disposition_action: DispositionAction | None,
    recovery_observation: RecoveryObservation | None,
) -> bool:
    return any(
        item is not None
        for item in (product_verdict, drift_verdict, disposition_action, recovery_observation)
    )


def verify_recovery_evidence(
    store: "EvidenceStore",
    refs: list[RecoveryEvidenceRef],
) -> list[dict[str, Any]]:
    if not refs:
        return []
    verified: list[dict[str, Any]] = []
    with store.connect() as db:
        for ref in refs:
            if ref.event_id is not None:
                row = db.execute(
                    "SELECT kind, payload FROM events WHERE session=? AND id=?",
                    (ref.session, ref.event_id),
                ).fetchone()
                if row is None:
                    raise ValueError(f"恢复观察引用的事件不存在：{ref.session}#{ref.event_id}")
                try:
                    payload = json.loads(row[1])
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"恢复观察引用的事件数据不可读：{ref.session}#{ref.event_id}") from exc
                if not isinstance(payload, dict):
                    raise ValueError(f"恢复观察引用的事件结构无效：{ref.session}#{ref.event_id}")
                event_gen = payload.get("baseline_generation")
                if event_gen is None and isinstance(payload.get("snapshot"), dict):
                    event_gen = payload["snapshot"].get("baseline_generation")
                if event_gen != ref.baseline_generation:
                    raise ValueError(f"恢复观察引用事件的基线代次不匹配：{ref.session}#{ref.event_id}")
                if ref.frame is not None and payload.get("frame") != ref.frame:
                    raise ValueError(f"恢复观察引用事件的帧号不匹配：{ref.session}#{ref.event_id}")
            else:
                assert ref.frame is not None
                rows = db.execute(
                    "SELECT e.payload FROM event_projection p "
                    "JOIN events e ON e.id = p.event_id "
                    "WHERE p.session = ? AND p.frame = ? "
                    "AND p.kind IN ('frame', 'incident', 'incident_updated', 'incident_recovered') "
                    "ORDER BY p.event_id DESC",
                    (ref.session, ref.frame),
                ).fetchall()
                matched = False
                for (raw_payload,) in rows:
                    try:
                        parsed = json.loads(raw_payload)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    row_gen = parsed.get("baseline_generation")
                    if row_gen is None and isinstance(parsed.get("snapshot"), dict):
                        row_gen = parsed["snapshot"].get("baseline_generation")
                    if row_gen == ref.baseline_generation:
                        matched = True
                        break
                if not matched:
                    raise ValueError(
                        f"恢复观察引用的帧记录不存在或基线代次不匹配：{ref.session}@frame={ref.frame}"
                    )
            verified.append(ref.to_payload())
    return verified


def build_assessment_payload(
    *,
    store: "EvidenceStore",
    incident_id: int,
    incident_payload: dict[str, Any],
    outcome: str,
    note: str,
    actor: str | None = None,
    product_verdict: ProductVerdict | None = None,
    drift_verdict: DriftVerdict | None = None,
    disposition_action: DispositionAction | None = None,
    recovery_observation: RecoveryObservation | None = None,
) -> dict[str, Any]:
    cleaned_note = note.strip()[:2000]
    base = {
        "incident_id": incident_id,
        "outcome": outcome,
        "note": cleaned_note,
        "frame": incident_payload["frame"],
        "baseline_generation": incident_payload["baseline_generation"],
        "provenance": "operator_supplied_not_independently_verified",
    }
    if not has_structured_fields(
        product_verdict, drift_verdict, disposition_action, recovery_observation
    ):
        return base

    verified_refs = (
        verify_recovery_evidence(store, recovery_observation.evidence)
        if recovery_observation is not None
        else []
    )
    return {
        "assessment_version": 2,
        **base,
        "actor": (actor or "local-operator")[:200],
        "product_verdict": product_verdict if product_verdict is not None else "not_assessed",
        "drift_verdict": drift_verdict if drift_verdict is not None else "not_assessed",
        "disposition_action": (
            disposition_action.to_payload() if disposition_action is not None else None
        ),
        "recovery_observation": (
            recovery_observation.to_payload(verified_refs)
            if recovery_observation is not None
            else None
        ),
    }


def project_assessment(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Project v1 and v2 assessments into a uniform read view without mutating stored bytes.

    Never infer product truth from legacy `outcome` (`false_alarm` != `ok`,
    `confirmed_change` != `ng`).
    """
    if payload is None:
        return None
    if payload.get("assessment_version") == 2:
        return {
            **payload,
            "assessment_version": 2,
            "product_verdict": payload.get("product_verdict", "not_assessed"),
            "drift_verdict": payload.get("drift_verdict", "not_assessed"),
            "disposition_action": payload.get("disposition_action"),
            "recovery_observation": payload.get("recovery_observation"),
            "actor": payload.get("actor"),
        }
    return {
        **payload,
        "assessment_version": 1,
        "product_verdict": "not_assessed",
        "drift_verdict": "not_assessed",
        "disposition_action": None,
        "recovery_observation": None,
        "actor": payload.get("actor"),
    }
