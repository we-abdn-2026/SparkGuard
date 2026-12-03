"""Explicit offline execution: no camera reads or continuous sampling worker."""

from fastapi import APIRouter, Request

from src.api.deps import station

router = APIRouter()


@router.post('/api/replay/step')
def replay_step(request: Request):
    s = station(request)
    with s.lock:
        if s.replay is None:
            raise RuntimeError('请先显式建立固定数据集回放')
        s.sample()
        return s.replay_state()
