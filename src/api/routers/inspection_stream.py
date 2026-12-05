"""HTTP adapters for the bounded live upstream inspection stream (`inspection-live-stream-v1`)."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from src.api.deps import station
from src.inspection.live_stream import (
    ConfigureInspectionStreamCommand,
    MAX_PUSH_BODY_BYTES,
    PushStreamResultCommand,
    StreamConflictError,
    StreamQueueFullError,
)

router = APIRouter()


def _require_stream(s):
    if s.live_stream is None:
        raise RuntimeError("当前运行档案不启用生产实时检测流")
    return s.live_stream


@router.get("/api/inspection-stream")
def get_inspection_stream(request: Request):
    return _require_stream(station(request)).snapshot()


@router.post("/api/inspection-stream/configure")
def configure_inspection_stream(
    command: ConfigureInspectionStreamCommand, request: Request
):
    return station(request).configure_live_stream(command)


@router.post("/api/inspection-stream/connect")
def connect_inspection_stream(request: Request):
    return station(request).connect_live_stream()


@router.post("/api/inspection-stream/disconnect")
def disconnect_inspection_stream(request: Request):
    return station(request).disconnect_live_stream()


@router.post("/api/inspection-stream/results")
async def push_inspection_stream_result(
    command: PushStreamResultCommand, request: Request
):
    raw_body = await request.body()
    if len(raw_body) > MAX_PUSH_BODY_BYTES:
        raise HTTPException(422, "单次实时检测结果请求大小不能超过 64 KiB")
    stream = _require_stream(station(request))
    try:
        return stream.push_result(command)
    except StreamQueueFullError as exc:
        return JSONResponse(
            {"detail": str(exc), "code": "queue_full"},
            status_code=429,
        )
    except StreamConflictError as exc:
        return JSONResponse(
            {"detail": str(exc), "code": exc.code},
            status_code=409,
        )
