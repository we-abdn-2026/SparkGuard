"""Baseline HTTP adapters; calibration and evidence remain workstation-owned."""

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from src.api.deps import station
from src.api.history import HistoryQueries, capture_history


class BaselineCommand(BaseModel):
    count: int = Field(default=20, ge=10, le=100)
    note: str = Field(default="", max_length=2000)


router = APIRouter()


@router.post("/api/baseline")
def baseline(command: BaselineCommand, request: Request):
    s = station(request)
    with s.lock:
        s.require_transition_idle()
        s.require_preview_idle()
        if s.replay is not None:
            raise RuntimeError("回放基线由清单固定，请在样本管理中重新建立回放")
        s.running = False
        s.monitor.calibrate(command.count, command.note)
        s.on_context_changed()
        s._state_epoch += 1
    return {"ok": True}


@router.delete("/api/baseline")
def reset(request: Request):
    s = station(request)
    with s.lock:
        s.require_transition_idle()
        s.require_preview_idle()
        if s.replay is not None:
            raise RuntimeError("回放基线由清单固定，请切换采集源后操作")
        s.running = False
        s.monitor.reset_baseline()
        s.on_context_changed()
        s._state_epoch += 1
    return {"ok": True}


@router.get("/api/baselines")
def baselines(request: Request):
    return HistoryQueries(capture_history(station(request))).baselines()
