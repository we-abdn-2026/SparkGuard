"""Read-only HTTP adapter for bounded local Agentic RCA evidence tools (Slice 36)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from src.api.deps import station
from src.api.history import capture_history
from src.llm.rca_tools import execute_bounded_rca_tools

router = APIRouter()


@router.get("/api/sessions/{session}/incidents/{event_id}/rca-tools")
def incident_rca_tools(
    session: str,
    event_id: int,
    request: Request,
    window_hours: float = Query(default=24.0, ge=0.25, le=168.0),
    tools: str | None = Query(default=None, max_length=300),
):
    context = capture_history(station(request))
    try:
        event = context.store.event(session, event_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if event["kind"] != "incident":
        raise HTTPException(404, "Not an incident")

    requested: list[str] | None = None
    if tools is not None and tools.strip():
        requested = [part.strip() for part in tools.split(",") if part.strip()]

    snapshot = event["payload"].get("snapshot")
    if not isinstance(snapshot, dict):
        snapshot = {}

    try:
        return execute_bounded_rca_tools(
            context.store,
            snapshot,
            session=session,
            incident_id=event_id,
            incident_payload=event["payload"],
            incident_created=event["created"],
            requested_tools=requested,
            window_hours=window_hours,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
