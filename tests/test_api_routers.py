"""Router extraction contracts: mounting, app ownership and clean package imports."""

from pathlib import Path
import re
import subprocess
import sys

from fastapi import Request
from fastapi.testclient import TestClient
import pytest
from starlette.routing import Match

from compatibility_fixtures import API_ROUTES
from src.api import app as entry
from src.api import deps
from src.api.routers import baseline, line_control, monitoring
from src.remote_access import RemoteAccess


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
    }
    for module, paths in expected.items():
        assert {route.path for route in module.router.routes} == paths
        for route in module.router.routes:
            mounted = [r for r in app.routes if getattr(r, 'methods', None) == route.methods and r.path == route.path]
            assert len(mounted) == 1
            assert mounted[0] is not route
            assert mounted[0].endpoint is route.endpoint
            assert mounted[0].endpoint.__module__ == module.__name__
    assert sum(len(module.router.routes) for module in expected) == 17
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
])
def test_command_imports_remain_the_same_model(name, module):
    assert getattr(entry, name) is getattr(module, name)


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
def test_simultaneous_apps_isolate_dependencies_mutations_and_lifespan(tmp_path, second_remote):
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
