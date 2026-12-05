"""Router extraction contracts: mounting, app ownership and clean package imports."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import ast
import json
from pathlib import Path
import re
import shutil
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
from src.api import commands, deps, route_catalog
from src.api.routers import acquisition, baseline, datasets_eval, hard_cases, line_control, llm, maintenance, monitoring, review, vision
from src.llm import management
from src.remote_access import RemoteAccess
from test_datasets import dataset_manifest
from test_model_assets import fixture_recipe
from test_review_study import pack
from wave5_contracts import (
    WAVE5_ADDITIVE_ROUTES,
    WAVE5_COMPONENT_SCHEMAS,
    WAVE5_LAB_ADDITIVE_ROUTES,
    WAVE5_OPTIONAL_REQUEST_FIELDS,
    WAVE5_ROUTER_PATHS,
)
from wave6_contracts import (
    WAVE6_ADDITIVE_ROUTES,
    WAVE6_COMPONENT_SCHEMAS,
    WAVE6_LAB_ADDITIVE_ROUTES,
    WAVE6_ROUTER_PATHS,
)
from wave7_contracts import (
    WAVE7_ADDITIVE_ROUTES,
    WAVE7_COMPONENT_SCHEMAS,
    WAVE7_LAB_ADDITIVE_ROUTES,
    WAVE7_ROUTER_PATHS,
)


@pytest.fixture(autouse=True)
def no_remote_environment(monkeypatch):
    monkeypatch.setattr(RemoteAccess, 'from_environment', classmethod(lambda cls: None))


def test_app_contains_only_factory_infrastructure_and_local_access_handler():
    tree = ast.parse(Path(entry.__file__).read_text(encoding='utf-8'))
    definitions = [node for node in ast.walk(tree)
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    assert {node.name for node in definitions} == {
        'create_app', 'lifespan', 'local_access', 'local_origin',
        'invalid_value', 'invalid_state', 'unavailable_storage', 'begin_write', 'end_write',
    }
    http_methods = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'api_route'}
    handlers = [(node.name, decorator.func.attr, ast.literal_eval(decorator.args[0]))
                for node in definitions for decorator in node.decorator_list
                if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in http_methods]
    assert handlers == [('local_access', 'get', '/api/access')]


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_domain_routers_mounted_once_before_frontend_without_shadowing(tmp_path, monkeypatch, remote_enabled):
    dist = tmp_path / 'frontend/dist'
    dist.mkdir(parents=True)
    (dist / 'index.html').write_text('frontend fixture', encoding='utf-8')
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
        acquisition: {'/api/acquisition/preview', '/api/acquisition/preview/image',
                      '/api/acquisition/batches', '/api/acquisition/batches/{batch_id}',
                      '/api/acquisition/batches/{batch_id}/samples',
                      '/api/acquisition/batches/{batch_id}/samples/{sample_id}',
                      '/api/acquisition/batches/{batch_id}/samples/{sample_id}/image',
                      '/api/acquisition/batches/{batch_id}/publish', '/api/datasets', '/api/datasets/import',
                      '/api/datasets/{dataset_id}', '/api/datasets/{dataset_id}/images/{index}',
                      '/api/inspection-results/import', '/api/datasets/{dataset_id}/inspection-results',
                      '/api/inspection-results/{result_id}'},
        datasets_eval: {'/api/composition/preflight', '/api/composition/publish', '/api/replay',
                        '/api/replay/export', '/api/replays', '/api/sessions/{session}/replay',
                        '/api/sessions/{session}/evaluation', '/api/evaluation/compare',
                        '/api/review-studies', '/api/review-studies/import', '/api/review-studies/{report_id}',
                        '/api/review-studies/{report_id}/cards', '/api/review-studies/{report_id}/ratings'},
        review: {'/api/sessions', '/api/inbox', '/api/sessions/{session}/incidents',
                 '/api/sessions/{session}/incidents/{event_id}',
                 '/api/sessions/{session}/incidents/{event_id}/assessment',
                 '/api/sessions/{session}/incidents/{event_id}/review'},
    }
    for module, paths in expected.items():
        assert {route.path for route in module.router.routes} == paths
        for route in module.router.routes:
            mounted = [r for r in app.routes if getattr(r, 'methods', None) == route.methods and r.path == route.path]
            assert len(mounted) == 1
            assert mounted[0] is not route
            assert mounted[0].endpoint is route.endpoint
            assert mounted[0].endpoint.__module__ == module.__name__
    grouped = Counter((method, route.path) for module in expected for route in module.router.routes
                      for method in route.methods)
    assert len(grouped) == 81 and set(grouped.values()) == {1}
    assert grouped == Counter(pair for pair in API_ROUTES if pair[1] != '/api/access')
    additive_router_paths = {**WAVE5_ROUTER_PATHS, **WAVE6_ROUTER_PATHS, **WAVE7_ROUTER_PATHS}
    additive_routes = (*WAVE5_ADDITIVE_ROUTES, *WAVE6_ADDITIVE_ROUTES, *WAVE7_ADDITIVE_ROUTES)
    wave5_modules = {
        module.__name__.rsplit('.', 1)[-1]: module
        for module in route_catalog.DOMAIN_ROUTERS
        if module.__name__.rsplit('.', 1)[-1] in additive_router_paths
    }
    assert set(wave5_modules) == set(additive_router_paths)
    for mod_name, module in wave5_modules.items():
        assert {route.path for route in module.router.routes} == additive_router_paths[mod_name]
        for route in module.router.routes:
            mounted_w5 = [r for r in app.routes if getattr(r, 'methods', None) == route.methods and r.path == route.path]
            assert len(mounted_w5) == 1
            assert mounted_w5[0] is not route
            assert mounted_w5[0].endpoint is route.endpoint
            assert mounted_w5[0].endpoint.__module__ == module.__name__
    grouped_wave5 = Counter(
        (method, route.path)
        for module in wave5_modules.values()
        for route in module.router.routes
        for method in route.methods
    )
    assert grouped_wave5 == Counter(additive_routes)
    mounted = Counter((method, route.path) for route in app.routes for method in getattr(route, 'methods', ())
                      if route.path.startswith('/api/'))
    assert set(mounted.values()) == {1}
    assert all(mounted[pair] == 1 for pair in grouped)
    assert all(mounted[pair] == 1 for pair in grouped_wave5)
    model_routes = [route.path for route in app.routes if getattr(route, 'path', '').startswith('/api/model/')]
    assert model_routes[-1] == '/api/model/{action}'
    assert llm.router.routes[-1].path == '/api/model/{action}'
    assert app.routes[-1].name == 'frontend'
    # Check first-match resolution across the entire frozen + additive inventory, including
    # static model actions ahead of /api/model/{action} and frontend's catch-all.
    for method, template in list(API_ROUTES) + list(additive_routes):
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
    ('CaptureAnnotation', acquisition), ('CaptureBatchCommand', acquisition), ('SavePreviewCommand', acquisition),
    ('ReviewStudyImport', datasets_eval), ('ReplayCommand', datasets_eval),
    ('CompositionCommand', datasets_eval), ('PublishCompositionCommand', datasets_eval), ('Ratings', datasets_eval),
    ('AssessmentCommand', review), ('ReviewCommand', review),
])
def test_command_imports_remain_the_same_model(name, module):
    assert getattr(entry, name) is getattr(module, name)


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_openapi_equals_complete_pre_extraction_contract(tmp_path, remote_enabled):
    # Captured before extraction; never derive the expected schema from current
    # handlers. Remote mode changes only the three access paths in this baseline.
    fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('api_openapi_slice7.json').read_text(encoding='utf-8'))
    expected = fixture['local']
    if remote_enabled:
        expected['paths'] = {path: spec for path, spec in expected['paths'].items()
                             if not path.startswith('/api/access')}
        expected['paths'].update(fixture['remote_access_paths'])
    access = RemoteAccess('a' * 48, 'http://testserver', 'alpha') if remote_enabled else None
    app_a = entry.create_app(tmp_path / 'alpha.db', False, access)
    app_b = entry.create_app(tmp_path / 'beta.db', False, access)
    def root_contract(app):
        schema = json.loads(json.dumps(app.openapi()))
        lab_ops = {
            (method.upper(), path)
            for path, methods in schema['paths'].items()
            if path.startswith('/api/lab/')
            for method in methods
        }
        assert {pair for pair in (*WAVE5_LAB_ADDITIVE_ROUTES, *WAVE6_LAB_ADDITIVE_ROUTES, *WAVE7_LAB_ADDITIVE_ROUTES)} <= lab_ops
        schema['paths'] = {path: value for path, value in schema['paths'].items()
                           if not path.startswith('/api/lab/')}
        for method, path in (*WAVE5_ADDITIVE_ROUTES, *WAVE6_ADDITIVE_ROUTES, *WAVE7_ADDITIVE_ROUTES):
            assert path in schema['paths'], f'missing additive OpenAPI path: {path}'
            lower = method.lower()
            assert lower in schema['paths'][path], f'missing additive OpenAPI method: {method} {path}'
            schema['paths'][path].pop(lower)
            if not schema['paths'][path]:
                schema['paths'].pop(path)
        components = schema['components']['schemas']
        for model_name, field_names in WAVE5_OPTIONAL_REQUEST_FIELDS.items():
            assert model_name in components, f'missing request schema: {model_name}'
            props = components[model_name]['properties']
            required = set(components[model_name].get('required', ()))
            for field_name in field_names:
                assert field_name in props, f'missing Wave 5 optional field: {model_name}.{field_name}'
                assert field_name not in required, f'optional field became required: {model_name}.{field_name}'
                props.pop(field_name)
        # Remove ONLY explicitly registered Lab and additive schemas; unreviewed schemas fail equality.
        for schema_name in ('LabCaptureCommand', *WAVE5_COMPONENT_SCHEMAS, *WAVE6_COMPONENT_SCHEMAS, *WAVE7_COMPONENT_SCHEMAS):
            assert schema_name in components, f'missing declared component schema: {schema_name}'
            components.pop(schema_name)
        return schema
    assert root_contract(app_a) == expected
    assert root_contract(app_b) == expected
    assert app_a.openapi() is not app_b.openapi()
    for route_a in app_a.routes:
        if getattr(route_a, 'path', '').startswith('/api/'):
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
    ('GET', '/api/acquisition/preview/image?token=invalid', None),
    ('POST', '/api/acquisition/batches', {'name': ''}),
    ('POST', '/api/acquisition/batches', {'name': 'fixture', 'extra': True}),
    ('POST', '/api/acquisition/batches/fixture/samples',
     {'token': 'invalid', 'origin': 'synthetic', 'split': 'evaluation'}),
    ('PATCH', '/api/acquisition/batches/fixture/samples/fixture',
     {'split': 'evaluation', 'conditions': {'capture_source': 'reserved'}}),
    ('POST', '/api/datasets/import', {'path': ''}),
    ('GET', '/api/datasets/fixture/images/invalid', None),
    ('POST', '/api/inspection-results/import', {'path': ''}),
    ('POST', '/api/composition/preflight', {}),
    ('POST', '/api/composition/publish', {}),
    ('POST', '/api/replay', {'dataset_id': 'invalid'}),
    ('POST', '/api/replay', {'dataset_id': 'a' * 64, 'result_id': 'invalid'}),
    ('GET', '/api/evaluation/compare?left=&right=fixture', None),
    ('POST', '/api/review-studies/import', {'path': ''}),
    ('POST', '/api/review-studies/import', {'path': '/unused', 'ratings_path': ''}),
    ('POST', '/api/review-studies/fixture/ratings', {}),
    ('GET', '/api/sessions?limit=101', None),
    ('GET', '/api/sessions?offset=-1', None),
    ('GET', '/api/inbox?before=0', None),
    ('GET', '/api/sessions/fixture/incidents?limit=201', None),
    ('GET', '/api/sessions/fixture/incidents?status=unknown', None),
    ('GET', '/api/sessions/fixture/incidents?frame=-1', None),
    ('GET', '/api/sessions/fixture/incidents?baseline_generation=0', None),
    ('POST', '/api/sessions/fixture/incidents/1/assessment', {'outcome': 'false_alarm', 'note': ''}),
    ('POST', '/api/sessions/fixture/incidents/1/review', {'context': 'x' * 2001}),
    ('POST', '/api/forecasting/configure', {'bucket_seconds': 15}),
    ('POST', '/api/forecasting/configure', {'horizons': [3, 1]}),
    ('POST', '/api/lab/forecasting/backtests', {'dataset_id': 'invalid'}),
    ('GET', '/api/lab/forecasting/backtests?limit=101', None),
    ('GET', '/api/lab/forecasting/backtests/INVALID!', None),
    ('GET', '/api/lab/forecasting/reports/not64hex', None),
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
                request = Request({'type': 'http', 'app': app, 'headers': [], 'path': '/api/state'})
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


def test_data_replay_study_and_incident_routes_isolate_remote_and_local_apps(tmp_path, dataset_manifest, pack):
    access = RemoteAccess('a' * 48, 'http://testserver', 'alpha')
    app_a = entry.create_app(tmp_path / 'alpha/evidence.db', False, access)
    app_b = entry.create_app(tmp_path / 'beta/evidence.db', False)
    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        client_a.headers['Authorization'] = 'Bearer ' + access.token
        station_a, station_b = app_a.state.station, app_b.state.station
        root = app_a.state.path_access.root
        root.mkdir()
        shutil.copytree(dataset_manifest.parent, root / 'input')
        study_path = root / 'study.json'
        study_path.write_text(json.dumps(pack))

        batch = client_a.post('/api/acquisition/batches', json={'name': 'alpha only'})
        assert batch.status_code == 200
        assert client_b.get('/api/acquisition/batches').json() == []
        assert station_a.acquisition_revision == station_b.acquisition_revision + 1
        preview = client_a.post('/api/acquisition/preview').json()
        params = {'token': preview['token']}
        assert client_a.get('/api/acquisition/preview/image', params=params).status_code == 200
        assert client_b.get('/api/acquisition/preview/image', params=params).status_code == 404

        imported = client_a.post('/api/datasets/import', json={'path': str(root / 'input/manifest.json')})
        assert imported.status_code == 200, imported.text
        dataset_id = imported.json()['id']
        assert client_b.get('/api/datasets').json() == []
        assert client_b.get('/api/datasets/' + dataset_id).status_code == 400
        assert client_a.post('/api/replay', json={'dataset_id': dataset_id}).status_code == 200
        session = station_a.monitor.session
        exported = client_a.get('/api/replay/export')
        assert exported.status_code == 200
        assert exported.headers['content-disposition'] == 'attachment; filename="spark-replay.json"'
        assert exported.json()['session'] == session
        assert client_a.get(f'/api/sessions/{session}/replay').json() == exported.json()
        assert client_a.get(f'/api/sessions/{session}/evaluation').status_code == 200
        assert client_b.get(f'/api/sessions/{session}/evaluation').status_code == 400
        assert client_b.get('/api/replays').json() == [] and station_b.replay is None

        study = client_a.post('/api/review-studies/import', json={'path': str(study_path)})
        assert study.status_code == 200, study.text
        report_id = study.json()['report_sha256']
        assert client_a.get('/api/review-studies/' + report_id).json() == study.json()
        assert client_b.get('/api/review-studies').json() == []
        assert client_b.get('/api/review-studies/' + report_id).status_code == 409

        assert client_a.post('/api/capture', json={'action': 'sample'}).status_code == 200
        with station_a.lock:
            event_id = station_a.monitor.capture_incident()
        url = f'/api/sessions/{session}/incidents/{event_id}'
        assert client_a.get(url).json()['lifecycle'] == {'state': 'bookmark'}
        assert client_a.post(url + '/assessment', json={
            'outcome': 'insufficient_evidence', 'note': 'alpha only',
        }).status_code == 200
        assert client_a.get(url).json()['assessments'][0]['payload']['note'] == 'alpha only'
        assert client_b.get(url).status_code == 404
        assert client_b.get(f'/api/sessions/{session}/incidents?page=true').json()['items'] == []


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
                                            ('POST', '/api/maintenance/backup', None),
                                            ('POST', '/api/acquisition/batches', {'name': 'blocked'}),
                                            ('POST', '/api/replay', {'dataset_id': 'a' * 64}),
                                            ('POST', '/api/sessions/fixture/incidents/1/assessment',
                                             {'outcome': 'false_alarm', 'note': 'blocked'})]:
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
