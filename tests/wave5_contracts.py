"""Reviewed additive HTTP, authorization, OpenAPI and profile contracts for Wave 5.

Original pre-Wave-5 fixtures (`tests/compatibility_fixtures.py` and
`tests/fixtures/api_openapi_slice7.json`) stay byte-identical; gates project
registered routes/schemas back by removing ONLY these explicitly declared items
and asserting both the historical projection and the additive delta match 100%.
"""

WAVE5_ADDITIVE_ROUTES = (
    ("POST", "/api/sessions/{session}/incidents/{event_id}/hard-case"),
)

WAVE5_LAB_ADDITIVE_ROUTES: tuple[tuple[str, str], ...] = ()

# (method, concrete_path, viewer_allowed, operator_allowed, admin_allowed)
WAVE5_ADDITIVE_AUTHORIZATION = (
    ("POST", "/api/sessions/current/incidents/17/hard-case", False, True, True),
)

WAVE5_OPTIONAL_REQUEST_FIELDS = {
    "AssessmentCommand": (
        "product_verdict",
        "drift_verdict",
        "disposition_action",
        "recovery_observation",
    ),
}

WAVE5_COMPONENT_SCHEMAS = (
    "DispositionAction",
    "HardCaseEnrollCommand",
    "RecoveryEvidenceRef",
    "RecoveryObservation",
)

WAVE5_ROUTER_PATHS = {
    "hard_cases": frozenset({
        "/api/sessions/{session}/incidents/{event_id}/hard-case",
    }),
}

WAVE5_PROFILE_ROUTES = {
    "workstation": frozenset(WAVE5_ADDITIVE_ROUTES),
    "edge": frozenset(WAVE5_ADDITIVE_ROUTES),
    "lab": frozenset(),
}
