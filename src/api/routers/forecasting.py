"""Production streaming time-series forecasting, TTD, shift and human override HTTP adapters."""

from fastapi import APIRouter, Request

from src.api.deps import station
from src.forecasting.contracts import ForecastConfigureCommand

router = APIRouter()


@router.get("/api/forecasting")
def forecasting_state(request: Request):
    s = station(request)
    return s.forecasting_snapshot()


@router.post("/api/forecasting/configure")
def configure_forecasting(command: ForecastConfigureCommand, request: Request):
    return station(request).configure_forecasting(command)
