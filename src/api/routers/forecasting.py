"""Production streaming time-series forecasting, TTD, shift and human override HTTP adapters."""

from fastapi import APIRouter, Query, Request

from src.api.deps import station
from src.forecasting.contracts import ForecastConfigureCommand

router = APIRouter()


@router.get("/api/forecasting")
def forecasting_state(
    request: Request,
    override_since_utc: float | None = Query(default=None, gt=0),
):
    s = station(request)
    return s.forecasting_snapshot(override_since_utc=override_since_utc)


@router.post("/api/forecasting/configure")
def configure_forecasting(command: ForecastConfigureCommand, request: Request):
    return station(request).configure_forecasting(command)
