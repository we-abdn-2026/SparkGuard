"""Router extraction contracts: mounting, app ownership and clean package imports."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from fastapi import Request
from fastapi.testclient import TestClient
import pytest
from starlette.routing import Match

from compatibility_fixtures import API_ROUTES
from src.api import app as entry
from src.api import commands, deps
from src.api.routers import baseline, line_control, llm, maintenance, monitoring, vision
from src.llm import management
from src.remote_access import RemoteAccess
from test_model_assets import fixture_recipe


@pytest.fixture(autouse=True)
def no_remote_environment(monkeypatch):
    monkeypatch.setattr(RemoteAccess, 'from_environment', classmethod(lambda cls: None))


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_domain_routers_mounted_once_before_frontend_without_shadowing(tmp_path, monkeypatch, remote_enabled):
    dist = tmp_path / 'frontend/dist'
    dist.mkdir(parents=True)
    (dist / 'index.html').write_text('frontend fixture')
    monkeypatch.setattr(entry, 'ROOT', tmp_path)
    remote = RemoteAccess('a' * 48, 'http://testserver', 'alpha') if remote_enabled else None
    app = entry.create_app(tmp_path / 'evidence.db', remote=remote)
    assert not hasattr(app.state, 'station')
    assert not hasattr(app.state, 'path_access')
    assert app.state.remote is remote
    expected = {
        monitoring: {'/api/health', '/api/runtime/shutdown', '/api/state', '/api/workflow',
                     '/api/capture', '/api/scenario', '/api/source', '/api/images/{kind}'},
        baseline: {'/api/baseline', '/api/baselines'},
        line_control: {'/api/line-control/policy', '/api/line-control/stop', '/api/line-control/reset',
                       '/api/line-control/history', '/api/line-control/simulation', '/api/line-control/confirm'},
        llm: {'/api/model/connect', '/api/model/configure', '/api/model/policy', '/api/model/cancel',
              '/api/model/diagnostics', '/api/model/tasks/{task_id}', '/api/model/logs', '/api/model/{action}'},
        vision: {'/api/vision/models', '/api/vision/models/transfer', '/api/vision/models/import',
                 '/api/vision/models/import-release', '/api/vision/models/{model_id}/repair',
                 '/api/vision/models/{model_id}/removal-preview', '/api/vision/models/{model_id}/remove',
                 '/api/vision/models/retired/{retirement_id}/restore', '/api/vision/connect', '/api/vision'},
        maintenance: {'/api/local/paths', '/api/maintenance/storage', '/api/maintenance/backup',
                      '/api/maintenance/workspace-backup', '/api/maintenance/retention-preview',
                      '/api/maintenance/archive', '/api/maintenance/compact', '/api/maintenance/archives',
                      '/api/maintenance/archives/{archive_id}', '/api/diagnostics', '/api/export'},
    }
    for module, paths in expected.items():
        assert {route.path for route in module.router.routes} == paths
        for route in module.router.routes:
            mounted = [r for r in app.routes if getattr(r, 'methods', None) == route.methods and r.path == route.path]
            assert len(mounted) == 1
            assert mounted[0] is not route
            assert mounted[0].endpoint is route.endpoint
            assert mounted[0].endpoint.__module__ == module.__name__
    assert sum(len(module.router.routes) for module in expected) == 46
    model_routes = [route.path for route in app.routes if getattr(route, 'path', '').startswith('/api/model/')]
    assert model_routes[-1] == '/api/model/{action}'
    assert llm.router.routes[-1].path == '/api/model/{action}'
    assert app.routes[-1].name == 'frontend'
    # Check first-match resolution across the entire frozen inventory, including
    # static model actions ahead of /api/model/{action} and frontend's catch-all.
    for method, template in API_ROUTES:
        path = re.sub(r'\{[^}]+\}', 'fixture', template)
        scope = {'type': 'http', 'method': method, 'path': path}
        first = next(route for route in app.routes if route.matches(scope)[0] == Match.FULL)
        assert first.path == template, (method, template, first.path)
    middleware = [getattr(m.kwargs.get('dispatch'), '__name__', m.cls.__name__) for m in app.user_middleware]
    assert middleware == (['authenticate'] if remote_enabled else []) + ['local_origin', 'TrustedHostMiddleware']


@pytest.mark.parametrize('name,module', [
    ('CaptureCommand', monitoring), ('ScenarioCommand', monitoring), ('SourceCommand', monitoring),
    ('BaselineCommand', baseline), ('LineConfirmation', line_control), ('LineResetCommand', line_control),
    ('ModelCommand', llm), ('ModelPolicy', llm), ('ModelTarget', llm),
    ('RetentionCommand', maintenance), ('ReleaseImportCommand', vision), ('AssetRemovalCommand', vision),
    ('VisionCommand', vision), ('VisionImportCommand', vision), ('DatasetImportCommand', commands),
])
def test_command_imports_remain_the_same_model(name, module):
    assert getattr(entry, name) is getattr(module, name)


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_openapi_equals_complete_pre_slice8_contract(tmp_path, remote_enabled):
    # Captured before extraction; never derive the expected schema from current
    # handlers. Remote mode changes only the three access paths in this baseline.
    fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('api_openapi_slice7.json').read_text())
    expected = fixture['local']
    if remote_enabled:
        expected['paths'] = {path: spec for path, spec in expected['paths'].items()
                             if not path.startswith('/api/access')}
        expected['paths'].update(fixture['remote_access_paths'])
    access = RemoteAccess('a' * 48, 'http://testserver', 'alpha') if remote_enabled else None
    app_a = entry.create_app(tmp_path / 'alpha.db', False, access)
    app_b = entry.create_app(tmp_path / 'beta.db', False, access)
    assert app_a.openapi() == expected
    assert app_b.openapi() == expected
    assert app_a.openapi() is not app_b.openapi()
    for route_a in app_a.routes:
        if getattr(route_a, 'path', '').startswith(('/api/model/', '/api/vision', '/api/maintenance',
                                                 '/api/local/paths', '/api/diagnostics', '/api/export')):
            route_b = next(route for route in app_b.routes
                           if getattr(route, 'path', None) == route_a.path and route.methods == route_a.methods)
            assert route_a is not route_b


@pytest.mark.parametrize('method,path,body', [
    ('POST', '/api/capture', {'action': 'invalid'}),
    ('POST', '/api/scenario', {'scenario': 'none', 'intensity': 1.01}),
    ('POST', '/api/source', {'mode': 'camera', 'device': 17}),
    ('POST', '/api/baseline', {'count': 9}),
    ('POST', '/api/baseline', {'count': 101}),
    ('POST', '/api/line-control/policy', {'enabled': 1}),
    ('POST', '/api/line-control/reset', {'note': ''}),
    ('POST', '/api/line-control/reset', {'note': 'reset', 'extra': True}),
    ('POST', '/api/line-control/confirm', {'note': 'ok', 'state': 'running'}),
    ('POST', '/api/line-control/simulation', {'delay_seconds': 6}),
    ('GET', '/api/line-control/history?before=0', None),
    ('GET', '/api/line-control/history?limit=101', None),
    ('GET', '/api/images/unknown', None),
    ('GET', '/api/state?history_token=' + 'x' * 201, None),
    ('POST', '/api/model/connect', {'name': 'x' * 101}),
    ('POST', '/api/model/configure', {'executable': 'x' * 2001}),
    ('POST', '/api/model/policy', {'profile': 'invalid'}),
    ('POST', '/api/model/unknown', None),
    ('POST', '/api/model/check', {'name': 'unknown'}),
    ('POST', '/api/vision/connect', {}),
    ('POST', '/api/vision/connect', {'path': '/unused', 'model_id': 'a' * 64}),
    ('POST', '/api/vision/models/import', {'path': '/unused', 'name': ''}),
    ('POST', '/api/vision/models/import-release', {'protocol': '/unused', 'weights': '/unused'}),
    ('POST', '/api/vision/models/transfer?name=fixture&model_id=invalid', None),
    ('POST', '/api/vision/models/fixture/repair', {'path': ''}),
    ('POST', '/api/vision/models/fixture/remove', {'token': 'invalid'}),
    ('POST', '/api/maintenance/retention-preview', {'before': 0}),
    ('POST', '/api/maintenance/archive', {'before': 1, 'token': 'invalid'}),
    ('GET', '/api/local/paths?path=' + 'x' * 4097, None),
])
def test_extracted_routes_validate_before_workstation_access(tmp_path, method, path, body):
    # No lifespan: invalid requests must be rejected before touching a station.
    app = entry.create_app(tmp_path / 'unused.db', serve_frontend=False)
    response = TestClient(app).request(method, path, json=body)
    assert response.status_code == 422
    assert response.headers['cache-control'] == 'no-store'
    assert not hasattr(app.state, 'station')
    assert not (tmp_path / 'unused.db').exists()


@pytest.mark.parametrize('second_remote', [False, True], ids=['remote-and-local', 'two-remotes'])
def test_simultaneous_apps_isolate_dependencies_mutations_and_lifespan(tmp_path, monkeypatch, second_remote):
    access_a = RemoteAccess('a' * 48, 'http://testserver', 'alpha')
    access_b = RemoteAccess('b' * 48, 'http://testserver', 'beta') if second_remote else None
    app_a = entry.create_app(tmp_path / 'alpha/evidence.db', False, access_a)
    app_b = entry.create_app(tmp_path / 'beta/evidence.db', False, access_b)
    with TestClient(app_a) as client_a:
        client_a.headers.update({'Authorization': 'Bearer ' + access_a.token, 'X-Spark-Actor': 'alice'})
        station_a = app_a.state.station
        with TestClient(app_b) as client_b:
            client_b.headers['X-Spark-Actor'] = 'bob'
            if access_b:
                client_b.headers['Authorization'] = 'Bearer ' + access_b.token
            station_b = app_b.state.station
            assert station_a is not station_b
            for app, station, access, identity in [(app_a, station_a, access_a, 'alpha'),
                                                    (app_b, station_b, access_b, 'beta' if access_b else 'local')]:
                request = Request({'type': 'http', 'app': app, 'headers': []})
                assert deps.station(request) is station
                assert deps.path_access(request) is app.state.path_access
                assert deps.remote_config(request) is access
                assert deps.station_id(request) == identity
            assert app_a.state.path_access is not app_b.state.path_access
            assert client_a.get('/api/health').json()['station_id'] == 'alpha'
            assert client_b.get('/api/health').json()['station_id'] == ('beta' if access_b else 'local')
            before_b = client_b.get('/api/state').json()
            assert client_a.post('/api/scenario', json={'scenario': 'focus_change'}).status_code == 200
            assert client_a.post('/api/capture', json={'action': 'sample'}).status_code == 200
            assert client_a.get('/api/state').json()['frame_count'] == before_b['frame_count'] + 1
            assert client_b.get('/api/state').json()['frame_count'] == before_b['frame_count']
            assert station_b.scenario == 'none'
            assert client_a.delete('/api/baseline').json() == {'ok': True}
            assert client_a.get('/api/images/baseline').status_code == 404
            assert client_b.get('/api/images/baseline').status_code == 200
            assert client_a.post('/api/baseline', json={'count': 10, 'note': 'alpha only'}).status_code == 200
            assert client_a.get('/api/baselines').json()[-1]['payload']['operator_note'] == 'alpha only'
            assert client_b.get('/api/baselines').json() == station_b.monitor.store.events(
                station_b.monitor.session, kind='baseline')
            assert client_a.get('/api/workflow').json()['session'] == station_a.monitor.session
            assert client_b.get('/api/workflow').json()['session'] == station_b.monitor.session
            assert client_a.post('/api/line-control/stop').json()['last_command']['actor'] == 'gateway:alice'
            assert client_b.get('/api/state').json()['line_control']['state'] == 'running'
            assert client_b.post('/api/line-control/stop').json()['last_command']['actor'] == (
                'gateway:bob' if access_b else 'local-operator')
            assert client_a.get('/api/line-control/history').json()['items'][0]['station_id'] == 'alpha'
            assert client_b.get('/api/line-control/history').json()['items'][0]['station_id'] == (
                'beta' if access_b else 'local')
            root_a = app_a.state.path_access.root
            root_a.mkdir()
            source = root_a / 'fixture.mp4'
            source.write_bytes(b'path boundary fixture')
            assert app_a.state.path_access.checked(source) == source
            # Capture the checked path without opening a camera or real video.
            selected = []
            station_b.open_source = lambda *args: selected.append(args)
            result = client_b.post('/api/source', json={'mode': 'video', 'video': str(source)})
            assert result.status_code == (403 if access_b else 200)
            assert bool(selected) is (not second_remote)
            assert client_a.post('/api/model/configure', json={'name': 'spark-drift:4b-q4'}).status_code == 200
            assert station_a.models.name == 'spark-drift:4b-q4'
            assert station_b.models.name == 'spark-drift:1.7b-q4'
            task = station_a.models.tasks.begin('check', station_a.models.name)
            station_a.models.tasks.update(task, status='failed', error='alpha only', finished=time.time())
            assert client_a.get('/api/model/tasks/' + task).json()['error'] == 'alpha only'
            missing = client_b.get('/api/model/tasks/' + task)
            assert missing.status_code == 400 and missing.json() == {'detail': '模型任务不存在'}
            assert not station_b.models.tasks.snapshot()
            station_a.models.runtime.log_path = tmp_path / 'alpha-model.log'
            station_a.models.runtime.log_path.write_text('alpha log only')
            assert client_a.get('/api/model/logs').json()['text'] == 'alpha log only'
            assert client_b.get('/api/model/logs').json()['text'] == ''

            recipe, _, weight = fixture_recipe(root_a)
            monkeypatch.setattr('src.inspection.vision_model.WEIGHTS_SHA256', weight)
            imported = client_a.post('/api/vision/models/import', json={'path': str(recipe), 'name': 'alpha only'})
            assert imported.status_code == 200, imported.text
            model_id = imported.json()['id']
            assert client_a.get('/api/vision/models').json()['assets'][0]['id'] == model_id
            assert client_b.get('/api/vision/models').json()['assets'] == []
            assert client_b.get(f'/api/vision/models/{model_id}/removal-preview').status_code == 400
            preview = client_a.get(f'/api/vision/models/{model_id}/removal-preview')
            assert preview.status_code == 200
            removed = client_a.post(f'/api/vision/models/{model_id}/remove', json={'token': preview.json()['token']})
            assert removed.status_code == 200, removed.text
            assert client_a.get('/api/vision/models').json()['assets'] == []
            assert client_b.get('/api/vision/models').json()['retired'] == []
            retirement = removed.json()['retirement_id']
            assert client_b.post(f'/api/vision/models/retired/{retirement}/restore').status_code == 400
            restored = client_a.post(f'/api/vision/models/retired/{retirement}/restore')
            assert restored.status_code == 200 and restored.json()['id'] == model_id

            class Runtime:
                producer = {'provenance': 'synthetic_fixture'}
                closed = False
                def __init__(self, root, timeout):
                    self.id = model_id
                def state(self): return {'status': 'ready', 'id': self.id}
                def close(self): self.closed = True
            monkeypatch.setattr('src.inspection.runtime.VisionRuntime', Runtime)
            connected = client_a.post('/api/vision/connect', json={'model_id': model_id})
            assert connected.status_code == 200, connected.text
            runtime = station_a.monitor.vision
            assert station_b.monitor.vision is None
            assert client_b.delete('/api/vision').json() == {'status': 'disabled'}
            assert station_a.monitor.vision is runtime and not runtime.closed
            assert client_a.delete('/api/vision').json() == {'status': 'disabled'}
            assert runtime.closed and station_a.monitor.vision is None
            assert client_a.post('/api/baseline', json={'count': 10}).status_code == 200

            station_a.monitor.store.append(station_a.monitor.session, 'router_fixture', 1, {'owner': 'alpha'})
            for client, station, identity in [(client_a, station_a, 'alpha'),
                                               (client_b, station_b, 'beta' if access_b else 'local')]:
                exported = client.get('/api/export')
                assert exported.status_code == 200
                assert exported.headers['content-disposition'] == 'attachment; filename="spark-evidence.json"'
                assert exported.json()['session'] == station.monitor.session
                assert exported.json()['station_id'] == identity
                markers = [event for event in exported.json()['events'] if event['kind'] == 'router_fixture']
                assert bool(markers) is (client is client_a)
                assert client.get('/api/maintenance/storage').json()['events'] == station.monitor.store.count(
                    station.monitor.session)
                diagnostics = client.get('/api/model/diagnostics')
                assert diagnostics.status_code == 200
                assert diagnostics.headers['content-disposition'] == 'attachment; filename="spark-model-diagnostics.json"'
                assert diagnostics.json()['model']['name'] == station.models.name
                diagnostics = client.get('/api/diagnostics')
                assert diagnostics.status_code == 200
                assert diagnostics.headers['content-disposition'] == 'attachment; filename="spark-workstation-diagnostics.json"'
                assert diagnostics.json()['review_model']['model']['name'] == station.models.name
            assert client_a.get('/api/health', headers={'Authorization': 'Bearer ' + 'b' * 48}).status_code == 401
            assert client_b.get('/api/health', headers={'Authorization': 'Bearer ' + 'a' * 48}).status_code == (
                401 if access_b else 200)
        assert station_b.stop.is_set() and not station_b.thread.is_alive()
        assert station_b.line_control.closed
        assert not station_a.stop.is_set() and station_a.thread.is_alive()
        assert client_a.get('/api/state').json()['station']['id'] == 'alpha'
        assert client_a.post('/api/capture', json={'action': 'sample'}).status_code == 200
    assert station_a.stop.is_set() and not station_a.thread.is_alive()
    assert station_a.line_control.closed


@pytest.mark.parametrize('outcome', ['succeeded', 'failed', 'cancelled'])
def test_model_pending_response_and_durable_async_terminal_state(tmp_path, monkeypatch, outcome):
    entered, release = threading.Event(), threading.Event()
    def preflight(size, executable, cancel):
        entered.set()
        assert release.wait(5)
        management.check_cancel(cancel)
        if outcome == 'failed':
            raise RuntimeError('preflight fixture failed')
        return {'ready': False, 'weight_verified': False}
    monkeypatch.setattr(management, 'preflight', preflight)
    database = tmp_path / 'tasks.db'
    with TestClient(entry.create_app(database, False)) as client:
        try:
            response = client.post('/api/model/check')
            assert response.status_code == 202
            assert response.headers['cache-control'] == 'no-store'
            task = response.json()['task_id']
            assert response.json() == {'status': 'pending', 'operation': 'check', 'task_id': task}
            assert entered.wait(5)
            running = client.get('/api/model/tasks/' + task).json()
            assert running['status'] == 'running' and running['finished'] is None
            assert client.post('/api/model/configure', json={}).status_code == 409
            assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
            if outcome == 'cancelled':
                assert client.post('/api/model/cancel').json() == {'ok': True}
                assert client.get('/api/model/tasks/' + task).json()['status'] == 'cancelling'
        finally:
            release.set()
        manager = client.app.state.station.models
        manager.worker.join(5)
        assert not manager.worker.is_alive()
        terminal = client.get('/api/model/tasks/' + task).json()
        assert terminal['status'] == outcome and terminal['finished']
        assert bool(terminal['error']) is (outcome != 'succeeded')
        assert manager.operation is None
    # Reading a completed task after restart never launches it again.
    with TestClient(entry.create_app(database, False)) as client:
        assert client.get('/api/model/tasks/' + task).json() == terminal
        assert client.app.state.station.models.worker is None


@pytest.mark.parametrize('failure', [False, True])
def test_maintenance_barrier_covers_all_extracted_write_groups_and_releases(tmp_path, monkeypatch, failure):
    entered, release = threading.Event(), threading.Event()
    def compact(store):
        entered.set()
        assert release.wait(5)
        if failure:
            raise RuntimeError('compact fixture failed')
        return {'fixture': 'compacted'}
    monkeypatch.setattr(maintenance, 'compact_store', compact)
    with TestClient(entry.create_app(tmp_path / 'barrier.db', False)) as client:
        station = client.app.state.station
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(client.post, '/api/maintenance/compact')
            try:
                assert entered.wait(5)
                assert station.maintenance_busy and station.write_requests == 1
                for method, path, body in [('POST', '/api/model/configure', {}),
                                            ('DELETE', '/api/vision', None),
                                            ('POST', '/api/maintenance/backup', None)]:
                    response = client.request(method, path, json=body)
                    assert response.status_code == 409
                    assert response.json() == {'detail': '存储维护进行中，请等待完成后再操作'}
                for path in ['/api/model/logs', '/api/vision/models', '/api/maintenance/storage']:
                    assert client.get(path).status_code == 200
                assert station.maintenance_busy and station.write_requests == 1
            finally:
                release.set()
            response = pending.result(timeout=5)
        assert response.status_code == (409 if failure else 200)
        assert response.json() == ({'detail': 'compact fixture failed'} if failure else {'fixture': 'compacted'})
        assert not station.maintenance_busy and station.write_requests == 0
        assert client.post('/api/model/configure', json={}).status_code == 200
        assert client.delete('/api/vision').json() == {'status': 'disabled'}


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_shutdown_keeps_local_controller_header_contract(tmp_path, monkeypatch, remote_enabled):
    timers = []
    class Timer:
        def __init__(self, interval, callback):
            self.interval, self.callback = interval, callback
            timers.append(self)
        def start(self):
            self.started = True
    monkeypatch.setattr(monitoring.threading, 'Timer', Timer)
    monkeypatch.setenv('SPARK_APP_TOKEN', 'owned-controller-token')
    access = RemoteAccess('a' * 48, 'http://testserver', 'alpha') if remote_enabled else None
    client = TestClient(entry.create_app(tmp_path / 'unused.db', False, access))
    if access:
        client.headers['Authorization'] = 'Bearer ' + access.token
    wrong = {'Authorization': 'Bearer owned-controller-token'} if access else {
        'X-Spark-Controller-Token': 'owned-controller-token'}
    assert client.post('/api/runtime/shutdown', headers=wrong).status_code in (401, 403)
    headers = {'X-Spark-Controller-Token': 'owned-controller-token'} if access else {
        'Authorization': 'Bearer owned-controller-token'}
    assert client.post('/api/runtime/shutdown', headers={**headers, 'Origin': 'http://testserver'}).status_code == 403
    assert not timers
    response = client.post('/api/runtime/shutdown', headers=headers)
    assert response.status_code == 200 and response.json() == {'status': 'stopping'}
    assert len(timers) == 1 and timers[0].interval == .2
    assert timers[0].daemon and timers[0].started


def test_inspection_import_in_clean_process_has_no_detector_exports():
    code = '''
import importlib.util
from pathlib import Path
import sys
import src.inspection as inspection
removed = {'BaseDetector', 'DetectorType', 'DetectionResult', 'TemplateMatchingDetector',
           'EdgeDetector', 'ColorDetector', 'create_detector'}
assert not removed.intersection(inspection.__all__)
assert all(not hasattr(inspection, name) for name in removed)
assert all(hasattr(inspection, name) for name in inspection.__all__)
assert 'src.inspection.detector' not in sys.modules
assert importlib.util.find_spec('src.inspection.detector') is None
assert not Path(inspection.__file__).with_name('detector.py').exists()
assert inspection.create_camera and inspection.create_simulator
'''
    subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], check=True)
