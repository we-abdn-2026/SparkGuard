"""Software-only line control HTTP adapters with the original lock boundaries."""

from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from src.api.deps import control_actor, station
from src.line_control import SimulationSettings, StopPolicy


class LineConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: str = Field(min_length=3, max_length=2000)
    state: Literal['running', 'stopped']


class LineResetCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: str = Field(min_length=1, max_length=2000)


router = APIRouter()


@router.post('/api/line-control/policy')
def line_policy(command: StopPolicy, request: Request):
    s = station(request)
    with s.lock:
        s.line_control.session = s.monitor.session
        latest = {**s.monitor.latest, 'session':s.monitor.session} if s.monitor.latest else None
        return s.line_control.configure(command.model_dump(), latest)


@router.post('/api/line-control/stop')
def line_stop(request: Request):
    s = station(request)
    with s.lock:
        s.line_control.session = s.monitor.session
        latest = {**s.monitor.latest, 'session':s.monitor.session} if s.monitor.latest else None
        return s.line_control.manual_stop(latest, control_actor(request))


@router.post('/api/line-control/reset')
def line_reset(command: LineResetCommand, request: Request):
    s = station(request)
    with s.lock:
        s.line_control.session = s.monitor.session
        return s.line_control.reset(command.note, control_actor(request))


@router.get('/api/line-control/history')
def line_history(request: Request, before: int | None = Query(default=None, ge=1),
                 limit: int = Query(default=20, ge=1, le=100)):
    return station(request).line_control.history(before, limit)


@router.post('/api/line-control/simulation')
def line_simulation(command: SimulationSettings, request: Request):
    return station(request).line_control.configure_simulation(command.model_dump())


@router.post('/api/line-control/confirm')
def line_confirm(request: Request, command: LineConfirmation):
    return station(request).line_control.confirm(command.note, command.state, control_actor(request))
