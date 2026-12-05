"""Production multi-regime / recipe registration, immutable versions and safe activation."""

from fastapi import APIRouter, HTTPException, Query, Request

from src.api.deps import control_actor, station
from src.regimes import (
    ActivateRegimeCommand,
    CreateRegimeCommand,
    CreateRegimeVersionCommand,
    RegimeNotFoundError,
)

router = APIRouter()


def _require_regimes(s):
    if s.regimes is None:
        raise RuntimeError("当前运行档案不提供生产工况管理")
    return s.regimes


@router.get("/api/regimes")
def list_regimes(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    s = station(request)
    return _require_regimes(s).list_regimes(s, limit=limit, offset=offset)


@router.post("/api/regimes", status_code=201)
def create_regime(command: CreateRegimeCommand, request: Request):
    s = station(request)
    return _require_regimes(s).create_regime(s, command, control_actor(request))


@router.get("/api/regimes/{regime_id}")
def get_regime(
    regime_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    s = station(request)
    try:
        return _require_regimes(s).get_regime(
            s, regime_id, limit=limit, offset=offset
        )
    except RegimeNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/regimes/{regime_id}/versions")
def create_regime_version(
    regime_id: str, command: CreateRegimeVersionCommand, request: Request
):
    s = station(request)
    try:
        return _require_regimes(s).create_version(
            s, regime_id, command, control_actor(request)
        )
    except RegimeNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/regimes/{regime_id}/activate")
def activate_regime(
    regime_id: str, command: ActivateRegimeCommand, request: Request
):
    s = station(request)
    try:
        return _require_regimes(s).activate_regime(
            s, regime_id, command, control_actor(request)
        )
    except RegimeNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/api/regime-suggestions")
def regime_suggestions(request: Request):
    s = station(request)
    return _require_regimes(s).suggest_regimes(s)
