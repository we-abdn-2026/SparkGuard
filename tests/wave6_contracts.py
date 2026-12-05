"""Reviewed additive HTTP, authorization, OpenAPI and profile contracts for Wave 6."""

WAVE6_ADDITIVE_ROUTES = (
    ("POST", "/api/sessions/{session}/incidents/{event_id}/fault-case"),
    ("GET", "/api/fault-cases"),
    ("POST", "/api/vision/models/{model_id}/adapt-preview"),
    ("POST", "/api/vision/models/{model_id}/adapt-apply"),
    ("POST", "/api/vision/models/{model_id}/rollback"),
)

WAVE6_LAB_ADDITIVE_ROUTES: tuple[tuple[str, str], ...] = ()

# (method, concrete_path, viewer_allowed, operator_allowed, admin_allowed)
WAVE6_ADDITIVE_AUTHORIZATION = (
    ("POST", "/api/sessions/current/incidents/17/fault-case", False, True, True),
    ("GET", "/api/fault-cases", True, True, True),
    ("POST", "/api/vision/models/" + "a" * 64 + "/adapt-preview", False, False, True),
    ("POST", "/api/vision/models/" + "a" * 64 + "/adapt-apply", False, False, True),
    ("POST", "/api/vision/models/" + "a" * 64 + "/rollback", False, False, True),
)

WAVE6_COMPONENT_SCHEMAS = (
    "FaultCasePublishCommand",
    "VisionAdaptPreviewCommand",
    "VisionAdaptApplyCommand",
    "VisionRollbackCommand",
)

WAVE6_ROUTER_PATHS = {
    "fault_cases": frozenset({
        "/api/sessions/{session}/incidents/{event_id}/fault-case",
        "/api/fault-cases",
    }),
    "vision_adaptation": frozenset({
        "/api/vision/models/{model_id}/adapt-preview",
        "/api/vision/models/{model_id}/adapt-apply",
        "/api/vision/models/{model_id}/rollback",
    }),
}

WAVE6_PROFILE_ROUTES = {
    "workstation": frozenset(WAVE6_ADDITIVE_ROUTES),
    "edge": frozenset(WAVE6_ADDITIVE_ROUTES),
    "lab": frozenset(),
}
