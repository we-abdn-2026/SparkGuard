"""Lab-only leak-free rolling-origin forecasting backtest HTTP adapters."""

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.api.deps import station
from src.forecasting.contracts import ForecastBacktestCommand

router = APIRouter()


@router.post("/api/forecasting/backtests", status_code=202)
def create_forecast_backtest(command: ForecastBacktestCommand, request: Request):
    s = station(request)
    if s.forecast_backtests is None:
        raise RuntimeError("当前实例未启用 Lab 时序回测")
    created = s.forecast_backtests.submit(command)
    return JSONResponse(created, status_code=202)


@router.get("/api/forecasting/backtests")
def list_forecast_backtests(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
):
    s = station(request)
    if s.forecast_backtests is None:
        raise RuntimeError("当前实例未启用 Lab 时序回测")
    return s.forecast_backtests.list_jobs(limit=limit)


@router.get("/api/forecasting/backtests/{job_id}")
def get_forecast_backtest(
    job_id: str,
    request: Request,
):
    if not (1 <= len(job_id) <= 64 and all(c in "0123456789abcdef" for c in job_id)):
        raise HTTPException(status_code=422, detail="Invalid backtest job_id")
    s = station(request)
    if s.forecast_backtests is None:
        raise RuntimeError("当前实例未启用 Lab 时序回测")
    try:
        return s.forecast_backtests.get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="回测任务不存在") from exc


@router.get("/api/forecasting/reports/{report_id}")
def get_forecast_report(
    report_id: str,
    request: Request,
):
    if not (len(report_id) == 64 and all(c in "0123456789abcdef" for c in report_id)):
        raise HTTPException(status_code=422, detail="Invalid forecast report_id")
    s = station(request)
    if s.forecast_backtests is None:
        raise RuntimeError("当前实例未启用 Lab 时序回测")
    return s.forecast_backtests.get_report(report_id)
