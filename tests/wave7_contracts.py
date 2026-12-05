"""Reviewed additive HTTP, authorization, OpenAPI and profile contracts for Wave 7."""

WAVE7_ADDITIVE_ROUTES = (
    ("GET", "/api/sessions/{session}/incidents/{event_id}/rca-tools"),
    ("GET", "/api/shift-briefing"),
    ("GET", "/api/sessions/{session}/audit-package"),
)

WAVE7_LAB_ADDITIVE_ROUTES: tuple[tuple[str, str], ...] = ()

# (method, concrete_path, viewer_allowed, operator_allowed, admin_allowed)
WAVE7_ADDITIVE_AUTHORIZATION = (
    ("GET", "/api/sessions/current/incidents/17/rca-tools", True, True, True),
    ("GET", "/api/shift-briefing", True, True, True),
    ("GET", "/api/sessions/current/audit-package", True, True, True),
)

WAVE7_COMPONENT_SCHEMAS: tuple[str, ...] = ()

WAVE7_ROUTER_PATHS = {
    "rca_tools": frozenset({
        "/api/sessions/{session}/incidents/{event_id}/rca-tools",
    }),
    "shift_briefing": frozenset({
        "/api/shift-briefing",
    }),
    "compliance_audit": frozenset({
        "/api/sessions/{session}/audit-package",
    }),
}

WAVE7_PROFILE_ROUTES = {
    "workstation": frozenset(WAVE7_ADDITIVE_ROUTES),
    "edge": frozenset(WAVE7_ADDITIVE_ROUTES),
    "lab": frozenset(),
}
