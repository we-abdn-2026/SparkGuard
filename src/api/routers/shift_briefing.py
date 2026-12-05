"""Read-only HTTP adapter for traceable shift handover briefings (Slice 38)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from src.api.deps import station, station_id
from src.api.history import capture_history
from src.shift_briefing import build_shift_briefing

router = APIRouter()


@router.get("/api/shift-briefing")
def shift_briefing(
    request: Request,
    session: str | None = Query(default=None, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$"),
    hours: float = Query(default=8.0, ge=0.25, le=168.0),
    start_utc: float | None = Query(default=None, gt=0),
    end_utc: float | None = Query(default=None, gt=0),
):
    context = capture_history(station(request))
    try:
        return build_shift_briefing(
            context,
            station_id=station_id(request),
            session=session,
            hours=hours,
            start_utc=start_utc,
            end_utc=end_utc,
        )
    except ValueError as exc:
        msg = str(exc)
        status = 404 if "不存在" in msg else 422
        raise HTTPException(status, msg) from exc
