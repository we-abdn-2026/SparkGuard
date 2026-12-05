"""Explicit review recipes; persisted identities never fall back to production.

Register future spatial/trend/CBR recipes as new immutable entries, with their
own implementation and component versions. Existing entries are append-only.
The legacy prompt hash identifies wording only; identity() binds the full input
and interpretation contract without changing that historical public hash.
"""

from copy import deepcopy
from dataclasses import dataclass
from functools import partial
import hashlib
import json
from types import MappingProxyType
from typing import Any, Callable

from . import review_v1, review_v2


@dataclass(frozen=True)
class ReviewRecipe:
    id: str
    prompt_sha256: str
    measurement_version: str
    prompt_format_version: str
    analysis_schema_version: str
    parser_version: str
    evidence_guard_version: str
    scoring_policy_version: str
    build_prompt: Callable[[dict, str], str]
    input_measurements: Callable[[dict], dict]
    parse_analysis: Callable[[str], dict]
    evidence_warnings: Callable[[dict, dict], list[str]]
    analysis_schema: Callable[[], dict]

    def identity(self) -> dict[str, Any]:
        components = {
            'identity_version': 1, 'id': self.id,
            'prompt_recipe_sha256': self.prompt_sha256,
            'measurement_version': self.measurement_version,
            'prompt_format_version': self.prompt_format_version,
            'analysis_schema_version': self.analysis_schema_version,
            'parser_version': self.parser_version,
            'evidence_guard_version': self.evidence_guard_version,
            'scoring_policy_version': self.scoring_policy_version,
        }
        encoded = json.dumps(components, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode('utf-8')
        return {**components, 'recipe_sha256': hashlib.sha256(encoded).hexdigest()}


def _v1_recipe(id, prompt_sha256, prompt_format_version):
    return ReviewRecipe(
        id=id, prompt_sha256=prompt_sha256,
        measurement_version='review-measurements-v1',
        prompt_format_version=prompt_format_version,
        analysis_schema_version='review-analysis-v1', parser_version='review-parser-v1',
        evidence_guard_version='review-evidence-v1', scoring_policy_version='review-effects-v1',
        build_prompt=partial(review_v1.build_review_prompt, recipe_sha256=prompt_sha256),
        input_measurements=partial(review_v1.review_input_measurements, recipe_sha256=prompt_sha256),
        parse_analysis=review_v1.ResponseParser.parse_drift_analysis,
        evidence_warnings=review_v1.evidence_warnings,
        analysis_schema=lambda: deepcopy(review_v1.ANALYSIS_SCHEMA),
    )


def _v2_recipe():
    prompt_sha256 = review_v2.prompt_v2_sha256()
    return ReviewRecipe(
        id='spark-spatial-cbr-v2',
        prompt_sha256=prompt_sha256,
        measurement_version='review-measurements-spatial-cbr-v2',
        prompt_format_version='review-spatial-cbr-v2',
        analysis_schema_version='review-analysis-v2',
        parser_version='review-parser-v2',
        evidence_guard_version='review-evidence-v2',
        scoring_policy_version='review-effects-v1',
        build_prompt=review_v2.build_review_prompt,
        input_measurements=review_v2.review_input_measurements,
        parse_analysis=review_v2.ResponseParserV2.parse_drift_analysis,
        evidence_warnings=review_v2.evidence_warnings,
        analysis_schema=lambda: deepcopy(review_v2.ANALYSIS_SCHEMA_V2),
    )


CURRENT_PROMPT_SHA256 = '79fe5afef39506d9dce60dd45b550a084880734f98ac45921f5127574a0ebe0e'
SPATIAL_CBR_V2_PROMPT_SHA256 = review_v2.prompt_v2_sha256()
PRODUCTION_PROMPT_SHA256 = SPATIAL_CBR_V2_PROMPT_SHA256
REVIEW_RECIPES = MappingProxyType({recipe.prompt_sha256: recipe for recipe in (
    _v1_recipe('review-legacy-source-1', review_v1.LEGACY_PROMPT_DIGESTS[0], 'review-legacy-v1'),
    _v1_recipe('review-legacy-source-2', review_v1.LEGACY_PROMPT_DIGESTS[1], 'review-legacy-v1'),
    _v1_recipe('review-concise', '5287ab60d465a1c0deb3ff5bb9df17676d05a40b44a5901119782317914a4ba8',
               'review-concise-v1'),
    _v1_recipe('review-checks', CURRENT_PROMPT_SHA256, 'review-checks-v1'),
    _v2_recipe(),
)})


def get_production_review_recipe() -> ReviewRecipe:
    return REVIEW_RECIPES[PRODUCTION_PROMPT_SHA256]


def get_review_recipe(recipe_sha256: str | None = None) -> ReviewRecipe:
    key = CURRENT_PROMPT_SHA256 if recipe_sha256 is None else recipe_sha256
    try:
        return REVIEW_RECIPES[key]
    except (KeyError, TypeError) as exc:
        raise ValueError('未知复核提示词版本，不能用当前模板替代历史输入') from exc


def review_recipe_identity(recipe_sha256: str | None = None) -> dict[str, Any]:
    """Full, independently hashable identity; prompt_recipe_sha256 stays intact."""
    return get_review_recipe(recipe_sha256).identity()


def resolve_review_recipe(recipe_sha256: str, identity: dict | None = None) -> ReviewRecipe:
    recipe = get_review_recipe(recipe_sha256)
    if identity is not None:
        try:
            # JSON identity comparison preserves types (True is not version 1,
            # and 1.0 is not the integer identity version), unlike dict equality.
            supplied = json.dumps(identity, ensure_ascii=False, sort_keys=True, allow_nan=False)
            expected = json.dumps(recipe.identity(), ensure_ascii=False, sort_keys=True, allow_nan=False)
            if supplied != expected:
                raise ValueError('identity mismatch')
        except (TypeError, ValueError) as exc:
            raise ValueError('未知复核配方摘要、schema／解析／评分政策版本或配方身份不匹配') from exc
    return recipe
