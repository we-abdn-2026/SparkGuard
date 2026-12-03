"""Production review input and explicit dispatch for sealed historical recipes."""

from typing import Any

from . import review_v1
from .recipes import CURRENT_PROMPT_SHA256, get_review_recipe

LEGACY_PROMPT_DIGESTS = review_v1.LEGACY_PROMPT_DIGESTS
PROMPT_TEMPLATE = review_v1.PROMPT_TEMPLATE
CHECK_GUIDANCE = review_v1.CHECK_GUIDANCE


def prompt_recipe_sha256() -> str:
    # Historical wording identity, deliberately not the new complete recipe hash.
    return CURRENT_PROMPT_SHA256


def review_measurements(snapshot: dict[str, Any]) -> dict[str, Any]:
    return review_v1.review_measurements(snapshot)


def review_checks(snapshot: dict[str, Any]) -> dict[str, Any]:
    return review_v1.review_checks(snapshot)


def _build_legacy_prompt(snapshot: dict[str, Any], context: str) -> str:
    return get_review_recipe(LEGACY_PROMPT_DIGESTS[0]).build_prompt(snapshot, context)


def build_review_prompt(snapshot: dict[str, Any], context: str,
                        recipe_sha256: str | None = None) -> str:
    return get_review_recipe(recipe_sha256).build_prompt(snapshot, context)


def review_input_measurements(snapshot: dict[str, Any], recipe_sha256: str | None = None) -> dict[str, Any]:
    return get_review_recipe(recipe_sha256).input_measurements(snapshot)
