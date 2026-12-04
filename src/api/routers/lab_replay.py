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
            s._state_epoch += 1
        else:
            s.require_transition_idle()
            if s.replay is None:
                raise RuntimeError('请先显式建立固定数据集回放')
            if s.replay_state()['completed']:
                raise RuntimeError('回放已完成，请重新建立回放')
            if command.action == 'start':
                s.running = True
                s._state_epoch += 1
            else:
                if s.running:
                    raise RuntimeError('请暂停连续回放后再单步推进')
                s.sample()
        return {'running': s.running}


@router.post('/api/replay/step')
def replay_step(request: Request):
    s = station(request)
    with s.lock:
        s.require_transition_idle()
        if s.replay is None:
            raise RuntimeError('请先显式建立固定数据集回放')
        if s.running:
            raise RuntimeError('请暂停连续回放后再单步推进')
        s.sample()
        return s.replay_state()
