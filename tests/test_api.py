from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from src.api.app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / 'api.db', serve_frontend=False)) as client:
        yield client


def test_observe_sample_and_background_capture(client):
    state = client.get('/api/state').json()
    assert state['latest']['synthetic'] and state['frame_count'] == 12
    assert client.get('/api/images/current').headers['content-type'] == 'image/png'
    assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
    assert client.get('/api/state').json()['frame_count'] == 13
    client.post('/api/capture', json={'action': 'start'})
    deadline = time.monotonic() + 3
    while client.get('/api/state').json()['frame_count'] == 13 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert client.get('/api/state').json()['frame_count'] > 13
    client.post('/api/capture', json={'action': 'pause'})
    assert not client.get('/api/state').json()['running']


def test_incident_review_export_and_reset(client):
    session = client.get('/api/state').json()['session']
    client.post('/api/scenario', json={'scenario': 'focus_change', 'intensity': 0.8})
    client.post('/api/capture', json={'action': 'sample'})
    events = client.get(f'/api/sessions/{session}/incidents').json()
    assert events[0]['drift_type'] == 'optical'
    url = f"/api/sessions/{session}/incidents/{events[0]['id']}"
    before = client.get(url).json()['event']
    assert before['payload']['images']['current'] != before['payload']['images']['baseline']
    assert client.post(url + '/assessment', json={'outcome': 'insufficient_evidence', 'note': '待核验'}).status_code == 200
    assert client.get(url).json()['assessments']
    assert client.post(url + '/review', json={'context': ''}).status_code == 409
    assert client.get('/api/export').json()['events']
    client.delete('/api/baseline')
    assert client.post('/api/capture', json={'action': 'start'}).status_code == 409
    assert client.get('/api/images/current').status_code == 404
    assert client.get(url).json()['event'] == before
    assert client.post('/api/baseline', json={'count': 10, 'note': '新的工况'}).status_code == 200
    assert client.get('/api/state').json()['baseline']['sample_count'] == 10
    assert client.get(f"/api/sessions/other/incidents/{events[0]['id']}").status_code == 404


def test_validation_origin_and_model_failure(client):
    assert client.post('/api/scenario', json={'scenario': 'invented'}).status_code == 422
    assert client.post('/api/baseline', json={'count': 1}).status_code == 422
    assert client.post('/api/source', json={'mode': 'video', 'video': '/missing.mp4'}).status_code == 400
    assert client.post('/api/capture', json={'action': 'sample'}, headers={'origin': 'https://evil.test'}).status_code == 403
    assert client.post('/api/model/connect', json={'name': 'x', 'endpoint': 'https://example.org'}).status_code == 400
    assert not client.get('/api/state').json()['model']['connected']
    assert client.get('/api/state').json()['model']['error']
    assert client.get('/api/health', headers={'host': 'evil.test'}).status_code == 400


def test_capture_error_does_not_return_normal(client, monkeypatch):
    station = client.app.state.station
    previous = client.get('/api/state').json()['latest']
    def fail():
        raise RuntimeError('camera disconnected')
    monkeypatch.setattr(station.monitor, 'read', fail)
    assert client.post('/api/capture', json={'action': 'sample'}).status_code == 409
    state = client.get('/api/state').json()
    assert state['latest'] == previous
    assert state['capture_error'] == 'camera disconnected'
