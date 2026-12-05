"""Stateless domain router catalog and profile-scoped route registration."""

from typing import Any

from fastapi import FastAPI

from src.api.profiles import lab_route_available, route_available
from src.api.routers import (
    acquisition,
    baseline,
    compliance_audit,
    datasets_eval,
    fault_cases,
    forecast_backtests,
    forecasting,
    hard_cases,
    inspection_stream,
    lab_replay,
    line_control,
    llm,
    maintenance,
    monitoring,
    rca_tools,
    regimes,
    review,
    shift_briefing,
    vision,
    vision_adaptation,
)

DOMAIN_ROUTERS = (
    monitoring,
    baseline,
    line_control,
    llm,
    vision,
    maintenance,
    acquisition,
    datasets_eval,
    review,
    hard_cases,
    fault_cases,
    vision_adaptation,
    rca_tools,
    shift_briefing,
    compliance_audit,
    regimes,
    inspection_stream,
    forecasting,
    forecast_backtests,
    lab_replay,
)


def capability_inventory() -> list[tuple[str, Any]]:
    return [
        (module.__name__.rsplit(".", 1)[-1], route)
        for module in DOMAIN_ROUTERS
        for route in module.router.routes
    ]


def _route_options(route: Any) -> dict[str, Any]:
    options: dict[str, Any] = {}
    if route.status_code is not None:
        options["status_code"] = route.status_code
    if route.response_model is not None:
        options["response_model"] = route.response_model
    if route.responses:
        options["responses"] = dict(route.responses)
    return options


def register_domain_routes(app: FastAPI, profile: str) -> None:
    app.state.capability_routes = []
    for name, route in capability_inventory():
        app.state.capability_routes.append((name, route))
        options = _route_options(route)
        methods = {
            method
            for method in route.methods
            if route_available(profile, name, method, route.path)
        }
        if methods:
            app.add_api_route(
                route.path,
                route.endpoint,
                methods=methods,
                name=route.name,
                **options,
            )
        lab_methods = {
            method
            for method in route.methods
            if lab_route_available(name, method, route.path)
        }
        if lab_methods:
            app.add_api_route(
                "/api/lab/" + route.path.removeprefix("/api/"),
                route.endpoint,
                methods=lab_methods,
                name="lab_" + route.name,
                **options,
            )
