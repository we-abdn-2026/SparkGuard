"""S3 contract dispatch tests. All answers and future recipes are explicit fixtures."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import hashlib
import json
from types import MappingProxyType, SimpleNamespace

import pytest

from compatibility_fixtures import (
    ARCHIVED_STUDY_INPUT, ARCHIVED_STUDY_REPORT, IDENTITIES, OPERATOR_CONTEXT,
    PROMPT_CASES, SNAPSHOTS,
)
from scripts import compare_review_methods as cli
from src.datasets import digest
from src.llm import evidence_guard, prompt_builder, recipes, response_parser, schema
from src import review_study


PROMPTS = (*IDENTITIES['legacy_prompts'], IDENTITIES['concise_prompt'], IDENTITIES['current_prompt'])


def archived_store(tmp_path):
    store = review_study.ReviewStudyStore(tmp_path / 'reports')
    path = store.path(ARCHIVED_STUDY_REPORT['report_sha256']) / 'input.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(ARCHIVED_STUDY_INPUT, ensure_ascii=False), encoding='utf-8')
    return store, path


def pack_for_recipe(prompt_sha256, suite_schema=1, full_identity=False):
    pack = deepcopy(ARCHIVED_STUDY_INPUT['pack'])
    suite = pack['sealed_suite']['suite']
    suite['prompt_recipe_sha256'] = prompt_sha256
    if full_identity:
        suite['review_recipe'] = recipes.review_recipe_identity(prompt_sha256)
    if suite_schema == 2:
        suite.update(schema_version=2, candidates=deepcopy(review_study.RESEARCH_CANDIDATES),
                     inference_settings=deepcopy(review_study.RESEARCH_SETTINGS))
        for row in pack['results']:
            if row['inference']:
                row['inference']['request_settings'] = deepcopy(review_study.RESEARCH_SETTINGS)
    pack['sealed_suite'] = review_study.seal_suite(suite)
    case = suite['cases'][0]
    for row, candidate in zip(pack['results'], suite['candidates']):
        if candidate['model'] is None or row['status'] == 'not_run':
            continue
        row['prompt'] = prompt_builder.build_review_prompt(
            case['snapshot'], case['context'] if candidate['context'] else '', prompt_sha256)
        row['prompt_sha256'] = hashlib.sha256(row['prompt'].encode()).hexdigest()
    return pack


@pytest.mark.parametrize('prompt_sha256', PROMPTS)
def test_full_identity_is_distinct_and_defensively_exposed(prompt_sha256):
    recipe = recipes.get_review_recipe(prompt_sha256)
    identity = recipes.review_recipe_identity(prompt_sha256)
    assert identity['prompt_recipe_sha256'] == prompt_sha256
    components = {k: v for k, v in identity.items() if k != 'recipe_sha256'}
    assert identity['recipe_sha256'] == digest(components)
    assert identity['recipe_sha256'] != prompt_sha256
    identity['parser_version'] = 'future'
    assert recipes.review_recipe_identity(prompt_sha256)['parser_version'] == 'review-parser-v1'
    model_schema = recipe.analysis_schema()
    assert model_schema == schema.ANALYSIS_SCHEMA
    model_schema['properties']['root_cause']['minLength'] = 999
    assert recipe.analysis_schema()['properties']['root_cause']['minLength'] == 6
    with pytest.raises(FrozenInstanceError):
        recipe.parser_version = 'future'
    with pytest.raises(TypeError):
        recipes.REVIEW_RECIPES[prompt_sha256] = recipe


@pytest.mark.parametrize('case', PROMPT_CASES)
def test_historical_formatting_does_not_call_future_public_measurement_helpers(case, monkeypatch):
    monkeypatch.setattr(prompt_builder, 'review_measurements', lambda _: {'未来字段': 999.999999})
    monkeypatch.setattr(prompt_builder, 'review_checks', lambda _: {'未来核对': True})
    monkeypatch.setattr(prompt_builder, 'PROMPT_TEMPLATE', 'Future prompt')
    monkeypatch.setattr(prompt_builder, 'CHECK_GUIDANCE', 'Future checks')
    snapshot = deepcopy(SNAPSHOTS[case['snapshot']]); before = deepcopy(snapshot)
    prompt = prompt_builder.build_review_prompt(snapshot, OPERATOR_CONTEXT, case['recipe']).encode()
    measurements = json.dumps(prompt_builder.review_input_measurements(snapshot, case['recipe']),
                              ensure_ascii=False, allow_nan=False).encode()
    assert (len(prompt), hashlib.sha256(prompt).hexdigest()) == (case['prompt_bytes'], case['prompt_sha256'])
    assert (len(measurements), hashlib.sha256(measurements).hexdigest()) == (
        case['measurements_bytes'], case['measurements_sha256'])
    assert snapshot == before


@pytest.mark.parametrize('prompt_sha256', PROMPTS)
@pytest.mark.parametrize('suite_schema', [1, 2])
@pytest.mark.parametrize('full_identity', [False, True])
def test_four_recipes_two_study_protocols_and_optional_identity_load_without_rewriting(
        tmp_path, prompt_sha256, suite_schema, full_identity):
    pack = pack_for_recipe(prompt_sha256, suite_schema, full_identity)
    before = deepcopy(pack)
    store = review_study.ReviewStudyStore(tmp_path / 'reports')
    report = store.publish(pack)
    stored = store.path(report['report_sha256']) / 'input.json'
    stored_bytes = stored.read_bytes()
    assert review_study.validate_pack(pack) == pack
    assert store.load(report['report_sha256']) == report
    assert review_study.ReviewStudyStore(store.root).load(report['report_sha256']) == report
    cards = store.cards(report['report_sha256'])
    assert all(('数值核对' in card['snapshot']) == (prompt_sha256 == IDENTITIES['current_prompt'])
               for card in cards['cards'])
    assert report['summaries'][-1]['coverage'] == 0  # Original failed/unrun call remains unavailable.
    assert pack == before and stored.read_bytes() == stored_bytes
    assert ('review_recipe' in pack['sealed_suite']['suite']) is full_identity


def test_archived_report_ignores_future_default_parser_guard_schema_and_scoring(tmp_path, monkeypatch):
    store, path = archived_store(tmp_path); before = path.read_bytes()
    future_sha = 'f' * 64
    def future_only(*_):
        raise AssertionError('Historical execution reached the future production implementation')
    future = replace(recipes.get_review_recipe(), id='fixture-future', prompt_sha256=future_sha,
                     measurement_version='fixture-spatial-v2', analysis_schema_version='fixture-analysis-v2',
                     parser_version='fixture-parser-v2', evidence_guard_version='fixture-guard-v2',
                     scoring_policy_version='fixture-score-v2', build_prompt=future_only,
                     input_measurements=future_only, parse_analysis=future_only, evidence_warnings=future_only)
    monkeypatch.setattr(recipes, 'REVIEW_RECIPES', MappingProxyType({**recipes.REVIEW_RECIPES, future_sha: future}))
    monkeypatch.setattr(recipes, 'CURRENT_PROMPT_SHA256', future_sha)
    monkeypatch.setattr(schema, 'ANALYSIS_SCHEMA', {'type': 'null'})
    monkeypatch.setattr(response_parser.ResponseParser, 'parse_drift_analysis', future_only)
    monkeypatch.setattr(evidence_guard, 'evidence_warnings', future_only)
    monkeypatch.setattr(prompt_builder, 'review_measurements', future_only)
    monkeypatch.setattr(review_study, 'Ratings', None)
    monkeypatch.setitem(review_study.POLICY, 'minimum_coverage', 0)
    monkeypatch.setitem(review_study.RUBRIC, 'evidence_faithful', 'Future rubric')
    monkeypatch.setattr(review_study, 'CANDIDATES', [])
    assert store.load(ARCHIVED_STUDY_REPORT['report_sha256']) == ARCHIVED_STUDY_REPORT
    assert store.inputs(ARCHIVED_STUDY_REPORT['report_sha256']) == ARCHIVED_STUDY_INPUT
    assert store.cards(ARCHIVED_STUDY_REPORT['report_sha256'])['cards']
    assert path.read_bytes() == before
    with pytest.raises(AssertionError, match='future production'):
        prompt_builder.build_review_prompt(SNAPSHOTS['external'], '')


@pytest.mark.parametrize('prompt_sha256', PROMPTS)
def test_versioned_parser_and_warning_rules_match_archived_output(prompt_sha256):
    model_rows = [r for r in ARCHIVED_STUDY_REPORT['rows'] if r['raw_response'] and r['status'] == 'ok']
    snapshot = ARCHIVED_STUDY_INPUT['pack']['sealed_suite']['suite']['cases'][0]['snapshot']
    for row in model_rows:
        parsed = response_parser.ResponseParser.parse_for_recipe(row['raw_response'], prompt_sha256)
        assert parsed == row['analysis']
        assert evidence_guard.evidence_warnings_for_recipe(snapshot, parsed, prompt_sha256) == row['measurement_warnings']
        # JSON extraction and all schema constraints are frozen together.
        assert response_parser.ResponseParser.parse_for_recipe('text\n' + row['raw_response'], prompt_sha256) == parsed
        for field, value in [('confidence_score', 101), ('requires_human_review', False),
                             ('root_cause', 'none'), ('verification_steps', []), ('future', 'extra')]:
            with pytest.raises(ValueError, match='Invalid model answer'):
                response_parser.ResponseParser.parse_for_recipe(json.dumps({**parsed, field: value}), prompt_sha256)


@pytest.mark.parametrize('field', [
    'id', 'identity_version', 'recipe_sha256', 'prompt_recipe_sha256', 'measurement_version',
    'prompt_format_version', 'analysis_schema_version', 'parser_version',
    'evidence_guard_version', 'scoring_policy_version',
])
def test_unknown_full_recipe_component_rejected_even_with_resigned_identity(tmp_path, field):
    store, path = archived_store(tmp_path)
    saved = deepcopy(ARCHIVED_STUDY_INPUT); suite = saved['pack']['sealed_suite']['suite']
    identity = recipes.review_recipe_identity(suite['prompt_recipe_sha256'])
    identity[field] = 'unknown-version'
    if field != 'recipe_sha256':
        identity['recipe_sha256'] = digest({k: v for k, v in identity.items() if k != 'recipe_sha256'})
    suite['review_recipe'] = identity
    saved['pack']['sealed_suite']['suite_id'] = digest(suite)
    with pytest.raises(ValueError, match='配方'):
        review_study.seal_suite(suite)
    with pytest.raises(ValueError, match='配方'):
        review_study.evaluate_study(saved['pack'], saved['ratings'])
    path.write_text(json.dumps(saved), encoding='utf-8')
    with pytest.raises(ValueError, match='配方'):
        store.load(ARCHIVED_STUDY_REPORT['report_sha256'])


@pytest.mark.parametrize('mutation', ['prompt', 'suite_schema', 'pack_schema', 'policy', 'null_identity'])
def test_unknown_contract_rejected_for_even_empty_results(tmp_path, mutation):
    store, path = archived_store(tmp_path)
    saved = deepcopy(ARCHIVED_STUDY_INPUT); pack = saved['pack']; suite = pack['sealed_suite']['suite']
    pack['results'] = []  # Unknown identities must not hide behind absent successful model calls.
    if mutation == 'prompt': suite['prompt_recipe_sha256'] = '0' * 64
    if mutation == 'suite_schema': suite['schema_version'] = 99
    if mutation == 'pack_schema': pack['schema_version'] = 99
    if mutation == 'policy': suite['policy']['id'] = 'review-effects-v99'
    if mutation == 'null_identity': suite['review_recipe'] = None
    pack['sealed_suite']['suite_id'] = digest(suite)
    for operation in (review_study.validate_pack, review_study.blind_cards, review_study.evaluate_study):
        with pytest.raises(ValueError): operation(pack)
    path.write_text(json.dumps(saved), encoding='utf-8')
    with pytest.raises(ValueError): store.load(ARCHIVED_STUDY_REPORT['report_sha256'])


@pytest.mark.parametrize('invalid', [None, [], {}, {'sealed_suite': None}])
def test_malformed_dispatch_input_remains_a_validation_error(invalid):
    for operation in (review_study.validate_pack, review_study.blind_cards, review_study.evaluate_study):
        with pytest.raises(ValueError): operation(invalid)


def test_new_registered_recipe_requires_explicit_scoring_dispatch(monkeypatch):
    old = deepcopy(ARCHIVED_STUDY_INPUT['pack'])
    future_sha = 'f' * 64
    future = replace(recipes.get_review_recipe(), id='fixture-future', prompt_sha256=future_sha,
                     scoring_policy_version='fixture-score-v2')
    monkeypatch.setattr(recipes, 'REVIEW_RECIPES', MappingProxyType({**recipes.REVIEW_RECIPES, future_sha: future}))
    pack = deepcopy(old); suite = pack['sealed_suite']['suite']
    suite.update(prompt_recipe_sha256=future_sha, review_recipe=future.identity(),
                 policy={'id': 'fixture-score-v2'})
    with pytest.raises(ValueError, match='评分政策版本'):
        review_study.evaluate_study(pack)
    calls = []
    def fixture_evaluate(pack, ratings):
        calls.append((pack, ratings))
        return {'explicit_fixture_score_v2': True}
    version = SimpleNamespace(POLICY=suite['policy'], evaluate_study=fixture_evaluate)
    monkeypatch.setattr(review_study, '_STUDY_VERSIONS', MappingProxyType({
        **review_study._STUDY_VERSIONS, (1, 'fixture-score-v2'): version}))
    assert review_study.evaluate_study(pack) == {'explicit_fixture_score_v2': True}
    assert calls == [(pack, None)]
    assert review_study.evaluate_study(old, ARCHIVED_STUDY_INPUT['ratings']) == ARCHIVED_STUDY_REPORT


@pytest.mark.parametrize('version', [True, 1.0, '1'])
def test_full_identity_version_preserves_json_types(version):
    identity = recipes.review_recipe_identity()
    identity['identity_version'] = version
    with pytest.raises(ValueError, match='配方身份不匹配'):
        recipes.resolve_review_recipe(IDENTITIES['current_prompt'], identity)


def test_report_and_card_consumers_cannot_mutate_frozen_policy_or_rubric(tmp_path):
    store, _ = archived_store(tmp_path)
    report_id = ARCHIVED_STUDY_REPORT['report_sha256']
    report = store.load(report_id)
    report['policy']['minimum_coverage'] = 0
    report['rubric']['id'] = 'future'
    cards = store.cards(report_id)
    cards['rubric']['id'] = 'future'
    assert store.load(report_id) == ARCHIVED_STUDY_REPORT
    assert store.cards(report_id)['rubric']['id'] == 'review-human-v1'


@pytest.mark.parametrize('operation', [
    lambda: prompt_builder.build_review_prompt(SNAPSHOTS['external'], '', '0' * 64),
    lambda: prompt_builder.review_input_measurements(SNAPSHOTS['external'], '0' * 64),
    lambda: response_parser.ResponseParser.parse_for_recipe('{}', '0' * 64),
    lambda: evidence_guard.evidence_warnings_for_recipe({}, {}, '0' * 64),
])
def test_unknown_prompt_identity_has_no_default_fallback(operation):
    with pytest.raises(ValueError, match='未知复核提示词版本'): operation()


def test_source_manifest_covers_frozen_execution_and_stale_study_cannot_run(tmp_path, monkeypatch):
    sources = cli.source_digests()
    for name in ('src/llm/recipes.py', 'src/llm/review_v1.py', 'src/review_study_v1.py'):
        assert sources[name] == hashlib.sha256((cli.ROOT / name).read_bytes()).hexdigest()
    pack = deepcopy(ARCHIVED_STUDY_INPUT['pack'])
    suite_path = tmp_path / 'suite.json'
    suite_path.write_text(json.dumps(pack['sealed_suite']), encoding='utf-8')
    def unexpected_run(*_):
        raise AssertionError('Stale source study must not run or be re-signed')
    monkeypatch.setattr(cli, 'execute_run', unexpected_run)
    with pytest.raises(ValueError, match='Source changed after suite sealing'):
        cli.run(suite_path, tmp_path / 'new-run', 'http://127.0.0.1:11436')
    assert not (tmp_path / 'new-run').exists()
    assert not suite_path.with_name(suite_path.name + '.consumed.json').exists()
