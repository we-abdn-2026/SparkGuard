"""Pre-refactor compatibility gates; expected identities are frozen literals.

Do not fix failures by re-signing fixtures from the current implementation.
Later slices must preserve the old path or introduce explicit version dispatch.
"""

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

import pytest
from pydantic import ValidationError

from compatibility_fixtures import (
    API_AUTHORIZATION, API_ROUTES, ARCHIVED_STUDY_INPUT, ARCHIVED_STUDY_REPORT,
    IDENTITIES, OLD_REPLAY, OLD_REPLAY_REPORT, OPERATOR_CONTEXT, PROMPT_CASES,
    SNAPSHOTS, SOURCE_SHA256, VISUAL_RECIPES, VISUAL_RECIPE_SHA256,
    VERSIONED_ORCHESTRATION_FILES, V2_MEASUREMENT_IDENTITY, FROZEN_EVALUATION_SOURCE_SHA256,
)
from wave5_contracts import (
    WAVE5_ADDITIVE_AUTHORIZATION,
    WAVE5_ADDITIVE_ROUTES,
    WAVE5_LAB_ADDITIVE_ROUTES,
)
from wave6_contracts import (
    WAVE6_ADDITIVE_AUTHORIZATION,
    WAVE6_ADDITIVE_ROUTES,
    WAVE6_LAB_ADDITIVE_ROUTES,
)
from wave7_contracts import (
    WAVE7_ADDITIVE_AUTHORIZATION,
    WAVE7_ADDITIVE_ROUTES,
    WAVE7_LAB_ADDITIVE_ROUTES,
)
from src.api.app import create_app
from src.api.service import Workstation
from src.monitoring.measurement_identity import LEGACY_MEASUREMENT_SOURCE_SHA256, measurement_identity
from src.datasets import digest
from src.evaluation import compare_replays, evaluate_replay
from src.inspection.release_deployment import DeploymentRecipe, deployment_digest
from src.inspection.vision_model import Recipe, method_digest
from src.llm import prompt_builder
from src.remote_access import RemoteAccess
from src.remote_identity import permitted
from src.review_study import ReviewStudyStore, load_suite, validate_pack

ROOT = Path(__file__).resolve().parents[1]


def test_pre_refactor_identity_manifest():
    assert LEGACY_MEASUREMENT_SOURCE_SHA256 == IDENTITIES['measurement']
    assert measurement_identity() == V2_MEASUREMENT_IDENTITY
    assert method_digest() == IDENTITIES['visual_method']
    assert deployment_digest() == IDENTITIES['deployment']
    assert prompt_builder.LEGACY_PROMPT_DIGESTS == IDENTITIES['legacy_prompts']
    assert hashlib.sha256(prompt_builder.PROMPT_TEMPLATE.encode('utf-8')).hexdigest() == IDENTITIES['concise_prompt']
    assert prompt_builder.prompt_recipe_sha256() == IDENTITIES['current_prompt']


@pytest.mark.parametrize('name,expected', [
    (name, value) for name, value in SOURCE_SHA256.items() if name not in VERSIONED_ORCHESTRATION_FILES
] + list(FROZEN_EVALUATION_SOURCE_SHA256.items()))
def test_pre_refactor_source_manifest(name, expected):
    # Hash actual source only. The expected digest is a captured literal, never
    # recomputed from METHOD_FILES, a facade or the current checkout.
    assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected


@pytest.mark.parametrize('case', PROMPT_CASES,
                         ids=lambda c: c['snapshot'] + '-' + c['recipe'][:12])
def test_frozen_prompt_and_measurement_bytes(case):
    snapshot = deepcopy(SNAPSHOTS[case['snapshot']])
    before = deepcopy(snapshot)
    prompt = prompt_builder.build_review_prompt(snapshot, OPERATOR_CONTEXT, case['recipe']).encode('utf-8')
    measurements = json.dumps(
        prompt_builder.review_input_measurements(snapshot, case['recipe']),
        ensure_ascii=False, allow_nan=False,
    ).encode('utf-8')
    assert (len(prompt), hashlib.sha256(prompt).hexdigest()) == (case['prompt_bytes'], case['prompt_sha256'])
    assert (len(measurements), hashlib.sha256(measurements).hexdigest()) == (
        case['measurements_bytes'], case['measurements_sha256'])
    assert b'SECRET_LABEL' not in prompt and b'SECRET_RULE' not in prompt
    assert snapshot == before
    if case['recipe'] == IDENTITIES['current_prompt']:
        assert prompt_builder.build_review_prompt(snapshot, OPERATOR_CONTEXT).encode('utf-8') == prompt
        assert prompt_builder.review_input_measurements(snapshot) == json.loads(measurements)


@pytest.mark.parametrize('builder', [prompt_builder.build_review_prompt, prompt_builder.review_input_measurements])
def test_unknown_prompt_version_never_substitutes_current(builder):
    args = (SNAPSHOTS['external'], OPERATOR_CONTEXT) if builder is prompt_builder.build_review_prompt else (SNAPSHOTS['external'],)
    with pytest.raises(ValueError, match='未知复核提示词版本'):
        builder(*args, recipe_sha256='0' * 64)


def write_archived_input(tmp_path):
    # Recreate the already sealed directory directly, without publish/seal/build
    # calls that could silently manufacture a new identity before loading it.
    store = ReviewStudyStore(tmp_path / 'reports')
    path = store.path(ARCHIVED_STUDY_REPORT['report_sha256']) / 'input.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(ARCHIVED_STUDY_INPUT, ensure_ascii=False), encoding='utf-8')
    return store, path


def test_archived_study_loads_without_resigning(tmp_path):
    store, path = write_archived_input(tmp_path)
    before = path.read_bytes()
    expected = ARCHIVED_STUDY_REPORT
    assert load_suite(deepcopy(ARCHIVED_STUDY_INPUT['pack']['sealed_suite'])) == ARCHIVED_STUDY_INPUT['pack']['sealed_suite']
    assert validate_pack(deepcopy(ARCHIVED_STUDY_INPUT['pack'])) == ARCHIVED_STUDY_INPUT['pack']
    assert store.load(expected['report_sha256']) == expected
    assert ReviewStudyStore(store.root).load(expected['report_sha256']) == expected
    assert path.read_bytes() == before
    assert not expected['accepted']
    assert expected['summaries'][-1]['coverage'] == 0  # Failure remains unavailable.


@pytest.mark.parametrize('mutation', ['suite', 'prompt', 'answer', 'score', 'directory'])
def test_archived_study_tampering_is_not_resigned(tmp_path, mutation):
    store, path = write_archived_input(tmp_path)
    saved = deepcopy(ARCHIVED_STUDY_INPUT)
    pack = saved['pack']
    if mutation == 'suite':
        pack['sealed_suite']['suite']['cases'][0]['context'] += ' changed'
    elif mutation == 'prompt':
        pack['results'][1]['prompt'] += ' changed'
    elif mutation == 'answer':
        pack['results'][1]['raw_response'] = '{}'
    elif mutation == 'score':
        pack['results'][1]['elapsed_ms'] += 1
    else:
        moved = store.path('0' * 64)
        path.parent.rename(moved)
        with pytest.raises(ValueError, match='复核报告字节已变化'):
            store.load('0' * 64)
        return
    path.write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(ValueError):
        store.load(ARCHIVED_STUDY_REPORT['report_sha256'])


@pytest.mark.parametrize('model,recipe,expected', list(zip(
    (Recipe, DeploymentRecipe), VISUAL_RECIPES, VISUAL_RECIPE_SHA256)), ids=['v1', 'v2'])
def test_frozen_visual_recipe_structure(model, recipe, expected):
    # Structural compatibility only: no fake weight loading or inference.
    assert model.model_validate_json(json.dumps(recipe)).model_dump() == recipe
    assert digest(recipe) == expected
    for field, value in [('schema_version', 3), ('method', 'unknown'), ('mode', 'unknown'),
                         ('decision_threshold', -1.), ('method_sha256', 'bad'), ('unrecognized', True)]:
        with pytest.raises(ValidationError):
            model.model_validate({**recipe, field: value})


def test_old_replay_identities_export_and_comparison(tmp_path, monkeypatch):
    old = deepcopy(OLD_REPLAY)
    assert old['config']['measurement_source_sha256'] == IDENTITIES['measurement']
    assert digest(old['config']) == old['replay']['fingerprint']
    measured = {k: v for k, v in old['results'][0].items()
                if k not in ('measurement_sha256', 'sample', 'vision_ms')}
    assert digest(measured) == old['results'][0]['measurement_sha256']
    assert digest([r['measurement_sha256'] for r in old['results']]) == old['results_sha256']
    station = Workstation(tmp_path / 'replay.db')
    try:
        monkeypatch.setattr(station.datasets, 'load', lambda _: deepcopy(old['dataset']))
        store = station.monitor.store
        store.append(old['session'], 'baseline', 1., {'replay': {
            'config': old['config'], 'fingerprint': old['replay']['fingerprint']}})
        store.append(old['session'], 'frame', 2., {
            **measured, 'sample': old['results'][0]['sample'], 'vision_ms': 1.25,
            'detection': {**measured['detection'], 'timestamp': 999.}})
        assert station.export_replay(old['session']) == old
    finally:
        station.close()
    assert evaluate_replay(old) == OLD_REPLAY_REPORT
    other = deepcopy(old)
    other['session'] = 'another-session'
    comparison = compare_replays(old, other)
    assert comparison['comparable'] and comparison['paired'] == 1
    assert not comparison['binary_enabled']  # Old proxy is not external truth.
    other['config']['measurement_source_sha256'] = '0' * 64
    assert not compare_replays(old, other)['comparable']
    other['config'].pop('measurement_source_sha256')
    assert not compare_replays(old, other)['comparable']


@pytest.mark.parametrize('remote_accounts', [None, False, True], ids=['local', 'remote-key', 'remote-accounts'])
def test_api_route_inventory(tmp_path, monkeypatch, remote_accounts):
    monkeypatch.setattr(RemoteAccess, 'from_environment', classmethod(lambda cls: None))
    remote = None if remote_accounts is None else RemoteAccess(
        's' * 48, 'http://testserver', 'fixture', tmp_path / 'accounts.db' if remote_accounts else None)
    app = create_app(tmp_path / 'unused.db', serve_frontend=False, remote=remote)
    expected = list(API_ROUTES) + list(WAVE5_ADDITIVE_ROUTES) + list(WAVE6_ADDITIVE_ROUTES) + list(WAVE7_ADDITIVE_ROUTES)
    if remote_accounts is not None:
        expected += [('POST', '/api/access/login'), ('POST', '/api/access/logout')]
    if remote_accounts:
        expected += [('GET', '/api/access/users'), ('POST', '/api/access/users'), ('GET', '/api/access/audit')]
    actual = [(method, route.path) for route in app.routes if route.path.startswith('/api/') and not route.path.startswith('/api/lab/')
              for method in route.methods]
    assert Counter(actual) == Counter(expected)  # Also catches duplicate registrations.
    assert not hasattr(app.state, 'station')  # Inventory never starts acquisition.


@pytest.mark.parametrize(
    'method,path,viewer,operator,admin',
    list(API_AUTHORIZATION) + list(WAVE5_ADDITIVE_AUTHORIZATION) + list(WAVE6_ADDITIVE_AUTHORIZATION) + list(WAVE7_ADDITIVE_AUTHORIZATION),
)
@pytest.mark.parametrize('prefix', ['', '/stations/fixture'])
def test_route_role_authorization_matrix(method, path, viewer, operator, admin, prefix):
    for role, expected in [('viewer', viewer), ('operator', operator), ('admin', admin)]:
        assert permitted(role, method, prefix + path) is expected, (role, method, prefix + path)


@pytest.mark.parametrize('method,path,expected', [
    ('POST', '/api/access/login', (True, True, True)),
    ('POST', '/api/access/logout', (True, True, True)),
    ('GET', '/api/access/users', (False, False, True)),
    ('POST', '/api/access/users', (False, False, True)),
    ('HEAD', '/api/access/audit', (False, False, True)),
    ('OPTIONS', '/api/fleet/registry', (False, False, True)),
    ('GET', '/api/fleet/jobs/one', (False, False, True)),
    ('GET', '/api/fleet/assets/one', (False, False, True)),
    ('GET', '/api/fleet/canary', (False, False, True)),
    ('POST', '/api/fleet/canary', (False, False, True)),
    ('GET', '/api/fleet/diagnostics', (True, True, True)),
    ('POST', '/api/fleet/registry', (False, False, True)),
    ('HEAD', '/api/state', (True, True, True)),
    ('OPTIONS', '/api/state', (True, True, True)),
    ('POST', '/api/sessions/one/incidents/not-a-number/review', (False, False, True)),
    ('POST', '/api/sessions/one/incidents/17/review/extra', (False, False, True)),
    ('POST', '/api/line-control/stop/extra', (False, False, True)),
    ('PATCH', '/api/acquisition/batches/one/samples/two/extra', (False, False, True)),
    ('PUT', '/api/future-write', (False, False, True)),
])
def test_authorization_special_boundaries(method, path, expected):
    assert tuple(permitted(role, method, path) for role in ('viewer', 'operator', 'admin')) == expected


def test_authorization_matrix_covers_every_registered_route():
    assert len(API_AUTHORIZATION) == len(API_ROUTES)
    for (method, template), (actual_method, path, *_) in zip(API_ROUTES, API_AUTHORIZATION):
        assert method == actual_method
        pattern = re.sub(r'\\\{[^}]+\\\}', '[^/]+', re.escape(template))
        assert re.fullmatch(pattern, path), (template, path)
    assert len(WAVE5_ADDITIVE_AUTHORIZATION) == len(WAVE5_ADDITIVE_ROUTES)
    for (method, template), (actual_method, path, *_) in zip(
        WAVE5_ADDITIVE_ROUTES, WAVE5_ADDITIVE_AUTHORIZATION
    ):
        assert method == actual_method
        pattern = re.sub(r'\\\{[^}]+\\\}', '[^/]+', re.escape(template))
        assert re.fullmatch(pattern, path), (template, path)


    assert len(WAVE6_ADDITIVE_AUTHORIZATION) == len(WAVE6_ADDITIVE_ROUTES)
    for (method, template), (actual_method, path, *_) in zip(
        WAVE6_ADDITIVE_ROUTES, WAVE6_ADDITIVE_AUTHORIZATION
    ):
        assert method == actual_method
        pattern = re.sub(r'\\\{[^}]+\\\}', '[^/]+', re.escape(template))
        assert re.fullmatch(pattern, path), (template, path)
    assert len(WAVE7_ADDITIVE_AUTHORIZATION) == len(WAVE7_ADDITIVE_ROUTES)
    for (method, template), (actual_method, path, *_) in zip(
        WAVE7_ADDITIVE_ROUTES, WAVE7_ADDITIVE_AUTHORIZATION
    ):
        assert method == actual_method
        pattern = re.sub(r'\\\{[^}]+\\\}', '[^/]+', re.escape(template))
        assert re.fullmatch(pattern, path), (template, path)


@pytest.mark.parametrize('prefix', ['', '/stations/fixture'])
@pytest.mark.parametrize('role', ['viewer', 'operator', 'admin'])
def test_lab_routes_are_admin_only(tmp_path, prefix, role):
    app = create_app(tmp_path / 'unused.db', False)
    lab = [(method, r.path) for r in app.routes if r.path.startswith('/api/lab/') for method in r.methods]
    assert len(lab) == 33 + len(WAVE5_LAB_ADDITIVE_ROUTES) + len(WAVE6_LAB_ADDITIVE_ROUTES) + len(WAVE7_LAB_ADDITIVE_ROUTES)
    for method, path in lab:
        assert permitted(role, method, prefix + path) is (role == 'admin')
    for method in ('GET', 'HEAD', 'OPTIONS', 'POST', 'PATCH', 'DELETE'):
        assert permitted(role, method, prefix + '/api/lab/unknown') is (role == 'admin')
