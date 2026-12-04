"""Remote host paths are capabilities, never implied by administrator access."""
import json
from pathlib import Path
import shutil
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

from src.api.app import create_app
from src.fleet import create_fleet
from src.path_access import host_path_endpoint
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft, permitted
from test_datasets import dataset_manifest
from test_model_assets import fixture_recipe

KEY = 's' * 48
MODEL_ID = 'a' * 64


@pytest.fixture
def edge(tmp_path):
    access = RemoteAccess(KEY, 'http://a', 'a', tmp_path/'accounts.sqlite')
    for role in ('viewer', 'operator', 'admin'):
        access.identity.save_user(UserDraft(username=role, role=role, password='test-password-1234'))
        access.sessions[role] = {'username': role, 'revision': 1, 'expires': time.time()+3600}
    with TestClient(create_app(tmp_path/'edge/evidence.db', False, access)) as client:
        client.headers['Authorization'] = 'Bearer '+KEY
        root = client.app.state.path_access.root
        root.mkdir()
        (root/'file.json').write_text('{}')
        yield client, access, root


@pytest.mark.parametrize('method', ['GET', 'HEAD', 'OPTIONS', 'POST'])
@pytest.mark.parametrize('role', ['viewer', 'operator', 'admin'])
def test_directory_role_rule_also_applies_to_proxy_prefix(method, role):
    for path in ('/api/local/paths', '/stations/a/api/local/paths'):
        assert permitted(role, method, path) == (role == 'admin')


def test_local_boundary_keeps_arbitrary_paths_and_links(tmp_path, dataset_manifest):
    alias = tmp_path/'alias'; alias.symlink_to(dataset_manifest.parent, target_is_directory=True)
    with TestClient(create_app(tmp_path/'local/evidence.db', False)) as client:
        caps = client.get('/api/access').json()['paths']
        assert caps == {'scope': 'local_any', 'roots': [], 'browse': True, 'import': True, 'symlinks': True}
        assert client.get('/api/local/paths', params={'path': str(alias)}).json()['path'] == str(dataset_manifest.parent)
        response = client.post('/api/datasets/import', json={'path': str(alias/'manifest.json')})
        assert response.status_code == 200, response.text


def test_managed_root_listing_and_role_capabilities(edge, tmp_path):
    client, access, root = edge
    (root/'folder').mkdir()
    (root/'outside-link').symlink_to(tmp_path, target_is_directory=True)
    (root/'inside-link').symlink_to(root/'folder', target_is_directory=True)
    for role in ('viewer', 'operator', 'admin'):
        client.headers.pop('Authorization', None)
        client.cookies.set('spark_session', role)
        caps = client.get('/api/access').json()['paths']
        assert caps['scope'] == 'managed_imports' and caps['roots'] == [str(root)]
        assert caps['browse'] == caps['import'] == (role == 'admin')
        response = client.get('/api/local/paths')
        if role != 'admin':
            assert response.status_code == 403
            assert client.post('/api/datasets/import', json={'path': str(root/'file.json')}).status_code == 403
        else:
            listing = response.json()
            assert listing['path'] == listing['parent'] == str(root)
            assert {item['name'] for item in listing['entries']} == {'folder', 'file.json'}
            assert client.get('/api/local/paths', params={'path': 'folder'}).json()['parent'] == str(root)
            assert client.get('/api/local/paths', params={'path': str(tmp_path)}).status_code == 403
    client.cookies.clear()
    assert client.get('/api/access').json()['paths'] is None
    assert client.get('/api/local/paths').status_code == 401


# Every body field that can select a host path. Keep secondary fields explicit.
PATH_COMMANDS = [
    ('/api/source', {'mode': 'video'}, 'video'),
    ('/api/datasets/import', {}, 'path'),
    ('/api/inspection-results/import', {}, 'path'),
    ('/api/vision/models/import', {'name': 'fixture'}, 'path'),
    ('/api/vision/models/import-release', {'weights': '$valid', 'name': 'fixture'}, 'protocol'),
    ('/api/vision/models/import-release', {'protocol': '$valid', 'name': 'fixture'}, 'weights'),
    (f'/api/vision/models/{MODEL_ID}/repair', {}, 'path'),
    ('/api/vision/connect', {}, 'path'),
    ('/api/review-studies/import', {}, 'path'),
    ('/api/review-studies/import', {'path': '$valid'}, 'ratings_path'),
    ('/api/model/configure', {}, 'executable'),
    ('/api/model/connect', {}, 'executable'),
]


@pytest.mark.parametrize('endpoint,body,field', PATH_COMMANDS)
def test_all_remote_path_fields_reject_escape_before_business_execution(edge, tmp_path, endpoint, body, field):
    client, _, root = edge
    outside = tmp_path/'outside'; outside.mkdir()
    (outside/'file.json').write_text('{}')
    (root/'link').symlink_to(outside, target_is_directory=True)
    (root/'file-link').symlink_to(outside/'file.json')
    (root/'inside-link').symlink_to(root/'file.json')
    (root/'dangling').symlink_to(outside/'missing')
    paths = [str(outside/'file.json'), str(root/'../outside'),
             str(root/'folder/../file.json'), str(root/'link/file.json'),
             str(root/'file-link'), str(root/'inside-link'), str(root/'dangling'), '../outside']
    before = client.get('/api/state').json()['baseline_generation']
    for path in paths:
        command = {key: str(root/'file.json') if value == '$valid' else value for key, value in body.items()}
        response = client.post(endpoint, json={**command, field: path})
        assert response.status_code == 403, (endpoint, field, path, response.text)
        assert any(word in response.json()['detail'] for word in ('受管', '链接', '穿越'))
    assert client.get('/api/state').json()['baseline_generation'] == before
    assert client.get('/api/vision/models').json()['assets'] == []
    assert client.app.state.station.models.task_id is None


def test_ancestor_root_and_nested_links_are_rejected(edge, tmp_path):
    client, _, root = edge
    alias = tmp_path/'alias'; alias.symlink_to(root, target_is_directory=True)
    policy = client.app.state.path_access
    for value in (alias/'file.json', root/'missing/../../elsewhere'):
        with pytest.raises(HTTPException) as exc: policy.checked(value)
        assert exc.value.status_code == 403
    source = root/'recipe'; source.mkdir()
    (source/'reference.png').symlink_to(root/'file.json')
    assert client.post('/api/vision/models/import', json={'path': str(source), 'name': 'fixture'}).status_code == 403
    # Even the default root itself must not be replaceable by a symlink.
    renamed = root.with_name('original-imports'); root.rename(renamed)
    root.symlink_to(renamed, target_is_directory=True)
    assert client.get('/api/local/paths').status_code == 403


def test_dataset_media_links_rejected_and_real_managed_import_succeeds(edge, dataset_manifest):
    client, _, root = edge
    source = root/'dataset'; shutil.copytree(dataset_manifest.parent, source)
    manifest = source/'manifest.json'
    response = client.post('/api/datasets/import', json={'path': 'dataset/manifest.json'})
    assert response.status_code == 200, response.text
    media = source/'0.png'; media.unlink(); media.symlink_to(dataset_manifest.parent/'0.png')
    assert client.post('/api/datasets/import', json={'path': str(manifest)}).status_code == 403


def test_managed_visual_registration_and_id_load_stay_available(edge, monkeypatch):
    client, _, root = edge
    source, recipe, weight = fixture_recipe(root)
    monkeypatch.setattr('src.inspection.vision_model.WEIGHTS_SHA256', weight)
    response = client.post('/api/vision/models/import', json={'path': str(source), 'name': 'fixture'})
    assert response.status_code == 200, response.text
    model_id = response.json()['id']
    station = client.app.state.station
    loaded = []

    class Runtime:
        producer = {'provenance': 'synthetic_fixture'}
        def __init__(self, path, timeout):
            loaded.append(path)
            self.id = model_id
        def state(self): return {'status': 'ready', 'id': self.id}
        def close(self): pass

    monkeypatch.setattr('src.inspection.runtime.VisionRuntime', Runtime)
    response = client.post('/api/vision/connect', json={'model_id': model_id})
    assert response.status_code == 200, response.text
    assert loaded == [station.vision_catalog.asset_path(model_id)]
    assert not loaded[0].is_relative_to(root)


def test_saved_custom_executable_cannot_bypass_guard_by_omission_or_automatic_restart(edge, tmp_path):
    client, _, root = edge
    manager = client.app.state.station.models
    manager.executable = str(tmp_path/'outside-cli')
    for endpoint in ('/api/model/configure', '/api/model/connect', '/api/model/start', '/api/model/check'):
        assert client.post(endpoint, json={}).status_code == 403
    with pytest.raises(ValueError, match='受管'):
        manager.launch('start', automatic=True)
    assert manager.task_id is None
    assert client.post('/api/model/configure', json={'executable': ''}).status_code == 200
    executable = root/'ollama'; executable.write_text('fixture, never executed')
    assert client.post('/api/model/configure', json={'executable': str(executable)}).status_code == 200
    executable.unlink(); executable.symlink_to(tmp_path/'outside-cli')
    assert client.post('/api/model/check', json={}).status_code == 403


def test_fleet_roles_boundary_and_gateway_import_are_independent(edge, tmp_path, monkeypatch):
    client, _, root = edge
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations': [{'id': 'a', 'name': 'A', 'endpoint': 'http://a', 'token_file': 'a.key'}]}))
    access = RemoteAccess(KEY, 'http://testserver', identity_path=tmp_path/'accounts.sqlite')
    for role in ('viewer', 'operator', 'admin'):
        access.sessions[role] = {'username': role, 'revision': 1, 'expires': time.time()+3600}
    def transport(request):
        response = client.request(request.method, str(request.url), headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)
    app = create_fleet(config, access, httpx.MockTransport(transport), registry_path=tmp_path/'gateway/fleet.sqlite')
    with TestClient(app) as hub:
        for role in ('viewer', 'operator', 'admin'):
            hub.cookies.set('spark_session', role)
            metadata = hub.get('/stations/a/api/access').json()
            grants = metadata['capabilities']
            assert metadata['profile'] == 'workstation'
            assert grants['monitoring']['sample'] == (role != 'viewer')
            assert grants['acquisition']['acquisition_preview'] == (role != 'viewer')
            assert grants['llm']['configure_model'] == (role == 'admin')
            assert grants['datasets_eval']['composition_publish'] == (role == 'admin')
            capabilities = metadata['paths']
            assert capabilities['roots'] == [str(root)]
            assert capabilities['browse'] == capabilities['import'] == (role == 'admin')
            response = hub.get('/stations/a/api/local/paths')
            assert response.status_code == (200 if role == 'admin' else 403)
            assert hub.post('/stations/a/api/datasets/import', json={'path': str(tmp_path)}).status_code == 403
            assert hub.post('/api/fleet/assets', json={'path': str(root), 'name': 'fixture'}).status_code == 403
        for endpoint, body, field in PATH_COMMANDS:
            command = {key: str(root/'file.json') if value == '$valid' else value for key, value in body.items()}
            response = hub.post('/stations/a'+endpoint, json={**command, field: str(tmp_path)})
            assert response.status_code == 403, (endpoint, response.text)
        (root/'link-out').symlink_to(tmp_path, target_is_directory=True)
        assert hub.post('/stations/a/api/datasets/import', json={'path': str(root/'link-out/manifest.json')}).status_code == 403
        gateway_root = app.state.path_access.root
        assert hub.get('/api/access').json()['paths']['roots'] == [str(gateway_root)]
        gateway_root.mkdir()
        (gateway_root/'link').symlink_to(root, target_is_directory=True)
        assert hub.post('/api/fleet/assets', json={'path': str(gateway_root/'link'), 'name': 'fixture'}).status_code == 403
        source, _, weight = fixture_recipe(gateway_root)
        monkeypatch.setattr('src.inspection.vision_model.WEIGHTS_SHA256', weight)
        assert hub.post('/api/fleet/assets', json={'path': str(source), 'name': 'fixture'}).status_code == 200
        assert hub.post('/stations/a/api/access/login', json={}).status_code == 403


@pytest.mark.parametrize('upstream', [{}, {'mode': 'local', 'paths': {'scope': 'local_any'}},
                                     {'mode': 'edge', 'paths': None}])
def test_fleet_never_forwards_paths_to_unrestricted_or_old_edge(tmp_path, upstream):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations': [{'id': 'a', 'name': 'A', 'endpoint': 'http://a', 'token_file': 'a.key'}]}))
    sent = []
    def transport(request):
        sent.append((request.method, request.url.path))
        return httpx.Response(200, headers={'x-spark-station-id': 'a', 'x-spark-protocol': '1'},
                              json={'station_id': 'a', **upstream})
    app = create_fleet(config, RemoteAccess(KEY, 'http://testserver'), httpx.MockTransport(transport))
    with TestClient(app) as hub:
        hub.headers['Authorization'] = 'Bearer '+KEY
        assert hub.get('/stations/a/api/local/paths').status_code == 502
        assert hub.post('/stations/a/api/datasets/import', json={'path': '/etc/hosts'}).status_code == 502
        assert hub.get('/stations/a/api/lab/local/paths').status_code == 502
        assert hub.post('/stations/a/api/lab/datasets/import', json={'path': '/etc/hosts'}).status_code == 502
        assert hub.post('/stations/a/api/lab/inspection-results/import', json={'path': '/etc/hosts'}).status_code == 502
        assert hub.post('/stations/a/api/lab/review-studies/import', json={'path': '/etc/hosts'}).status_code == 502
        assert hub.get('/stations/a/api/access').status_code == 502
        assert sent == [('GET', '/api/access')] * 7


def test_host_path_endpoint_covers_single_lab_prefix_and_remote_lab_escapes_are_blocked(edge, tmp_path):
    assert host_path_endpoint('GET', 'lab/local/paths')
    assert host_path_endpoint('POST', 'lab/datasets/import')
    assert host_path_endpoint('POST', 'lab/inspection-results/import')
    assert host_path_endpoint('POST', 'lab/review-studies/import')
    assert not host_path_endpoint('GET', 'lab/lab/local/paths')
    assert not host_path_endpoint('GET', 'lab/datasets')

    client, _, root = edge
    outside = tmp_path / 'outside.json'
    outside.write_text('{}')
    assert client.get('/api/lab/local/paths', params={'path': str(tmp_path)}).status_code == 403
    for endpoint in ('/api/lab/datasets/import', '/api/lab/inspection-results/import', '/api/lab/review-studies/import'):
        assert client.post(endpoint, json={'path': str(outside)}).status_code == 403


def test_remote_startup_retains_rejected_legacy_executable_without_starting_it(tmp_path, monkeypatch):
    database = tmp_path/'evidence.db'
    custom = tmp_path/'legacy-ollama'; custom.write_text('never execute')
    with TestClient(create_app(database, False)) as local:
        assert local.post('/api/model/configure', json={'executable': str(custom)}).status_code == 200
    config = database.with_name(database.name+'-model.json')
    data = json.loads(config.read_bytes())
    data['policy']['autostart'] = True
    config.write_text(json.dumps(data))
    before = config.read_bytes()
    def forbidden(*args, **kwargs): raise AssertionError('must not start untrusted executable')
    monkeypatch.setattr('src.llm.management.runtime_plan', forbidden)
    with TestClient(create_app(database, False, RemoteAccess(KEY, 'http://a', 'a'))) as remote:
        manager = remote.app.state.station.models
        assert manager.executable == str(custom) and '受管' in manager.error
        assert manager.worker is None and config.read_bytes() == before
