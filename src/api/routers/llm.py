"""LLM lifecycle HTTP adapters; task outcomes and executable guards stay unchanged."""

import json
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from src.api.deps import path_access, remote_config, station
from src.llm import SparkXClient


class ModelPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    profile: Literal['resource','balanced','responsive','custom']
    keep_alive_minutes: int = Field(ge=0, le=60)
    timeout_seconds: int = Field(ge=30, le=600)
    autostart: bool
    auto_restart: bool


class ModelTarget(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: Literal['spark-drift:1.7b-q4', 'spark-drift:4b-q4'] | None = None


class ModelCommand(BaseModel):
    name: str = Field(default="spark-drift:1.7b-q4", max_length=100)
    endpoint: str = Field(default="http://127.0.0.1:11435", max_length=200)
    executable: str | None = Field(default=None, max_length=2000)


router = APIRouter()


def executable_path(request, value=None):
    manager = station(request).models
    with manager.lock:
        effective = manager.executable if value is None else value
    if effective and remote_config(request):
        return str(path_access(request).checked(effective))
    return value


@router.post("/api/model/connect")
def connect(command: ModelCommand, request: Request):
    s = station(request)
    s.models.connect(command.name, command.endpoint, SparkXClient, executable_path(request, command.executable))
    return {"ok": True}


@router.post('/api/model/configure')
def configure_model(command: ModelCommand, request: Request):
    station(request).models.configure(command.name, command.endpoint, executable_path(request, command.executable))
    return {'ok': True}


@router.post('/api/model/policy')
def model_policy(command: ModelPolicy, request: Request):
    if command.autostart or command.auto_restart:
        executable_path(request)
    station(request).models.set_policy(command.model_dump())
    return {'ok':True}


@router.post('/api/model/cancel')
def cancel_model(request: Request):
    station(request).models.cancel_operation()
    return {'ok': True}


@router.get('/api/model/diagnostics')
def model_diagnostics(request: Request):
    return Response(json.dumps(station(request).models.diagnostics(), ensure_ascii=False),
                    media_type='application/json',
                    headers={'Content-Disposition': 'attachment; filename="spark-model-diagnostics.json"'})


@router.get('/api/model/tasks/{task_id}')
def model_task(task_id: str, request: Request):
    return station(request).models.tasks.get(task_id)


@router.get('/api/model/logs')
def model_logs(request: Request):
    return station(request).models.log_tail()


# Keep every static model route above this dynamic action route.
@router.post('/api/model/{action}')
def model_operation(action: Literal['check', 'start', 'stop', 'restart', 'prepare', 'validate', 'switch', 'rollback'], request: Request, command: ModelTarget | None = None):
    manager = station(request).models
    with manager.lock:
        if action != 'stop': executable_path(request)
        manager.launch(action, command.name if command else None)
        return JSONResponse({'status': 'pending', 'operation': action, 'task_id': manager.task_id}, status_code=202)
