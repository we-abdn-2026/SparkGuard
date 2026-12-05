"""Controlled training-free false-call adaptation and rollback HTTP adapters."""

import asyncio

from fastapi import APIRouter, HTTPException, Path as PathParam, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api.deps import control_actor, station
from src.api.history import IncidentNotFoundError
from src.inspection.patch_memory_visual import (
    AdaptationConflictError,
    AdaptationQualificationError,
    apply_memory_adaptation,
    preview_memory_adaptation,
    rollback_vision_model,
)

SQLITE_INT64_MAX = (1 << 63) - 1


class VisionAdaptPreviewCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    incident_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)
    assessment_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    max_new_patches: int = Field(default=32, ge=1, le=128, strict=True)


class VisionAdaptApplyCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=100)
    session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    incident_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)
    assessment_id: int = Field(ge=1, le=SQLITE_INT64_MAX, strict=True)
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    max_new_patches: int = Field(default=32, ge=1, le=128, strict=True)
    note: str = Field(default="", max_length=500)


class VisionRollbackCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    timeout_seconds: float = Field(default=2.0, ge=0.1, le=10.0)


router = APIRouter()


@router.post("/api/vision/models/{model_id}/adapt-preview")
async def adapt_preview(
    request: Request,
    command: VisionAdaptPreviewCommand,
    model_id: str = PathParam(pattern=r"^[a-f0-9]{64}$"),
):
    s = station(request)
    try:
        return await asyncio.to_thread(
            preview_memory_adaptation,
            s,
            model_id=model_id,
            session=command.session,
            incident_id=command.incident_id,
            assessment_id=command.assessment_id,
            image_sha256=command.image_sha256,
            max_new_patches=command.max_new_patches,
        )
    except IncidentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except AdaptationConflictError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except AdaptationQualificationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/vision/models/{model_id}/adapt-apply")
async def adapt_apply(
    request: Request,
    command: VisionAdaptApplyCommand,
    model_id: str = PathParam(pattern=r"^[a-f0-9]{64}$"),
):
    s = station(request)
    actor = control_actor(request)
    try:
        return await asyncio.to_thread(
            apply_memory_adaptation,
            s,
            model_id=model_id,
            name=command.name,
            session=command.session,
            incident_id=command.incident_id,
            assessment_id=command.assessment_id,
            image_sha256=command.image_sha256,
            preview_token=command.preview_token,
            max_new_patches=command.max_new_patches,
            note=command.note,
            actor=actor,
        )
    except IncidentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except AdaptationConflictError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except AdaptationQualificationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/vision/models/{model_id}/rollback")
async def rollback_model(
    request: Request,
    command: VisionRollbackCommand,
    model_id: str = PathParam(pattern=r"^[a-f0-9]{64}$"),
):
    s = station(request)
    return await asyncio.to_thread(
        rollback_vision_model,
        s,
        model_id=model_id,
        timeout_seconds=command.timeout_seconds,
    )
