"""Profile routing, role grants and offline/managed lifecycle boundaries."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import sys

from fastapi.testclient import TestClient
import httpx
import pytest

from src.api.app import create_app
from src.api.profiles import (claim_database, default_port, resolve_database,
                              resolve_profile)
from src.app_runtime import controller_request, start, stop
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft, permitted
from test_datasets import dataset_manifest, import_and_prepare
from test_review_study import pack, annotations


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in ('SPARK_PROFILE', 'SPARK_DATABASE', 'SPARK_REMOTE_TOKEN_FILE', 'SPARK_PUBLIC_ORIGIN'):
        monkeypatch.delenv(key, raising=False)


def routes(app):
    return {(method, r.path) for r in app.routes if getattr(r, 'path', '').startswith('/api/')
            for method in r.methods}


# Independent expected subsets, not calculated with route_available().
LAB_PATHS = {
    '/api/access', '/api/health', '/api/runtime/shutdown', '/api/state', '/api/images/{kind}',
    '/api/baselines', '/api/diagnostics', '/api/local/paths',
    '/api/acquisition/batches', '/api/acquisition/batches/{batch_id}',
    '/api/acquisition/batches/{batch_id}/samples/{sample_id}/image',
    '/api/datasets', '/api/datasets/import', '/api/datasets/{dataset_id}',
    '/api/datasets/{dataset_id}/images/{index}', '/api/inspection-results/import',
    '/api/datasets/{dataset_id}/inspection-results', '/api/inspection-results/{result_id}',
    '/api/composition/preflight', '/api/composition/publish', '/api/replay', '/api/replay/step',
    '/api/replay/export', '/api/replays', '/api/sessions/{session}/replay',
    '/api/sessions/{session}/evaluation', '/api/evaluation/compare',
    '/api/review-studies', '/api/review-studies/import', '/api/review-studies/{report_id}',
    '/api/review-studies/{report_id}/cards', '/api/review-studies/{report_id}/ratings',
    '/api/sessions', '/api/inbox', '/api/sessions/{session}/incidents',
    '/api/sessions/{session}/incidents/{event_id}',
}
OFFLINE_PATHS = {
    '/api/composition/preflight', '/api/composition/publish', '/api/replay', '/api/replay/export',
    '/api/replays', '/api/sessions/{session}/replay', '/api/sessions/{session}/evaluation',
    '/api/evaluation/compare', '/api/review-studies', '/api/review-studies/import',
    '/api/review-studies/{report_id}', '/api/review-studies/{report_id}/cards',
    '/api/review-studies/{report_id}/ratings',
}


def test_route_inventory_and_openapi_are_physically_filtered(tmp_path):
    apps = {p: create_app(tmp_path/p/'evidence.db', False, profile=p)
            for p in ('workstation', 'edge', 'lab')}
    full = routes(apps['workstation'])
    assert len(full) == 82
    assert routes(apps['edge']) == {(m, p) for m, p in full if p not in OFFLINE_PATHS}
    assert {p for _, p in routes(apps['lab'])} == LAB_PATHS
    assert len(routes(apps['lab'])) == len(LAB_PATHS) == 36
    for profile, app in apps.items():
        assert set(app.openapi()['paths']) == {p for _, p in routes(app)}
        assert app.state.profile == profile


@pytest.mark.parametrize('profile,excluded', [
    ('edge', [('POST', '/api/composition/preflight'), ('POST', '/api/review-studies/import'),
              ('GET', '/api/evaluation/compare?left=a&right=b'), ('POST', '/api/replay'),
              ('POST', '/api/replay/step')]),
    ('lab', [('POST', '/api/source'), ('POST', '/api/scenario'), ('POST', '/api/capture'),
             ('POST', '/api/baseline'), ('DELETE', '/api/baseline'),
             ('POST', '/api/acquisition/preview'), ('POST', '/api/acquisition/batches'),
             ('POST', '/api/line-control/stop'), ('POST', '/api/model/start'),
             ('DELETE', '/api/vision'), ('POST', '/api/maintenance/compact')]),
])
def test_browser_cannot_switch_profile_or_restore_missing_routes(tmp_path, profile, excluded):
    with TestClient(create_app(tmp_path/profile/'test.db', False, profile=profile)) as client:
        client.headers.update({'X-Spark-Profile': 'workstation', 'X-Profile': 'workstation'})
        for method, path in excluded:
            assert client.request(method, path, json={}).status_code in (404, 405)
        for endpoint in ('/api/access', '/api/health', '/api/state'):
            result = client.get(endpoint, params={'profile': 'workstation', 'mode': 'workstation'})
            assert result.status_code == 200
            assert result.json()['profile'] == profile


def test_lab_start_read_and_restart_have_zero_capture_side_effects(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Lab must not initialize capture, calibration, controls or workers')
    monkeypatch.setattr('src.api.service.Monitor.open_source', forbidden)
    monkeypatch.setattr('src.api.service.Monitor.calibrate', forbidden)
    monkeypatch.setattr('src.api.service.LineControl', forbidden)
    monkeypatch.setattr('src.api.service.ModelManager.start_health', forbidden)
    monkeypatch.setattr('src.api.service.Workstation._loop', forbidden)
    database = tmp_path/'lab'/'lab.db'
    for _ in range(2):
        with TestClient(create_app(database, False, profile='lab')) as client:
            s = client.app.state.station
            for path in ('/api/access', '/api/health', '/api/state', '/api/sessions',
                         '/api/datasets', '/api/acquisition/batches', '/api/baselines', '/api/replays'):
                assert client.get(path).status_code == 200
            assert client.get('/api/state').json()['source'] == 'offline'
            assert not s.thread.is_alive() and not s.models.health_thread.is_alive()
            assert s.monitor.camera is None and s.monitor.baseline is None
            assert s.line_control is None and s.monitor.frame_count == 0
            assert s.monitor.store.sessions() == []
            with s.monitor.store.connect() as db:
                assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == 0
            with pytest.raises(RuntimeError, match='固定回放'): s.sample()
            with pytest.raises(RuntimeError, match='禁止'): s.open_source('synthetic', 0, None)
            assert client.post('/api/replay/step').status_code == 409


def test_lab_composition_fixed_replay_evaluation_and_study(tmp_path, dataset_manifest, pack):
    # Fixture packs contain fake inference and synthetic pixels, never real acceptance.
    report_path = tmp_path/'study.json'
    report_path.write_text(json.dumps(pack), encoding='utf-8')
    database = tmp_path/'lab'/'lab.db'
    with TestClient(create_app(database, False, profile='lab')) as client:
        dataset_id = import_and_prepare(client, dataset_manifest)
        manifest = client.get(f'/api/datasets/{dataset_id}').json()
        payload = {'name': 'Offline composition', 'selections': [
            {'kind': 'dataset', 'source_id': dataset_id, 'sample_id': s['id'], 'split': s['split']}
            for s in manifest['samples']]}
        checked = client.post('/api/composition/preflight', json=payload)
        assert checked.status_code == 200, checked.text
        published = client.post('/api/composition/publish', json={
            **payload, 'checked_sha256': checked.json()['checked_sha256']})
        assert published.status_code == 200, published.text
        exports = []
        for _ in range(2):
            assert client.post('/api/replay', json={'dataset_id': published.json()['id']}).status_code == 200
            state = client.get('/api/state').json()
            assert state['frame_count'] == 0 and not state['running']
            for position in range(state['replay']['total']):
                step = client.post('/api/replay/step')
                assert step.status_code == 200, step.text
                assert step.json()['position'] == position + 1
            assert client.post('/api/replay/step').status_code == 409
            exported = client.get('/api/replay/export')
            assert 'attachment' in exported.headers['content-disposition']
            exports.append(exported.json())
            session = exports[-1]['session']
            evaluation = client.get(f'/api/sessions/{session}/evaluation')
            assert evaluation.status_code == 200, evaluation.text
            assert client.app.state.station.monitor.camera is None
            assert not client.app.state.station.thread.is_alive()
        assert exports[0]['results_sha256'] == exports[1]['results_sha256']
        compare = client.get('/api/evaluation/compare', params={
            'left': exports[0]['session'], 'right': exports[1]['session']})
        assert compare.status_code == 200, compare.text
        imported = client.post('/api/review-studies/import', json={'path': str(report_path)})
        assert imported.status_code == 200, imported.text
        report_id = imported.json()['report_sha256']
        assert len(client.get('/api/review-studies').json()) == 1
        assert client.get(f'/api/review-studies/{report_id}').status_code == 200
        assert client.get(f'/api/review-studies/{report_id}/cards').status_code == 200
        rated = client.post(f'/api/review-studies/{report_id}/ratings', json=annotations(pack))
        assert rated.status_code == 200, rated.text
    with TestClient(create_app(database, False, profile='lab')) as client:
        assert client.app.state.station.monitor.frame_count == 0
        assert client.app.state.station.monitor.baseline is None
        assert client.get(f'/api/sessions/{exports[-1]["session"]}/replay').json() == exports[-1]
        assert len(client.get('/api/replays').json()) == 3  # prepared initial replay retained too
        assert len(client.get('/api/review-studies').json()) == 2


@pytest.mark.parametrize('profile', ['workstation', 'edge', 'lab'])
@pytest.mark.parametrize('role', ['viewer', 'operator', 'admin'])
def test_remote_capabilities_follow_current_account_and_route_authorization(tmp_path, profile, role):
    access = RemoteAccess('k'*48, 'http://testserver', 'station', tmp_path/'accounts.db')
    access.identity.save_user(UserDraft(username='keeper', password='keeper-password-long', role='admin'))
    access.identity.save_user(UserDraft(username='user', password='test-password-long', role=role))
    with TestClient(create_app(tmp_path/profile/'test.db', False, access, profile=profile)) as client:
        unauthenticated = client.get('/api/access').json()
        assert unauthenticated['profile'] == profile and not unauthenticated['authenticated']
        assert all(not grant for module in unauthenticated['capabilities'].values() for grant in module.values())
        login = client.post('/api/access/login', json={'username': 'user', 'password': 'test-password-long'})
        assert login.status_code == 200, login.text
        result = client.get('/api/access').json()
        caps = result['capabilities']
        mounted = routes(client.app)
        for module, route in client.app.state.capability_routes:
            for method in route.methods:
                concrete = route.path.replace('{session}', 's').replace('{event_id}', '1')
                assert caps[module][route.name] == (
                    route.path != '/api/runtime/shutdown' and (method, route.path) in mounted
                    and permitted(role, method, concrete))
        assert client.get('/api/state').json()['capabilities'] == caps
        assert caps['maintenance']['diagnostics']
        assert caps['acquisition']['acquisition_preview'] == (profile != 'lab' and role != 'viewer')
        assert caps['llm']['model_policy'] == (profile != 'lab' and role == 'admin')
        assert caps['maintenance']['compact'] == (profile != 'lab' and role == 'admin')
        assert caps['lab_replay']['replay_step'] == (profile == 'lab' and role != 'viewer')
        if role == 'operator':
            assert client.post('/api/model/policy', json={}).status_code == 403
            assert client.post('/api/maintenance/compact').status_code == 403
            if profile != 'lab':
                assert client.post('/api/acquisition/preview').status_code == 200
        # Revoking the account removes its previous grants immediately.
        access.identity.save_user(UserDraft(username='user', role=role, enabled=False, revision=1))
        revoked = client.get('/api/access').json()
        assert not revoked['authenticated']
        assert all(not grant for module in revoked['capabilities'].values() for grant in module.values())


def test_profile_selection_and_default_paths_are_server_owned(tmp_path, monkeypatch):
    from src.api import profiles
    monkeypatch.setattr(profiles, 'DEFAULT_DATABASE', tmp_path/'production'/'drift_monitor.db')
    monkeypatch.setattr(profiles, 'LAB_DATABASE', tmp_path/'lab'/'lab.db')
    assert resolve_profile() == 'workstation'
    assert default_port('lab') == 8502 and default_port('edge') == 8501
    assert resolve_database(None, 'lab') == tmp_path/'lab'/'lab.db'
    monkeypatch.setenv('SPARK_PROFILE', 'lab')
    assert create_app(serve_frontend=False).state.profile == 'lab'
    assert create_app(profile='edge', serve_frontend=False).state.profile == 'edge'
    monkeypatch.setenv('SPARK_DATABASE', str(profiles.DEFAULT_DATABASE))
    with pytest.raises(ValueError, match='独立数据目录'): create_app(serve_frontend=False)
    with pytest.raises(ValueError, match='profile'): create_app(profile='browser-choice')


def test_database_domains_reject_reuse_aliases_and_concurrent_claims(tmp_path):
    runtime = tmp_path/'runtime'/'evidence.db'
    assert claim_database(runtime, 'edge') == runtime
    for target in (runtime, runtime.with_name('different.db')):
        with pytest.raises(ValueError, match='禁止共用'): claim_database(target, 'lab')
    lab = tmp_path/'lab'/'lab.db'
    claim_database(lab, 'lab')
    with pytest.raises(ValueError, match='禁止共用'): claim_database(lab, 'edge')
    alias = tmp_path/'alias'
    alias.symlink_to(lab.parent, target_is_directory=True)
    with pytest.raises(ValueError, match='禁止共用'): claim_database(alias/'lab.db', 'edge')
    existing = tmp_path/'unmarked'/'old.db'
    existing.parent.mkdir(); existing.write_bytes(b'original evidence')
    with pytest.raises(ValueError, match='既有数据库'): claim_database(existing, 'lab')
    assert existing.read_bytes() == b'original evidence'
    contested = tmp_path/'race'/'evidence.db'
    def claim(profile):
        try:
            claim_database(contested, profile)
            return profile
        except ValueError:
            return None
    with ThreadPoolExecutor(2) as workers:
        winners = list(workers.map(claim, ('edge', 'lab')))
    assert sum(w is not None for w in winners) == 1


@pytest.mark.parametrize('remote_enabled', [False, True])
def test_real_managed_lab_receipt_port_database_and_profile_isolation(tmp_path, remote_enabled):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    receipt = tmp_path/'receipt.json'
    database = tmp_path/'lab'/'lab.db'
    key = tmp_path/'key'; key.write_text('k'*48)
    remote = ({'mode': 'edge', 'host': '127.0.0.1', 'origin': f'http://127.0.0.1:{port}',
               'token_file': str(key), 'station_id': 'lab-fixture', 'accounts': None}
              if remote_enabled else None)
    headers = {'Authorization': 'Bearer ' + key.read_text()} if remote else {}
    try:
        first = start(receipt, port, database, api_only=True, profile='lab', remote_config=remote)
        assert first['status'] == 'running' and first['profile'] == 'lab'
        assert start(receipt, port, database, api_only=True, profile='lab', remote_config=remote)['instance'] == first['instance']
        state = httpx.get(first['url']+'/api/state', headers=headers, trust_env=False).json()
        assert state['profile'] == 'lab' and state['frame_count'] == 0 and state['source'] == 'offline'
        with pytest.raises(ValueError, match='profile'):
            start(receipt, port, tmp_path/'runtime'/'evidence.db', api_only=True, profile='edge', remote_config=remote)
        record = json.loads(receipt.read_text())
        with pytest.raises(ValueError, match='profile'):
            controller_request({**record, 'profile': 'edge'}, 'stop')
        with pytest.raises(ValueError, match='数据库'):
            controller_request({**record, 'database': str(tmp_path/'other.db')})
        assert httpx.get(first['url']+'/api/health', headers=headers, trust_env=False).json()['profile'] == 'lab'
        assert stop(receipt, port)['status'] == 'offline'
        with pytest.raises(ValueError, match='禁止共用'):
            start(receipt, port, database, api_only=True, profile='edge')
        second = start(receipt, port, database, api_only=True, profile='lab', remote_config=remote)
        assert second['instance'] != first['instance']
        assert httpx.get(second['url']+'/api/sessions', headers=headers, trust_env=False).json() == []
    finally:
        stop(receipt, port)


def test_workstation_cli_defaults_and_restart_cannot_switch_profile(tmp_path, monkeypatch, capsys):
    from scripts import workstation
    calls = []
    monkeypatch.setattr(workstation, 'status', lambda *a: {'managed': False, 'status': 'offline'})
    monkeypatch.setattr(workstation, 'start', lambda *a, **kw: calls.append((a, kw)) or {'status': 'running'})
    monkeypatch.setattr(sys, 'argv', ['workstation.py', 'start', '--profile', 'lab', '--receipt', str(tmp_path/'receipt')])
    assert workstation.main() == 0
    args, options = calls[0]
    assert args[1] == 8502 and args[2].name == 'lab.db' and options['profile'] == 'lab'
    monkeypatch.setattr(workstation, 'status', lambda *a: {'managed': True, 'profile': 'edge', 'status': 'running'})
    monkeypatch.setattr(workstation, 'stop', lambda *a: pytest.fail('must not stop a different profile during restart'))
    monkeypatch.setattr(sys, 'argv', ['workstation.py', 'restart', '--profile', 'lab', '--receipt', str(tmp_path/'receipt')])
    assert workstation.main() == 1
    assert '显式停止' in capsys.readouterr().err


def test_serve_remote_cli_passes_profile_and_lab_port(tmp_path, monkeypatch):
    import uvicorn
    from scripts import serve_remote
    from src.api import app as entry
    key = tmp_path/'key'; key.write_text('k'*48)
    seen = []
    monkeypatch.setattr(entry, 'create_app', lambda *a, **kw: seen.append(kw) or object())
    monkeypatch.setattr(uvicorn, 'run', lambda app, **kw: seen.append(kw))
    monkeypatch.setattr(sys, 'argv', ['serve_remote.py', 'edge', '--profile', 'lab',
                                    '--origin', 'http://127.0.0.1:8502', '--token-file', str(key)])
    serve_remote.main()
    assert seen[0]['profile'] == 'lab' and seen[1]['port'] == 8502


def test_fleet_cannot_use_edge_or_lab_lifecycle_domains(tmp_path):
    for profile in ('edge', 'lab'):
        with pytest.raises(ValueError, match='Fleet 使用独立应用'):
            start(tmp_path/'receipt.json', 8502, tmp_path/'lab'/'lab.db',
                  api_only=True, profile=profile, remote_config={'mode': 'fleet'})
    assert not (tmp_path/'lab').exists()
