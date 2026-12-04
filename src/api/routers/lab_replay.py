"""Offline execution only; the Lab worker never opens a capture device."""

from fastapi import APIRouter, Request
from pydantic import BaseModel
from typing import Literal

from src.api.deps import station

router = APIRouter()


class LabCaptureCommand(BaseModel):
    action: Literal['start', 'pause', 'sample']


@router.post('/api/capture')
def replay_capture(command: LabCaptureCommand, request: Request):
    s = station(request)
    with s.lock:
        if command.action == 'pause':
            s.running = False
        else:
            if s.replay is None:
                raise RuntimeError('请先显式建立固定数据集回放')
            if s.replay_state()['completed']:
                raise RuntimeError('回放已完成，请重新建立回放')
            if command.action == 'start':
                s.running = True
            else:
                if s.running:
                    raise RuntimeError('请暂停连续回放后再单步推进')
                s.sample()
        return {'running': s.running}


@router.post('/api/replay/step')
def replay_step(request: Request):
    s = station(request)
    with s.lock:
        if s.replay is None:
            raise RuntimeError('请先显式建立固定数据集回放')
        if s.running:
            raise RuntimeError('请暂停连续回放后再单步推进')
        s.sample()
        return s.replay_state()
