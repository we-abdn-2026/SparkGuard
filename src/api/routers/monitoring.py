"""Core runtime and monitoring HTTP adapters; workstation locking stays unchanged."""

import os
import secrets
import signal
import threading
from typing import Literal

import cv2
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from src.api.deps import path_access, remote_config, station, station_id
from src.api.profiles import access_metadata
from src.protocol import PRODUCT_VERSION, PROTOCOL_VERSION
from src.workflow import operating_workflow


class CaptureCommand(BaseModel):
    action: Literal["sample", "start", "pause", "bookmark"]


class ScenarioCommand(BaseModel):
    scenario: Literal["none", "focus_change", "light_fade", "position_shift", "camera_dirty",
                      "angle_change", "ambient_change", "product_defect"]
    intensity: float = Field(default=0.8, ge=0, le=1)


class SourceCommand(BaseModel):
    mode: Literal["synthetic", "camera", "video"]
    device: int = Field(default=0, ge=0, le=16)
    video: str = Field(default="", max_length=4096)


router = APIRouter()


@router.get("/api/health")
def health(request: Request):
    return {"status": "ok", "version": PRODUCT_VERSION, "protocol": PROTOCOL_VERSION, "instance": os.environ.get('SPARK_APP_INSTANCE'),
            'station_id': station_id(request), 'profile': request.app.state.profile}


@router.post('/api/runtime/shutdown')
def shutdown_owned_runtime(request: Request):
    token = os.environ.get('SPARK_APP_TOKEN', '')
    if not token or request.headers.get('origin') or not secrets.compare_digest(
            request.headers.get('x-spark-controller-token', '') if remote_config(request) else request.headers.get('authorization', ''),
            token if remote_config(request) else 'Bearer '+token):
        raise HTTPException(403, '此操作只允许创建工作台的本机控制器执行。')
    # Python delivers the signal to the main thread on Windows too; lifespan
    # closes the owned model and evidence before uvicorn exits.
    timer = threading.Timer(.2, lambda: signal.raise_signal(signal.SIGTERM))
    timer.daemon = True; timer.start()
    return {'status': 'stopping'}


@router.get("/api/state")
def state(request: Request, history_token: str | None = Query(default=None, max_length=200)):
    s = station(request)
    remote = remote_config(request)
    actor = remote.actor(request) if remote else {'role': 'admin'}
    metadata = access_metadata(request, actor['role'] if actor else None)
    return {**s.state(history_token), **metadata, 'station': {
        'id': station_id(request),
        'name': os.environ.get('SPARK_STATION_NAME', '视觉质检工位')}}


@router.post("/api/capture")
def capture(command: CaptureCommand, request: Request):
    s = station(request)
    with s.lock:
        if command.action == "pause":
            s.running = False
            s._state_epoch += 1
        else:
            s.require_transition_idle()
            if command.action in ("start", "sample"):
                s.require_preview_idle()
            if s.monitor.baseline is None:
                raise RuntimeError("请先采集正常基线")
            if command.action in ("start", "sample") and s.replay_state() and s.replay_state()["completed"]:
                raise RuntimeError("回放已完成，请在样本管理中重新建立回放")
            if command.action == "start":
                s.clear_preview()
                s.running = True
                s._state_epoch += 1
            elif command.action == "sample":
                if s.running:
                    raise RuntimeError("请暂停连续监测后再单帧采样")
                s.sample()
            else:
                incident_id = s.monitor.capture_incident()
                s._state_epoch += 1
                return {"id": incident_id}
        return {"running": s.running}


@router.post("/api/scenario")
def scenario(command: ScenarioCommand, request: Request):
    s = station(request)
    with s.lock:
        s.require_transition_idle()
        if s.monitor.vision is not None or s.monitor.inspection_source.get("kind") == "external_live_stream":
            raise RuntimeError('实时视觉或外部实时检测流模式不允许叠加演示扰动；请使用显式标记的视频输入')
        if s.replay is not None:
            raise RuntimeError("固定回放不允许叠加软件扰动；请切换采集源后操作")
        s.scenario, s.intensity = command.scenario, command.intensity
        s._state_epoch += 1
    return {"ok": True}


@router.post("/api/source")
def source(command: SourceCommand, request: Request):
    s = station(request)
    path = path_access(request).checked(command.video) if command.video else None
    if command.mode == "video" and (path is None or not path.is_file()):
        raise ValueError("请选择存在的本地视频文件")
    s.open_source(command.mode, command.device, path)
    return {"ok": True}


@router.get('/api/workflow')
def workflow(request: Request):
    return operating_workflow(station(request))


@router.get("/api/images/{kind}")
def image(kind: Literal["current", "baseline"], request: Request):
    s = station(request)
    with s.lock:
        frame = s.monitor.last_frame if kind == "current" else s.monitor.baseline_frame
        if frame is None:
            raise HTTPException(404, "暂无图像")
        ok, encoded = cv2.imencode(".png", frame)
        if not ok:
            raise RuntimeError("Unable to encode frame")
        return Response(encoded.tobytes(), media_type="image/png")
