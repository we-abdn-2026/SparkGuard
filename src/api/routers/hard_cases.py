"""Incident hard-case enrollment HTTP adapter."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.acquisition import HardCaseConflictError
from src.api.deps import control_actor, station
from src.api.history import IncidentNotFoundError
from src.hard_cases import HardCaseCompletionUnknownError, enroll_incident_hard_case

SQLITE_INT64_MAX = (1 << 63) - 1


class HardCaseEnrollCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    assessment_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


router = APIRouter()


@router.post("/api/sessions/{session}/incidents/{event_id}/hard-case")
def enroll_hard_case(
    session: str,
    event_id: int,
    command: HardCaseEnrollCommand,
    request: Request,
):
    s = station(request)
    actor = control_actor(request)
    try:
        return enroll_incident_hard_case(
            s,
            session=session,
            incident_id=event_id,
            assessment_id=command.assessment_id,
            image_sha256=command.image_sha256,
            actor=actor,
        )
    except IncidentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except HardCaseConflictError as exc:
        return JSONResponse(
            {"detail": str(exc), "existing": exc.existing},
            status_code=409,
        )
    except HardCaseCompletionUnknownError as exc:
        return JSONResponse(
            {
                "detail": str(exc),
                "status": "verification_required",
                "batch_id": exc.batch_id,
                "sample_id": exc.sample_id,
                "assessment_id": exc.assessment_id,
                "image_sha256": exc.image_sha256,
            },
            status_code=503,
        )
