"""S4 dispatch/asset compatibility with controlled pixels/features, never accuracy evidence."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
from typing import Literal
import zipfile

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict
import pytest

from compatibility_fixtures import IDENTITIES, VISUAL_RECIPES
from test_model_assets import fixture_recipe
from test_release_deployment import sealed_fixture
from src.acquisition import write_json
from src.datasets import digest, file_digest
from src.diagnostics import environment_diagnostics
from src.inspection import deployment_assets, registry, release_deployment, runtime, vision_model
from src.inspection.catalog import Asset, VisionCatalog
from src.inspection.transfer import build_bundle, unpack_bundle


@pytest.fixture(params=['padim-resnet18-v1', 'frozen-padim-v1'])
def visual_asset(request, tmp_path, monkeypatch):
    if request.param == 'frozen-padim-v1':
        protocol, weights = sealed_fixture(tmp_path, monkeypatch, method='raw_padim')
        root = tmp_path / 'deployment'
        recipe = release_deployment.export_release(protocol, weights, root)
    else:
        root, recipe, weight = fixture_recipe(tmp_path)
        monkeypatch.setattr(vision_model, 'WEIGHTS_SHA256', weight)
        # Real NPZ/image parsing, controlled tiny statistics and feature input.
        model = vision_model.PaDiM()
        model.mean = np.zeros((2, 2, 1), np.float32)
        model.precision = np.ones((2, 2, 1, 1), np.float32)
        model.save(root / 'statistics.npz')
        cv2.imwrite(str(root / 'reference.png'), np.zeros((480, 640, 3), np.uint8))
        recipe.update(statistics_sha256=file_digest(root / 'statistics.npz'),
                      reference_sha256=file_digest(root / 'reference.png'))
        write_json(root / 'recipe.json', recipe)
    return root, recipe


def controlled_features(frames):
    return [np.ones((2, 2, 1), np.float32) for _ in frames]


def test_existing_dispatch_file_lists_load_and_prediction_equal_frozen_path(visual_asset):
    root, recipe = visual_asset
    before = {p.relative_to(root).as_posix(): file_digest(p) for p in root.rglob('*') if p.is_file()}
    assert registry.checked_visual_asset(root) == deployment_assets.checked_asset(root)
    assert registry.visual_asset_files(recipe) == deployment_assets.asset_files(recipe)
    assert registry.visual_method_digest(recipe['method']) == deployment_assets.asset_method_digest(recipe['method'])
    new = registry.load_visual_asset(root, controlled_features)
    old = deployment_assets.load_asset(root, controlled_features)
    assert type(new) is type(old)
    assert (new.id, new.recipe, new.producer) == (old.id, old.recipe, old.producer)
    for value in (0, 128, 255):
        frame = np.full((480, 640, 3), value, np.uint8)
        assert new.predict(frame) == old.predict(frame)
    assert before == {p.relative_to(root).as_posix(): file_digest(p) for p in root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('schema', [1, 2])
@pytest.mark.parametrize('retired', [False, True])
def test_old_catalogs_and_recycle_records_read_without_rewriting(visual_asset, tmp_path, schema, retired):
    root, recipe = visual_asset
    database = tmp_path / 'catalog.db'
    catalog = VisionCatalog(database)
    asset = catalog.register(root, 'historical fixture')
    catalog.record_selection(asset['id'], 1.5)
    retirement = catalog.retire(asset['id'], catalog.removal_preview(asset['id'])['token']) if retired else None
    saved = json.loads(catalog.path.read_bytes())
    saved['schema_version'] = schema
    # The original catalog omitted files/repaired for the fixed v1 recipe.
    record = saved['retired'][retirement['retirement_id']]['asset'] if retired else saved['assets'][asset['id']]
    if recipe['schema_version'] == 1:
        record.pop('files'); record.pop('repaired')
    elif schema == 1:
        record.pop('files')  # Legacy variable inventory can be recovered from stamps.
    write_json(catalog.path, saved)
    before = catalog.path.read_bytes()
    reloaded = VisionCatalog(database)
    assert not reloaded.error and catalog.path.read_bytes() == before
    if retired:
        assert reloaded.restore(retirement['retirement_id'])['id'] == digest(recipe)
    else:
        assert reloaded.snapshot()['assets'][0]['file_status'] == 'compatible'
        assert reloaded.selections == catalog.selections
    assert registry.checked_visual_asset(reloaded.asset_path(asset['id']))[1] == recipe


@pytest.mark.parametrize('field,value', [
    ('method', 'unregistered'), ('method', None), ('method', []),
    ('schema_version', 99), ('schema_version', True), ('schema_version', 1.0), ('schema_version', None),
    ('schema_version', '1'), ('method_sha256', '0' * 64),
])
def test_unknown_identity_and_schema_cannot_fall_back(visual_asset, field, value):
    root, recipe = visual_asset
    write_json(root / 'recipe.json', {**recipe, field: value})
    for operation in (registry.checked_visual_asset, registry.load_visual_asset):
        with pytest.raises(ValueError):
            operation(root)
    with pytest.raises(ValueError):
        registry.visual_method_digest('unknown')


@pytest.mark.parametrize('target', ['statistics.npz', 'reference.png', 'weights.pth'])
def test_tampering_and_digest_mismatch_rejected_before_load(visual_asset, target):
    root, _ = visual_asset
    (root / target).write_bytes(b'tampered')
    with pytest.raises(ValueError, match='摘要'):
        registry.checked_visual_asset(root)
    with pytest.raises(ValueError):
        registry.load_visual_asset(root, controlled_features)


def test_retired_asset_tampering_is_preserved_and_not_restored(visual_asset, tmp_path):
    root, recipe = visual_asset
    database = tmp_path / 'retired.db'
    catalog = VisionCatalog(database)
    asset = catalog.register(root, 'fixture')
    removal = catalog.retire(asset['id'], catalog.removal_preview(asset['id'])['token'])
    retired_path = catalog.root / 'retired' / removal['retirement_id']
    (retired_path / 'statistics.npz').write_bytes(b'damaged retired statistics')
    before = catalog.path.read_bytes()
    reloaded = VisionCatalog(database)
    with pytest.raises(ValueError, match='摘要'): reloaded.restore(removal['retirement_id'])
    assert catalog.path.read_bytes() == before and (retired_path / 'statistics.npz').exists()
    assert not (catalog.root / digest(recipe)).exists()


def test_existing_asset_transport_preserves_complete_recipe_and_files(visual_asset, tmp_path):
    root, recipe = visual_asset
    bundle = tmp_path / 'asset.zip'
    assert build_bundle(root, bundle) == digest(recipe)
    destination = tmp_path / 'received'
    assert unpack_bundle(bundle, destination) == digest(recipe)
    assert registry.checked_visual_asset(destination)[1] == recipe
    for name in registry.visual_asset_files(recipe):
        assert (destination / name).read_bytes() == (root / name).read_bytes()


@pytest.mark.parametrize('target', ['recipe.json', 'statistics.npz'])
def test_symlink_escape_rejected_even_with_matching_bytes(visual_asset, tmp_path, target):
    root, _ = visual_asset
    outside = tmp_path / ('outside-' + target)
    (root / target).rename(outside)
    (root / target).symlink_to(outside)
    with pytest.raises(ValueError, match='越界'):
        registry.checked_visual_asset(root)


@pytest.mark.parametrize('name', ['../outside', '/absolute', 'C:/outside', 'C:relative', 'a\\b', './weights.pth', 'a//b', '', '.'])
def test_required_inventory_rejects_unsafe_names(name):
    recipe = deepcopy(VISUAL_RECIPES[1])
    recipe['files'] = {name: 'a' * 64}
    with pytest.raises(ValueError):
        registry.visual_asset_files(recipe)


@pytest.mark.parametrize('name', ['../outside.bin', '/outside.bin', 'C:/outside.bin', 'C:outside.bin', 'nested/outside.bin'])
def test_transport_rejects_archive_and_destination_escapes_before_writing(tmp_path, name):
    target = tmp_path / 'received'; target.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    (target / 'nested').symlink_to(outside, target_is_directory=True)
    bundle = tmp_path / 'escape.zip'
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.writestr(name, b'must not be written')
    with pytest.raises(ValueError, match='不允许|越界'): unpack_bundle(bundle, target)
    assert not list(outside.iterdir()) and not (tmp_path / 'outside.bin').exists()


@pytest.mark.parametrize('location', ['active', 'retired'])
@pytest.mark.parametrize('mutation', ['method', 'path', 'duplicate', 'stamps', 'mode', 'schema'])
def test_bad_catalog_metadata_preserved_and_rejected(visual_asset, tmp_path, location, mutation):
    root, _ = visual_asset
    database = tmp_path / 'bad.db'
    catalog = VisionCatalog(database)
    asset = catalog.register(root, 'fixture')
    if location == 'retired':
        removal = catalog.retire(asset['id'], catalog.removal_preview(asset['id'])['token'])
    data = json.loads(catalog.path.read_bytes())
    record = data['assets'][asset['id']] if location == 'active' else data['retired'][removal['retirement_id']]['asset']
    if mutation == 'method': record['method'] = 'not-registered'
    elif mutation == 'mode': record['mode'] = 'not-registered-mode'
    elif mutation == 'path':
        record['files'].append('../outside'); record['stamps']['../outside'] = [0, 0]
    elif mutation == 'duplicate': record['files'].append(record['files'][0])
    elif mutation == 'stamps': record['stamps'].pop('recipe.json')
    else: data['schema_version'] = 999
    write_json(catalog.path, data)
    before = catalog.path.read_bytes()
    reopened = VisionCatalog(database)
    assert reopened.error and not reopened.assets and not reopened.retired
    assert catalog.path.read_bytes() == before
    with pytest.raises(RuntimeError, match='原文件已保留'):
        reopened.register(root, 'cannot overwrite')


def test_dependency_versions_still_checked_by_outer_loading(tmp_path, monkeypatch):
    protocol, weights = sealed_fixture(tmp_path, monkeypatch, method='raw_padim')
    output = tmp_path / 'deployment'
    release_deployment.export_release(protocol, weights, output)
    # Directory integrity is independent of installed dependency versions;
    # loading without a test feature provider must enforce the sealed versions.
    registry.checked_visual_asset(output)
    monkeypatch.setattr(release_deployment, 'version', lambda package: 'different-version')
    with pytest.raises(ValueError, match='依赖版本不匹配'):
        registry.load_visual_asset(output)


class Connection:
    def __init__(self, requests):
        self.requests = iter(requests)
        self.messages = []
        self.closed = False

    def send(self, value): self.messages.append(value)
    def recv(self):
        try: return next(self.requests)
        except StopIteration: raise EOFError from None
    def close(self): self.closed = True


def test_worker_wire_contract_matches_frozen_success_and_frame_failure(visual_asset, monkeypatch):
    root, _ = visual_asset
    legacy_load = deployment_assets.load_asset
    outer_load = registry.load_visual_asset
    monkeypatch.setattr(deployment_assets, 'load_asset', lambda root: legacy_load(root, controlled_features))
    monkeypatch.setattr(registry, 'load_visual_asset', lambda root: outer_load(root, controlled_features))
    frame = np.zeros((480, 640, 3), np.uint8)
    # A malformed frame fails, then the next frame recovers without fallback.
    requests = [(1, frame), (2, None), (3, frame)]
    old, new = Connection(requests), Connection(requests)
    runtime.vision_worker(old, root)
    registry.visual_worker(new, root)
    assert old.closed and new.closed and old.messages == new.messages
    assert new.messages[2]['prediction']['status'] == 'error'
    assert 'anomaly_score' not in new.messages[2]['prediction']
    assert new.messages[3]['prediction']['status'] == 'ok'


def test_new_worker_startup_failure_closes_and_is_spawn_compatible(tmp_path):
    write_json(tmp_path / 'recipe.json', {'method': 'unknown', 'schema_version': 1})
    connection = Connection([])
    registry.visual_worker(connection, tmp_path)
    assert connection.closed and len(connection.messages) == 1
    assert connection.messages[0]['ready'] is False
    with pytest.raises(RuntimeError, match='未知视觉方法'):
        runtime.VisionRuntime(tmp_path, worker=registry.visual_worker)
    # S5 decouples measurement identity and enables outer version dispatch.
    assert runtime.VisionRuntime.__init__.__kwdefaults__['worker'] is registry.visual_worker


class FutureRecipe(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal[7]
    method: Literal['controlled-future-v1']
    method_sha256: str
    mode: Literal['future-roi']
    files: dict[str, str]


def future_registry():
    def check(root):
        recipe = FutureRecipe.model_validate_json((root / 'recipe.json').read_bytes()).model_dump()
        for name, checksum in recipe['files'].items():
            if file_digest(root / name) != checksum: raise ValueError('future fixture 摘要不匹配')
        return root, recipe

    class Model:
        def __init__(self, root, features=None):
            _, self.recipe = check(root)
            self.id = digest(self.recipe)
            self.producer = {'name': 'controlled future fixture', 'version': self.id}
        def predict(self, frame): return {'status': 'error', 'error': 'fixture has no real detector'}

    spec = registry.VisualMethodSpec(
        method='controlled-future-v1', schema_version=7, recipe_model=FutureRecipe,
        method_sha256=lambda: 'a' * 64, required_files=lambda recipe: ('recipe.json', *recipe['files']),
        check_asset=check, load_model=Model, modes=('future-roi',),
    )
    return registry.make_visual_registry((*registry.VISUAL_METHODS.values(), spec))


def test_future_registration_catalog_repair_recycle_transport_without_resigning_old_methods(tmp_path):
    extended = future_registry()
    assert len(registry.VISUAL_METHODS) == 4 and len(extended) == 5
    with pytest.raises(TypeError): extended['overwrite'] = extended['padim-resnet18-v1']
    with pytest.raises(FrozenInstanceError): extended['padim-resnet18-v1'].schema_version = 9
    with pytest.raises(ValueError, match='重复'):
        registry.make_visual_registry((*extended.values(), extended['padim-resnet18-v1']))
    source = tmp_path / 'future'; source.mkdir()
    (source / 'memory.bin').write_bytes(b'future controlled fixture')
    recipe = {'schema_version': 7, 'method': 'controlled-future-v1', 'mode': 'future-roi',
              'method_sha256': 'a' * 64, 'files': {'memory.bin': file_digest(source / 'memory.bin')}}
    write_json(source / 'recipe.json', recipe)
    with pytest.raises(ValueError, match='未知视觉方法'): registry.checked_visual_asset(source)
    assert registry.checked_visual_asset(source, registry=extended)[1] == recipe
    model = registry.load_visual_asset(source, registry=extended)
    assert model.id == digest(recipe) and model.predict(None)['status'] == 'error'
    database = tmp_path / 'future.db'
    catalog = VisionCatalog(database, registry=extended)
    asset = catalog.register(source, 'future fixture')
    assert Asset.model_validate(asset, context={'registry': extended}).method == recipe['method']
    without_files = {key: value for key, value in asset.items() if key != 'files'}
    with pytest.raises(ValueError): Asset.model_validate(without_files, context={'registry': extended})
    assert catalog.snapshot()['assets'][0]['file_status'] == 'compatible'
    assert VisionCatalog(database).error  # Unknown to the production registry.
    catalog = VisionCatalog(database, registry=extended)
    assert not catalog.error
    catalog.record_selection(asset['id'], 1.)
    target = catalog.asset_path(asset['id'])
    (target / 'memory.bin').write_bytes(b'damaged')
    assert catalog.snapshot()['assets'][0]['file_status'] == 'changed'
    catalog.repair(asset['id'], source)
    removal = catalog.retire(asset['id'], catalog.removal_preview(asset['id'])['token'])
    catalog = VisionCatalog(database, registry=extended)
    assert catalog.restore(removal['retirement_id'])['id'] == model.id
    bundle = tmp_path / 'future.zip'
    assert build_bundle(target, bundle, registry=extended) == model.id
    with zipfile.ZipFile(bundle) as archive:
        assert set(archive.namelist()) == {'recipe.json', 'memory.bin'}
    destination = tmp_path / 'unpacked'
    assert unpack_bundle(bundle, destination, registry=extended) == model.id
    (destination / 'memory.bin').write_bytes(b'tampered')
    with pytest.raises(ValueError, match='摘要'): registry.checked_visual_asset(destination, registry=extended)
    for methods in (registry.VISUAL_METHODS, extended):
        assert registry.visual_method_digest('padim-resnet18-v1', registry=methods) == IDENTITIES['visual_method']
        assert registry.visual_method_digest('frozen-padim-v1', registry=methods) == IDENTITIES['deployment']
    assert vision_model.method_digest() == IDENTITIES['visual_method']
    assert release_deployment.deployment_digest() == IDENTITIES['deployment']


def test_diagnostics_reports_registry_identity_without_loading_models(monkeypatch):
    def no_load(*args, **kwargs): raise AssertionError('diagnostics must not load a detector')
    monkeypatch.setattr(registry, 'load_visual_asset', no_load)
    assert environment_diagnostics()['visual_methods'] == [
        {'method': 'padim-resnet18-v1', 'schema_version': 1, 'method_sha256': IDENTITIES['visual_method']},
        {'method': 'frozen-padim-v1', 'schema_version': 2, 'method_sha256': IDENTITIES['deployment']},
        {
            'method': 'dense-patch-memory-v1',
            'schema_version': 3,
            'method_sha256': registry.visual_method_digest('dense-patch-memory-v1'),
        },
        {
            'method': 'stratified-shrinkage-padim-v1',
            'schema_version': 4,
            'method_sha256': registry.visual_method_digest('stratified-shrinkage-padim-v1'),
        },
    ]
