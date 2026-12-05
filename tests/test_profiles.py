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
from src.api.profiles import (claim_database, default_port, lab_database, resolve_database,
                              resolve_profile)
from src.app_runtime import controller_request, start, stop
from src.remote_access import RemoteAccess
from src.remote_identity import UserDraft, permitted
from test_datasets import dataset_manifest, import_and_prepare
from test_review_study import pack, annotations
from wave5_contracts import (
    WAVE5_ADDITIVE_ROUTES,
    WAVE5_LAB_ADDITIVE_ROUTES,
    WAVE5_PROFILE_ROUTES,
)
from wave6_contracts import (
    WAVE6_ADDITIVE_ROUTES,
    WAVE6_LAB_ADDITIVE_ROUTES,
    WAVE6_PROFILE_ROUTES,
)
from wave7_contracts import (
    WAVE7_ADDITIVE_ROUTES,
    WAVE7_LAB_ADDITIVE_ROUTES,
    WAVE7_PROFILE_ROUTES,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in ('SPARK_PROFILE', 'SPARK_DATABASE', 'SPARK_REMOTE_TOKEN_FILE', 'SPARK_PUBLIC_ORIGIN'):
        monkeypatch.delenv(key, raising=False)


def routes(app):
    return {(method, r.path) for r in app.routes if getattr(r, 'path', '').startswith('/api/')
            for method in r.methods}


# The new namespace is independent of the frozen root API.
LAB_PATHS = {
    '/api/lab/state', '/api/lab/images/{kind}', '/api/lab/baselines', '/api/lab/local/paths',
    '/api/lab/acquisition/batches', '/api/lab/acquisition/batches/{batch_id}',
    '/api/lab/acquisition/batches/{batch_id}/samples/{sample_id}/image',
    '/api/lab/datasets', '/api/lab/datasets/import', '/api/lab/datasets/{dataset_id}',
    '/api/lab/datasets/{dataset_id}/images/{index}', '/api/lab/inspection-results/import',
    '/api/lab/datasets/{dataset_id}/inspection-results', '/api/lab/inspection-results/{result_id}',
    '/api/lab/composition/preflight', '/api/lab/composition/publish', '/api/lab/replay',
    '/api/lab/replay/step', '/api/lab/capture', '/api/lab/replay/export', '/api/lab/replays',
    '/api/lab/sessions/{session}/replay', '/api/lab/sessions/{session}/evaluation',
    '/api/lab/evaluation/compare', '/api/lab/review-studies', '/api/lab/review-studies/import',
    '/api/lab/review-studies/{report_id}', '/api/lab/review-studies/{report_id}/cards',
    '/api/lab/review-studies/{report_id}/ratings', '/api/lab/sessions', '/api/lab/inbox',
    '/api/lab/sessions/{session}/incidents', '/api/lab/sessions/{session}/incidents/{event_id}',
}


class LabClient:
    def __init__(self, client):
        self.client = client

    def get(self, path, **kwargs):
        return self.client.get(path.replace('/api/', '/api/lab/', 1), **kwargs)

    def post(self, path, **kwargs):
        return self.client.post(path.replace('/api/', '/api/lab/', 1), **kwargs)


def test_same_port_routes_and_lab_have_no_live_mutations(tmp_path):
    app = create_app(tmp_path/'production.db', False)
    root = {(m, p) for m, p in routes(app) if not p.startswith('/api/lab/')}
    lab = {(m, p) for m, p in routes(app) if p.startswith('/api/lab/')}
    all_additive = (*WAVE5_ADDITIVE_ROUTES, *WAVE6_ADDITIVE_ROUTES, *WAVE7_ADDITIVE_ROUTES)
    all_lab_additive = (*WAVE5_LAB_ADDITIVE_ROUTES, *WAVE6_LAB_ADDITIVE_ROUTES, *WAVE7_LAB_ADDITIVE_ROUTES)
    expected_lab_paths = LAB_PATHS | {p for _, p in all_lab_additive}
    assert len(root) == 82 + len(all_additive)
    assert len(lab) == 33 + len(all_lab_additive)
    assert {p for _, p in lab} == expected_lab_paths
    assert root & set(all_additive) == (
        WAVE5_PROFILE_ROUTES['workstation'] | WAVE6_PROFILE_ROUTES['workstation'] | WAVE7_PROFILE_ROUTES['workstation']
    )
    edge_app = create_app(tmp_path/'edge.db', False, profile='edge')
    edge_root = {(m, p) for m, p in routes(edge_app) if not p.startswith('/api/lab/')}
    assert edge_root & set(all_additive) == (
        WAVE5_PROFILE_ROUTES['edge'] | WAVE6_PROFILE_ROUTES['edge'] | WAVE7_PROFILE_ROUTES['edge']
    )
    lab_only_app = create_app(tmp_path/'standalone-lab'/'lab.db', False, profile='lab')
    lab_only_root = {(m, p) for m, p in routes(lab_only_app) if not p.startswith('/api/lab/')}
    assert lab_only_root & set(all_additive) == (
        WAVE5_PROFILE_ROUTES['lab'] | WAVE6_PROFILE_ROUTES['lab'] | WAVE7_PROFILE_ROUTES['lab']
    )
    assert set(app.openapi()['paths']) == {p for _, p in routes(app)}
    with TestClient(app) as client:
        for path in ('source', 'scenario', 'baseline', 'acquisition/preview', 'acquisition/batches',
                     'line-control/stop', 'model/start', 'maintenance/compact'):
            assert client.post('/api/lab/'+path, json={}).status_code in (404, 405)
        assert client.delete('/api/lab/baseline').status_code in (404, 405)
        for path in ('/api/lab/state', '/api/lab/datasets', '/api/lab/sessions'):
            assert client.get(path, params={'profile': 'workstation'}).status_code == 200
        lab = app.state.lab
        assert lab.profile == 'lab' and lab.thread.is_alive()
        assert lab.models is None and lab.vision_catalog is None
        assert not (lab.monitor.store.path.parent / 'lab.db-vision-models').exists()
        assert not (lab.monitor.store.path.parent / 'lab.db-model.json').exists()
        assert lab.monitor.camera is None and lab.monitor.baseline is None
        assert lab.monitor.source == 'offline' and lab.monitor.frame_count == 0
        assert lab.line_control is None and lab.monitor.store.sessions() == []
        assert lab.lock is not app.state.station.lock
        assert lab.datasets is app.state.station.datasets
        assert lab.results is app.state.station.results
        assert lab.acquisition is app.state.station.acquisition
        assert lab.monitor.store.path == tmp_path/'production-lab'/'lab.db'
        assert lab.review_studies.root != app.state.station.review_studies.root
        assert client.post('/api/lab/capture', json={'action': 'start'}).status_code == 409
        assert client.post('/api/lab/capture', json={'action': 'bookmark'}).status_code == 422
        # A queued Lab write must not acquire its lock on the ASGI event loop.
        with ThreadPoolExecutor(2) as workers:
            lab.lock.acquire()
            try:
                pending = workers.submit(client.post, '/api/lab/capture', json={'action': 'pause'})
                assert workers.submit(client.get, '/api/state').result(timeout=3).status_code == 200
            finally:
                lab.lock.release()
            assert pending.result(timeout=3).status_code == 200
    assert not lab.thread.is_alive()


def test_same_port_lab_import_replay_evaluate_study_during_live_capture(tmp_path, dataset_manifest, pack, monkeypatch):
    import threading
    import time
    report_path = tmp_path/'study.json'
    report_path.write_text(json.dumps(pack), encoding='utf-8')
    database = tmp_path/'production.db'
    exports = []
    with TestClient(create_app(database, False)) as client:
        station, lab = client.app.state.station, client.app.state.lab
        baseline = station.monitor.baseline
        generation, session, source = station.monitor.baseline_generation, station.monitor.session, station.monitor.source
        calls = []
        original = station.sample
        def production_sample():
            calls.append(threading.current_thread())
            return original()
        monkeypatch.setattr(station, 'sample', production_sample)
        assert client.post('/api/capture', json={'action': 'start'}).status_code == 200
        offline = LabClient(client)
        dataset_id = import_and_prepare(offline, dataset_manifest)
        assert client.get(f'/api/datasets/{dataset_id}').status_code == 200
        manifest = offline.get(f'/api/datasets/{dataset_id}').json()
        from scripts.create_demo_results import create_results
        result_path = create_results(manifest, tmp_path/'inspection.json')
        imported_result = offline.post('/api/inspection-results/import', json={'path': str(result_path)})
        assert imported_result.status_code == 200, imported_result.text
        result_id = imported_result.json()['id']
        assert client.get(f'/api/inspection-results/{result_id}').status_code == 200
        assert station.monitor.inspection_source['kind'] == 'reference_residual_demo'
        payload = {'name': 'Offline composition', 'selections': [
            {'kind': 'dataset', 'source_id': dataset_id, 'sample_id': sample['id'], 'split': sample['split']}
            for sample in manifest['samples']]}
        checked = offline.post('/api/composition/preflight', json=payload)
        assert checked.status_code == 200, checked.text
        published = offline.post('/api/composition/publish', json={
            **payload, 'checked_sha256': checked.json()['checked_sha256']})
        assert published.status_code == 200, published.text
        for _ in range(2):
            assert offline.post('/api/replay', json={'dataset_id': published.json()['id']}).status_code == 200
            state = offline.get('/api/state').json()
            assert state['frame_count'] == 0 and not state['running']
            for position in range(state['replay']['total']):
                step = offline.post('/api/replay/step')
                assert step.status_code == 200, step.text
                assert step.json()['position'] == position + 1
            assert offline.post('/api/replay/step').status_code == 409
            result = offline.get('/api/replay/export')
            assert 'attachment' in result.headers['content-disposition']
            exports.append(result.json())
            assert offline.get(f'/api/sessions/{exports[-1]["session"]}/evaluation').status_code == 200
        assert exports[0]['results_sha256'] == exports[1]['results_sha256']
        assert offline.get('/api/evaluation/compare', params={
            'left': exports[0]['session'], 'right': exports[1]['session']}).status_code == 200
        imported = offline.post('/api/review-studies/import', json={'path': str(report_path)})
        assert imported.status_code == 200, imported.text
        report_id = imported.json()['report_sha256']
        assert offline.get(f'/api/review-studies/{report_id}/cards').status_code == 200
        assert offline.post(f'/api/review-studies/{report_id}/ratings', json=annotations(pack)).status_code == 200
        assert client.get('/api/review-studies').json() == []
        assert all(run['session'] != session for run in offline.get('/api/replays').json())
        assert client.get(f'/api/sessions/{exports[-1]["session"]}/replay').status_code == 400
        assert lab.monitor.camera is None
        assert station.monitor.baseline is baseline
        assert (station.monitor.baseline_generation, station.monitor.session, station.monitor.source) == (generation, session, source)
        assert all(thread is station.thread for thread in calls)
        # A long Lab operation must not hold the production lock or stop its worker.
        before = station.monitor.frame_count
        with lab.lock:
            deadline = time.monotonic()+4
            while station.monitor.frame_count <= before and time.monotonic() < deadline:
                time.sleep(.03)
            assert client.get('/api/state').status_code == 200
        assert station.running and station.monitor.frame_count > before
        client.post('/api/capture', json={'action': 'pause'})
        frozen = station.monitor.frame_count
        offline.post('/api/replay', json={'dataset_id': dataset_id})
        # Continuous offline replay and explicit pause use the Lab worker only.
        assert offline.post('/api/capture', json={'action': 'start'}).status_code == 200
        deadline = time.monotonic()+4
        while lab.replay_state()['position'] == 0 and time.monotonic() < deadline:
            time.sleep(.03)
        assert offline.post('/api/capture', json={'action': 'pause'}).status_code == 200
        assert lab.replay_state()['position'] > 0 and not lab.running
        assert station.monitor.frame_count == frozen and station.monitor.baseline is baseline
        # The write barrier belongs to the selected engine, not the whole process.
        lab.maintenance_busy = True
        assert offline.post('/api/replay/step').status_code == 409
        assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
        lab.maintenance_busy = False
        station.maintenance_busy = True
        assert offline.post('/api/capture', json={'action': 'pause'}).status_code == 200
        assert client.post('/api/capture', json={'action': 'sample'}).status_code == 409
        station.maintenance_busy = False
    with TestClient(create_app(database, False)) as client:
        assert client.app.state.lab.monitor.frame_count == 0
        assert client.app.state.lab.monitor.baseline is None
        assert LabClient(client).get(f'/api/sessions/{exports[-1]["session"]}/replay').json() == exports[-1]
        assert len(LabClient(client).get('/api/review-studies').json()) == 2


@pytest.mark.parametrize('profile', ['workstation', 'edge'])
@pytest.mark.parametrize('role', ['viewer', 'operator', 'admin'])
def test_remote_capabilities_and_lab_authorization(tmp_path, profile, role):
    access = RemoteAccess('k'*48, 'http://testserver', 'station', tmp_path/'accounts.db')
    access.identity.save_user(UserDraft(username='keeper', password='keeper-password-long', role='admin'))
    access.identity.save_user(UserDraft(username='user', password='test-password-long', role=role))
    with TestClient(create_app(tmp_path/profile/'test.db', False, access, profile=profile)) as client:
        assert not client.get('/api/access').json()['capabilities']['lab']
        login = client.post('/api/access/login', json={'username': 'user', 'password': 'test-password-long'})
        assert login.status_code == 200, login.text
        caps = client.get('/api/access').json()['capabilities']
        assert caps['lab'] is (role == 'admin')
        assert client.get('/api/state').json()['capabilities'] == caps
        for method, path in routes(client.app):
            if path.startswith('/api/lab/'):
                concrete = path.replace('{session}', 's').replace('{event_id}', '1')
                assert permitted(role, method, concrete) is (role == 'admin')
                if role != 'admin':
                    assert client.request(method, concrete, json={}).status_code == 403
        if role == 'admin':
            response = client.get('/api/lab/state')
            assert response.status_code == 200
            grants = response.json()['capabilities']
            assert not grants['baseline']['baseline'] and not grants['review']['review']
            assert grants['lab_replay']['replay_step'] and grants['monitoring']['start']
        access.identity.save_user(UserDraft(username='user', role=role, enabled=False, revision=1))
        assert not client.get('/api/access').json()['capabilities']['lab']
        assert client.get('/api/lab/state').status_code == 401


def test_profile_selection_and_default_paths_are_server_owned(tmp_path, monkeypatch):
    from src.api import profiles
    monkeypatch.setattr(profiles, 'DEFAULT_DATABASE', tmp_path/'production'/'drift_monitor.db')
    monkeypatch.setattr(profiles, 'LAB_DATABASE', tmp_path/'lab'/'lab.db')
    assert resolve_profile() == 'workstation'
    assert default_port() == 8501
    assert resolve_database(None, 'lab') == tmp_path/'lab'/'lab.db'
    assert lab_database(profiles.DEFAULT_DATABASE) == profiles.LAB_DATABASE
    assert lab_database(tmp_path/'custom.db') == tmp_path/'custom-lab'/'lab.db'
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
    assert args[1] == 8501 and args[2].name == 'lab.db' and options['profile'] == 'lab'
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
                                    '--origin', 'http://127.0.0.1:8501', '--token-file', str(key)])
    serve_remote.main()
    assert seen[0]['profile'] == 'lab' and seen[1]['port'] == 8501


def test_fleet_cannot_use_edge_or_lab_lifecycle_domains(tmp_path):
    for profile in ('edge', 'lab'):
        with pytest.raises(ValueError, match='Fleet 使用独立应用'):
            start(tmp_path/'receipt.json', 8501, tmp_path/'lab'/'lab.db',
                  api_only=True, profile=profile, remote_config={'mode': 'fleet'})
    assert not (tmp_path/'lab').exists()


def test_frontend_launcher_refuses_implicit_second_port(monkeypatch, capsys):
    import run
    class BusyPort:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def bind(self, address): raise OSError('occupied')
    monkeypatch.setattr(run.socket, 'socket', BusyPort)
    monkeypatch.setattr(run.subprocess, 'run', lambda *a, **kw: pytest.fail('must not start a second listener'))
    monkeypatch.setattr(sys, 'argv', ['run.py', '--api-only'])
    with pytest.raises(SystemExit) as stopped:
        run.main()
    assert stopped.value.code == 2
    assert '8501' in capsys.readouterr().err
