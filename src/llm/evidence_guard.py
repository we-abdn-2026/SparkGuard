"""Versioned contradiction screening; never rewrite the model answer."""

from typing import Any

from .recipes import get_review_recipe


def evidence_warnings(snapshot: dict[str, Any], analysis: dict[str, Any]) -> list[str]:
    return get_review_recipe().evidence_warnings(snapshot, analysis)


def evidence_warnings_for_recipe(snapshot: dict[str, Any], analysis: dict[str, Any],
                                 recipe_sha256: str) -> list[str]:
    return get_review_recipe(recipe_sha256).evidence_warnings(snapshot, analysis)
