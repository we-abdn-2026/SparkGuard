"""Replay measurement identity, frozen evidence and orchestration isolation."""

from copy import deepcopy
import hashlib
from pathlib import Path
import shutil

import pytest

from compatibility_fixtures import OLD_REPLAY, OLD_REPLAY_REPORT, V2_MEASUREMENT_IDENTITY
from scripts import build_submission
from scripts.create_demo_dataset import create_demo
from scripts.create_demo_results import create_results
from src import evaluation_v1
from src.api.service import Workstation
from src.datasets import digest
from src.evaluation import compare_replays, evaluate_replay
from src.monitoring.measurement_identity import (
    LEGACY_MEASUREMENT_SOURCE_SHA256, ORCHESTRATION_FILES, identity_errors,
    measurement_files, measurement_identity, orchestration_provenance,
)

ROOT = Path(__file__).resolve().parents[1]


def v2_replay(session='v2'):
    replay = deepcopy(OLD_REPLAY)
    replay['session'] = session
    identity = measurement_identity()
    replay['config'].update(measurement_version=2, measurement_identity=identity,
                            measurement_source_sha256=identity['measurement_source_sha256'])
    replay['replay']['fingerprint'] = digest(replay['config'])
    return replay


@pytest.fixture
def source_copy(tmp_path):
    for name in (*V2_MEASUREMENT_IDENTITY['source_files'], *ORCHESTRATION_FILES):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    return tmp_path


def test_complete_execution_manifest_is_static_and_hashes_real_bytes():
    identity = measurement_identity()
    assert identity == V2_MEASUREMENT_IDENTITY
    assert set(identity['source_files']) == set(measurement_files())
    assert set(identity['source_files']) >= {
        'src/datasets.py', 'src/config.py', 'src/inspection/quality_gate.py',
        'src/inspection/results.py', 'src/monitoring/measurement.py',
    }
    assert {p.relative_to(ROOT).as_posix() for p in (ROOT / 'src/monitoring').glob('*.py')} <= set(identity['source_files'])
    assert set(identity['source_files']).isdisjoint(ORCHESTRATION_FILES)
    assert identity['measurement_source_sha256'] != LEGACY_MEASUREMENT_SOURCE_SHA256
    for name, expected in identity['source_files'].items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected


@pytest.mark.parametrize('name', V2_MEASUREMENT_IDENTITY['source_files'])
def test_every_executed_measurement_source_byte_changes_identity(source_copy, name):
    before = measurement_identity(source_copy)
    path = source_copy / name
    path.write_bytes(path.read_bytes() + b'\n# altered execution source\n')
    after = measurement_identity(source_copy)
    assert after['measurement_source_sha256'] != before['measurement_source_sha256']
    assert after['source_files'][name] != before['source_files'][name]


@pytest.mark.parametrize('name', ORCHESTRATION_FILES)
def test_orchestration_changes_only_audit_provenance(source_copy, name):
    before = measurement_identity(source_copy)
    audit = orchestration_provenance(source_copy)
    path = source_copy / name
    path.write_bytes(path.read_bytes() + b'\n# lock/lifecycle refactor\n')
    assert measurement_identity(source_copy) == before
    assert orchestration_provenance(source_copy)['source_sha256'] != audit['source_sha256']


@pytest.mark.parametrize('name', V2_MEASUREMENT_IDENTITY['source_files'])
def test_missing_execution_sources_fail_closed(source_copy, name):
    (source_copy / name).unlink()
    with pytest.raises(FileNotFoundError):
        measurement_identity(source_copy)


def test_new_monitoring_sources_are_hashed_without_invalidating_frozen_manifests(source_copy):
    path = source_copy / 'src/monitoring/future_measurement.py'
    path.write_text('def measure(value): return value * 2\n')
    future = measurement_identity(source_copy)
    assert future['measurement_source_sha256'] != V2_MEASUREMENT_IDENTITY['measurement_source_sha256']
    replay = v2_replay()
    # Historical validation must not depend on the current tree's module list.
    assert identity_errors(replay['config']) == []
    replay['config'].update(measurement_identity=future,
                            measurement_source_sha256=future['measurement_source_sha256'])
    assert identity_errors(replay['config']) == []


def test_v1_reports_comparison_and_evidence_are_preserved_exactly():
    old = deepcopy(OLD_REPLAY)
    other = deepcopy(old)
    other['session'] = 'another-session'
    assert old['config']['measurement_source_sha256'] == LEGACY_MEASUREMENT_SOURCE_SHA256
    assert evaluate_replay(old) == OLD_REPLAY_REPORT
    assert compare_replays(old, other) == evaluation_v1.compare_replays(old, other)
    assert old == OLD_REPLAY


def test_cross_measurement_versions_are_explicitly_incomparable():
    for left, right in [(OLD_REPLAY, v2_replay()), (v2_replay(), OLD_REPLAY)]:
        result = compare_replays(left, right)
        assert not result['comparable'] and result['paired'] == 0
        assert any('测量身份／版本不一致' in reason for reason in result['reasons'])


@pytest.mark.parametrize('mutation', [
    'identity_missing', 'version_missing', 'source_missing', 'file_missing', 'file_extra',
    'file_tampered', 'aggregate_tampered', 'outer_tampered', 'contract',
    'unknown_version', 'identity_version', 'invalid_hash', 'wrong_fingerprint',
])
def test_incomplete_or_tampered_v2_never_compares_even_with_itself(mutation):
    left = v2_replay('left')
    config = left['config']
    identity = config['measurement_identity']
    if mutation == 'identity_missing': config.pop('measurement_identity')
    elif mutation == 'version_missing': config.pop('measurement_version')
    elif mutation == 'source_missing': config.pop('measurement_source_sha256')
    elif mutation == 'file_missing': identity['source_files'].pop('src/datasets.py')
    elif mutation == 'file_extra': identity['source_files']['src/api/service.py'] = 'a' * 64
    elif mutation == 'file_tampered': identity['source_files']['src/datasets.py'] = 'a' * 64
    elif mutation == 'aggregate_tampered': identity['measurement_source_sha256'] = 'a' * 64
    elif mutation == 'outer_tampered': config['measurement_source_sha256'] = 'a' * 64
    elif mutation == 'contract': identity['contract'] = 'unknown'
    elif mutation == 'unknown_version': config['measurement_version'] = 999
    elif mutation == 'identity_version': identity['measurement_version'] = 1
    elif mutation == 'invalid_hash': identity['source_files']['src/config.py'] = 'invalid'
    else: left['replay']['fingerprint'] = '0' * 64
    right = deepcopy(left)
    right['session'] = 'right'
    comparison = compare_replays(left, right)
    assert not comparison['comparable'] and comparison['samples'] == []
    assert comparison['paired_summaries'] is None
    assert any('测量' in reason for reason in comparison['reasons'])


@pytest.mark.parametrize('version', [True, False, 1.0, 2.0, '2', None, 0, 3])
def test_unknown_or_noninteger_versions_never_fall_back_to_v1(version):
    left, right = v2_replay('left'), v2_replay('right')
    for replay in (left, right):
        replay['config']['measurement_version'] = version
        replay['replay']['fingerprint'] = digest(replay['config'])
    assert not compare_replays(left, right)['comparable']


@pytest.mark.parametrize('external', [False, True], ids=['reference-residual', 'external-results'])
def test_repeated_v2_replay_stable_and_comparable_after_restart(tmp_path, external):
    manifest = create_demo(tmp_path / 'input')
    database = tmp_path / 'replay.db'
    station = Workstation(database)
    try:
        dataset_id = station.datasets.import_manifest(manifest)['id']
        result_id = None
        if external:
            package = create_results(station.datasets.load(dataset_id), tmp_path / 'results.json')
            result_id = station.results.import_file(package)['id']
        runs = []
        for _ in range(2):
            station.prepare_replay(dataset_id, result_id)
            while not station.replay_state()['completed']:
                station.sample()
            runs.append(station.export_replay())
        left, right = runs
        assert left['config'] == right['config']
        assert left['replay']['fingerprint'] == right['replay']['fingerprint']
        assert left['results_sha256'] == right['results_sha256']
        assert left['config']['measurement_version'] == 2
        assert left['config']['measurement_identity'] == V2_MEASUREMENT_IDENTITY
        assert identity_errors(left['config']) == []
        assert left['provenance']['orchestration'] == orchestration_provenance()
        compared = compare_replays(left, right)
        assert compared['comparable'] and compared['paired'] == 30
        assert compared['rule_changes'] == compared['verdict_changes'] == compared['status_changes'] == 0
        right['provenance']['orchestration']['source_sha256'] = 'f' * 64
        assert compare_replays(left, right)['comparable']
    finally:
        station.close()
    station = Workstation(database)
    try:
        assert station.export_replay(left['session']) == left
        assert evaluate_replay(station.export_replay(left['session'])) == evaluate_replay(left)
    finally:
        station.close()


def test_source_package_contains_execution_sources_and_frozen_evaluator():
    selected = {p.relative_to(ROOT).as_posix() for p in build_submission.submission_files()}
    assert set(V2_MEASUREMENT_IDENTITY['source_files']) | {
        'src/evaluation_v1.py', 'tests/test_measurement_identity.py',
    } <= selected
