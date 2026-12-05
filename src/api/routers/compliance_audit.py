"""Read-only HTTP adapter for Compliance Quality Audit Package ZIP downloads (Slice 39)."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from src.api.deps import station, station_id
from src.api.history import capture_history
from src.compliance_audit import build_compliance_audit_package
from src.human_facts import IncidentNotFoundError

router = APIRouter()


@router.get("/api/sessions/{session}/audit-package")
def session_audit_package(
    session: str,
    request: Request,
    incident_id: int | None = Query(default=None, ge=1),
):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session):
        raise HTTPException(422, "会话标识格式无效")

    s = station(request)
    context = capture_history(s)
    suffix = f"-incident-{incident_id}" if incident_id is not None else ""
    filename = f"spark-audit-{session}{suffix}.zip"
    temporary = tempfile.TemporaryDirectory(prefix="spark-compliance-audit-")
    try:
        target = Path(temporary.name) / filename
        build_compliance_audit_package(
            context.store,
            target,
            station_id=station_id(request),
            session=session,
            incident_id=incident_id,
            vision_catalog=s.vision_catalog,
        )
        return FileResponse(
            target,
            media_type="application/zip",
            filename=filename,
            background=BackgroundTask(temporary.cleanup),
        )
    except IncidentNotFoundError as exc:
        temporary.cleanup()
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        temporary.cleanup()
        raise HTTPException(404, str(exc)) from exc
    except Exception:
        temporary.cleanup()
        raise
