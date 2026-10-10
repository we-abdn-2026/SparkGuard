from fastapi.testclient import TestClient

from src.api.app import create_app


def test_workflow_is_read_only_and_tracks_durable_actions(tmp_path):
    with TestClient(create_app(tmp_path/'workflow.db', serve_frontend=False)) as client:
        station = client.app.state.station
        before = station.monitor.store.count(station.monitor.session)
        guide = client.get('/api/workflow').json()
        assert station.monitor.store.count(station.monitor.session) == before
        assert guide['source'] == 'synthetic'
        steps = {s['id']: s for s in guide['steps']}
        assert steps['source']['page'] == 'settings/capture'
        assert steps['export']['page'] == 'settings/maintenance'
        assert steps['baseline']['status'] == 'ready'
        assert steps['model']['status'] == 'optional'
        assert steps['human']['status'] == 'needed'
        client.post('/api/capture', json={'action': 'bookmark'})
        guide = client.get('/api/workflow').json()
        assert guide['counts']['incident'] == 1
        event = client.get(f"/api/sessions/{guide['session']}/incidents").json()[0]
        client.post(f"/api/sessions/{guide['session']}/incidents/{event['id']}/assessment", json={'outcome': 'insufficient_evidence', 'note': '合成演示，仅核对流程'})
        steps = {s['id']: s for s in client.get('/api/workflow').json()['steps']}
        assert steps['human']['status'] == 'ready'
        assert steps['model']['status'] == 'optional'
        assert steps['export']['status'] == 'available'
        client.delete('/api/baseline')
        steps = {s['id']: s for s in client.get('/api/workflow').json()['steps']}
        assert steps['baseline']['status'] == 'needed'
        assert steps['observe']['status'] == 'ready'  # old event remains readable


def test_workflow_preserves_model_failure(tmp_path):
    with TestClient(create_app(tmp_path/'failure.db', serve_frontend=False)) as client:
        client.app.state.station.models.error = '身份校验失败'
        guide = client.get('/api/workflow').json()
        step = next(s for s in guide['steps'] if s['id'] == 'model')
        assert step['status'] == 'blocked' and '身份校验失败' in step['detail']
        assert not guide['counts'].get('model_review')
