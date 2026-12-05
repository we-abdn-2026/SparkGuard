"""Workstation CBR fault-case publication and query HTTP adapters."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api.deps import control_actor, station
from src.api.history import IncidentNotFoundError, capture_history
from src.fault_cases import (
    FaultCaseConflictError,
    FaultCaseQualificationError,
    list_fault_cases,
    publish_fault_case,
)

SQLITE_INT64_MAX = (1 << 63) - 1


class FaultCasePublishCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    assessment_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)


router = APIRouter()


@router.post("/api/sessions/{session}/incidents/{event_id}/fault-case")
def create_fault_case(
    session: str,
    event_id: int,
    command: FaultCasePublishCommand,
    request: Request,
):
    s = station(request)
    actor = control_actor(request)
    try:
        return publish_fault_case(
            s,
            session=session,
            incident_id=event_id,
            assessment_id=command.assessment_id,
            actor=actor,
        )
    except IncidentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FaultCaseConflictError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except FaultCaseQualificationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/api/fault-cases")
def get_fault_cases(
    request: Request,
    origin: Literal["real", "synthetic"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    ctx = capture_history(station(request))
    return {"items": list_fault_cases(ctx.store, origin=origin, limit=limit)}
