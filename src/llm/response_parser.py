"""Versioned answer parsing; unknown contracts are never parsed as current."""

import json
from typing import Any

from .recipes import get_review_recipe
from .review_v1 import ResponseParser as FrozenParser


class ResponseParser:
    @staticmethod
    def parse_json_response(response: str) -> dict[str, Any] | None:
        return FrozenParser.parse_json_response(response)

    @staticmethod
    def parse_drift_analysis(response: str) -> dict[str, Any]:
        return get_review_recipe().parse_analysis(response)

    @staticmethod
    def parse_for_recipe(response: str, recipe_sha256: str) -> dict[str, Any]:
        return get_review_recipe(recipe_sha256).parse_analysis(response)

    @staticmethod
    def validate_response(parsed: dict[str, Any]) -> tuple[bool, str]:
        try:
            ResponseParser.parse_drift_analysis(json.dumps(parsed, allow_nan=False))
            return True, 'Valid'
        except (TypeError, ValueError) as exc:
            return False, str(exc)
