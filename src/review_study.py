"""Version dispatch and immutable storage for paired review studies."""

from copy import deepcopy
from pathlib import Path
import json
import re
import tempfile
import threading
from types import MappingProxyType

from src.acquisition import write_json
from src.llm.recipes import resolve_review_recipe
from src import review_study_v1 as _v1

# Public historical classes/constants remain available to scripts and API clients.
# Mutable production constants must not alias the sealed evaluator's constants.
TYPES = deepcopy(_v1.TYPES)
POLICY = deepcopy(_v1.POLICY)
CANDIDATES = deepcopy(_v1.CANDIDATES)
RESEARCH_CANDIDATES = deepcopy(_v1.RESEARCH_CANDIDATES)
RUBRIC = deepcopy(_v1.RUBRIC)
MAX_BYTES = deepcopy(_v1.MAX_BYTES)
INFERENCE_SETTINGS = deepcopy(_v1.INFERENCE_SETTINGS)
RESEARCH_SETTINGS = deepcopy(_v1.RESEARCH_SETTINGS)
StrictModel = _v1.StrictModel
Case = _v1.Case
Suite = _v1.Suite
Result = _v1.Result
Rating = _v1.Rating
Ratings = _v1.Ratings
card_id = _v1.card_id

# Add a protocol implementation here when introducing a study schema or scoring
# version. No latest-version fallback is permitted for persisted identities.
_STUDY_VERSIONS = MappingProxyType({
    (1, 'review-effects-v1'): _v1,
    (2, 'review-effects-v1'): _v1,
})


def _study_version(suite):
    if not isinstance(suite, dict) or not {'prompt_recipe_sha256', 'schema_version', 'policy'} <= suite.keys():
        raise ValueError('无效复核题库结构')
    if type(suite['schema_version']) is not int:
        raise ValueError('未知复核研究 schema 版本')
    if 'review_recipe' in suite and not isinstance(suite['review_recipe'], dict):
        raise ValueError('无效复核配方身份')
    recipe = resolve_review_recipe(suite['prompt_recipe_sha256'], suite.get('review_recipe'))
    version = _STUDY_VERSIONS.get((suite['schema_version'], recipe.scoring_policy_version))
    if version is None:
        raise ValueError('未知复核研究 schema 或评分政策版本')
    if suite['policy'] != version.POLICY:
        raise ValueError('未知复核评分政策版本或门槛不匹配，不接受事后放宽')
    return version


def validate_suite(value):
    return _study_version(value).validate_suite(value)


def seal_suite(suite):
    return _study_version(suite).seal_suite(suite)


def load_suite(value):
    if not isinstance(value, dict) or set(value) != {'suite_id', 'suite'}:
        raise ValueError('无效题库封存结构')
    return _study_version(value['suite']).load_suite(value)


def _pack_version(value):
    if (not isinstance(value, dict)
            or set(value) != {'schema_version', 'sealed_suite', 'results', 'observed', 'runtime_scope'}):
        raise ValueError('无效复核实验结构')
    sealed = value['sealed_suite']
    if not isinstance(sealed, dict) or set(sealed) != {'suite_id', 'suite'}:
        raise ValueError('无效题库封存结构')
    return _study_version(sealed['suite'])


def validate_pack(value):
    return _pack_version(value).validate_pack(value)


def blind_cards(pack):
    return _pack_version(pack).blind_cards(pack)


def evaluate_study(pack, ratings=None):
    return _pack_version(pack).evaluate_study(pack, ratings)


def read_json(path):
    path = Path(path).expanduser()
    if path.stat().st_size > MAX_BYTES: raise ValueError('复核实验文件超过 32MiB 上限')
    with path.open('rb') as handle: data = handle.read(MAX_BYTES+1)
    if len(data) > MAX_BYTES: raise ValueError('复核实验文件超过上限')
    return json.loads(data)


class ReviewStudyStore:
    """Immutable imports; annotations create another report version, never mutate prior reports."""
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()

    def path(self, report_id):
        if not re.fullmatch(r'[a-f0-9]{64}', report_id): raise ValueError('无效复核报告标识')
        return self.root / report_id

    def import_study(self, path, ratings_path=None):
        pack = validate_pack(read_json(path)); ratings = read_json(ratings_path) if ratings_path else None
        return self.publish(pack, ratings)

    def publish(self, pack, ratings=None):
        report = evaluate_study(pack, ratings); report_id = report['report_sha256']; destination = self.path(report_id)
        if len(json.dumps({'pack': pack, 'ratings': ratings}, ensure_ascii=False, indent=2, allow_nan=False).encode()) > MAX_BYTES:
            raise ValueError('复核实验与评分合计超过 32MiB 上限')
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            if destination.exists():
                if self.load(report_id) != report: raise ValueError('既有复核报告内容冲突')
                return report
            with tempfile.TemporaryDirectory(prefix='.review-study-', dir=self.root) as temporary:
                staging = Path(temporary) / 'report'; staging.mkdir()
                write_json(staging/'input.json', {'pack': pack, 'ratings': ratings})
                staging.rename(destination)
        return report

    def inputs(self, report_id):
        self.load(report_id)
        return read_json(self.path(report_id)/'input.json')

    def apply_ratings(self, report_id, ratings):
        return self.publish(self.inputs(report_id)['pack'], ratings)

    def cards(self, report_id):
        return blind_cards(self.inputs(report_id)['pack'])

    def load(self, report_id):
        saved = read_json(self.path(report_id)/'input.json')
        report = evaluate_study(saved['pack'], saved['ratings'])
        if report['report_sha256'] != report_id: raise ValueError('复核报告字节已变化')
        return report

    def list(self):
        if not self.root.exists(): return []
        reports = [self.load(p.name) for p in sorted(self.root.iterdir()) if re.fullmatch(r'[a-f0-9]{64}', p.name)]
        return [{k: r[k] for k in ('report_sha256', 'study_id', 'name', 'scope', 'accepted')} for r in reports]
