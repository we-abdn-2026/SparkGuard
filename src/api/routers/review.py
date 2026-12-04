"""Event queries and incident review HTTP adapters for the workstation."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from src.api.deps import station
from src.api.history import HistoryQueries, IncidentNotFoundError, capture_history
from src.api.service import Workstation


class AssessmentCommand(BaseModel):
    outcome: Literal["confirmed_change", "false_alarm", "insufficient_evidence"]
    note: str = Field(min_length=1, max_length=2000)


class ReviewCommand(BaseModel):
    context: str = Field(default="", max_length=2000)


router = APIRouter()


@router.get("/api/sessions")
def sessions(request: Request, limit: int = Query(default=30, ge=1, le=100), offset: int = Query(default=0, ge=0)):
    return HistoryQueries(capture_history(station(request))).sessions(limit, offset)


@router.get('/api/inbox')
def inbox(request: Request, limit: int = Query(default=20, ge=1, le=50), before: int | None = Query(default=None, ge=1)):
    return HistoryQueries(capture_history(station(request))).inbox(limit, before)


@router.get("/api/sessions/{session}/incidents")
def incidents(session: str, request: Request, limit: int = Query(default=200, ge=1, le=200),
              before: int | None = Query(default=None, ge=1), status: Literal['all', 'pending', 'done'] = 'all',
              search: str = Query(default='', max_length=100), page: bool = False,
              frame: int | None = Query(default=None, ge=0), baseline_generation: int | None = Query(default=None, ge=1)):
    return HistoryQueries(capture_history(station(request))).incidents(
        session, limit=limit, before=before, status=status, search=search,
        page=page, frame=frame, baseline_generation=baseline_generation)


def lifecycle_events(store, session: str, incident_id: int):
    events = [*store.all_events(session, kind="incident_recovered", incident_id=incident_id),
              *store.all_events(session, kind="incident_closed", incident_id=incident_id)]
    return sorted(events, key=lambda e: e["id"])


def incident_lifecycle(s: Workstation, session: str, event: dict, lifecycle: list):
    return HistoryQueries(capture_history(s)).incident_lifecycle(session, event, lifecycle)


def bundle(s: Workstation, session: str, event_id: int):
    try:
        return HistoryQueries(capture_history(s)).incident_bundle(session, event_id)
    except IncidentNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/api/sessions/{session}/incidents/{event_id}")
def incident(session: str, event_id: int, request: Request):
    return bundle(station(request), session, event_id)


@router.post("/api/sessions/{session}/incidents/{event_id}/assessment")
def assessment(session: str, event_id: int, command: AssessmentCommand, request: Request):
    s = station(request)
    with s.lock:
        return {"id": s.monitor.record_incident_assessment(session, event_id, command.outcome, command.note)}


@router.post("/api/sessions/{session}/incidents/{event_id}/review")
def review(session: str, event_id: int, command: ReviewCommand, request: Request):
    s = station(request)
    with s.lock:
        if session != s.monitor.session:
            raise ValueError("历史会话可人工复核，模型复核仅支持当前会话")
        model = s.models.snapshot()
        if model['operation'] is not None:
            raise RuntimeError('模型管理操作进行中，请等待完成')
        if not model['connected']:
            raise RuntimeError("请先在本地模型页启动服务或核验连接")
        s.monitor.request_review(command.context, model['name'], model['endpoint'], incident_id=event_id, deployment=model['validation'], policy=model['policy'])
    return {"status": "pending"}
