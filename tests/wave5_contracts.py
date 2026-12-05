"""Reviewed additive HTTP, authorization, OpenAPI and profile contracts for Wave 5.

Original pre-Wave-5 fixtures (`tests/compatibility_fixtures.py` and
`tests/fixtures/api_openapi_slice7.json`) stay byte-identical; gates project
registered routes/schemas back by removing ONLY these explicitly declared items
and asserting both the historical projection and the additive delta match 100%.
"""

WAVE5_ADDITIVE_ROUTES = (
    ("POST", "/api/sessions/{session}/incidents/{event_id}/hard-case"),
    ("GET", "/api/regimes"),
    ("POST", "/api/regimes"),
    ("GET", "/api/regimes/{regime_id}"),
    ("POST", "/api/regimes/{regime_id}/versions"),
    ("POST", "/api/regimes/{regime_id}/activate"),
    ("GET", "/api/regime-suggestions"),
    ("GET", "/api/inspection-stream"),
    ("POST", "/api/inspection-stream/configure"),
    ("POST", "/api/inspection-stream/connect"),
    ("POST", "/api/inspection-stream/disconnect"),
    ("POST", "/api/inspection-stream/results"),
    ("GET", "/api/forecasting"),
    ("POST", "/api/forecasting/configure"),
)

WAVE5_LAB_ADDITIVE_ROUTES = (
    ("POST", "/api/lab/forecasting/backtests"),
    ("GET", "/api/lab/forecasting/backtests"),
    ("GET", "/api/lab/forecasting/backtests/{job_id}"),
    ("GET", "/api/lab/forecasting/reports/{report_id}"),
)

# (method, concrete_path, viewer_allowed, operator_allowed, admin_allowed)
WAVE5_ADDITIVE_AUTHORIZATION = (
    ("POST", "/api/sessions/current/incidents/17/hard-case", False, True, True),
    ("GET", "/api/regimes", True, True, True),
    ("POST", "/api/regimes", False, False, True),
    ("GET", "/api/regimes/00000000-0000-0000-0000-000000000001", True, True, True),
    ("POST", "/api/regimes/00000000-0000-0000-0000-000000000001/versions", False, False, True),
    ("POST", "/api/regimes/00000000-0000-0000-0000-000000000001/activate", False, True, True),
    ("GET", "/api/regime-suggestions", True, True, True),
    ("GET", "/api/inspection-stream", True, True, True),
    ("POST", "/api/inspection-stream/configure", False, False, True),
    ("POST", "/api/inspection-stream/connect", False, False, True),
    ("POST", "/api/inspection-stream/disconnect", False, False, True),
    ("POST", "/api/inspection-stream/results", False, False, True),
    ("GET", "/api/forecasting", True, True, True),
    ("POST", "/api/forecasting/configure", False, False, True),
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
    "ActivateRegimeCommand",
    "Alignment",
    "BucketPolicySpec",
    "ClockPolicySpec",
    "ConfigureInspectionStreamCommand",
    "CreateRegimeCommand",
    "CreateRegimeVersionCommand",
    "CurrentBaselineSource",
    "DispositionAction",
    "ExpectedObservationContext",
    "ForecastBacktestCommand",
    "ForecastConfigureCommand",
    "ForecasterSpec",
    "HardCaseEnrollCommand",
    "Producer",
    "PublishedDatasetSource",
    "PushStreamResultCommand",
    "RecoveryEvidenceRef",
    "RecoveryObservation",
    "RegimeMetadata",
    "StreamResultPayload",
    "SyntheticDegradationSpec",
)

WAVE5_ROUTER_PATHS = {
    "hard_cases": frozenset({
        "/api/sessions/{session}/incidents/{event_id}/hard-case",
    }),
    "regimes": frozenset({
        "/api/regimes",
        "/api/regimes/{regime_id}",
        "/api/regimes/{regime_id}/versions",
        "/api/regimes/{regime_id}/activate",
        "/api/regime-suggestions",
    }),
    "inspection_stream": frozenset({
        "/api/inspection-stream",
        "/api/inspection-stream/configure",
        "/api/inspection-stream/connect",
        "/api/inspection-stream/disconnect",
        "/api/inspection-stream/results",
    }),
    "forecasting": frozenset({
        "/api/forecasting",
        "/api/forecasting/configure",
    }),
}

WAVE5_PROFILE_ROUTES = {
    "workstation": frozenset(WAVE5_ADDITIVE_ROUTES),
    "edge": frozenset(WAVE5_ADDITIVE_ROUTES),
    "lab": frozenset(),
}
