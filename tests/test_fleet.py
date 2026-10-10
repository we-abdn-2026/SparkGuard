import json
import os
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from src.api.app import create_app
from src.fleet import FleetConfig, create_fleet
from src.remote_access import RemoteAccess

KEY = 'a' * 48


def test_remote_auth_cookie_origin_expiry_and_identity(tmp_path):
    access = RemoteAccess(KEY, 'http://testserver', 'pcb-a')
    with TestClient(create_app(tmp_path / 'a/evidence.db', False, access)) as client:
        assert client.get('/api/state').status_code == 401
        assert not client.get('/api/access').json()['authenticated']
        assert client.post('/api/access/login', json={'key': KEY}, headers={'Origin': 'http://other'}).status_code == 403
        assert client.post('/api/access/login', json={'key': 'wrong'}).status_code == 401
        assert client.post('/api/access/login', json={'key': '错误' * 20}).status_code == 401
        client.app.state.station.maintenance_busy = True
        assert client.post('/api/capture', json={'action':'sample'}).status_code == 401
        client.app.state.station.maintenance_busy = False
        response = client.post('/api/access/login', json={'key': KEY})
        assert response.status_code == 200
        assert 'HttpOnly' in response.headers['set-cookie']
        assert 'SameSite=strict' in response.headers['set-cookie']
        initial = client.get('/api/state').json()['frame_count']
        assert client.post('/api/capture', json={'action': 'sample'}, headers={'X-Spark-Station-Id': 'pcb-b'}).status_code == 409
        assert client.get('/api/state').json()['frame_count'] == initial
        assert client.get('/api/state').headers['x-spark-station-id'] == 'pcb-a'
        assert client.post('/api/capture', json={'action': 'sample'}, headers={'Origin': 'http://other'}).status_code == 403
        assert client.post('/api/access/logout', json={}).status_code == 200
        assert client.get('/api/state').status_code == 401
        assert client.get('/api/state', headers={'Authorization': 'Bearer ' + KEY}).status_code == 200
        access.sessions['expired'] = time.time() - 1
        client.cookies.set('spark_session', 'expired')
        assert client.get('/api/state').status_code == 401


def test_remote_key_and_config_validation(tmp_path):
    with pytest.raises(ValueError): RemoteAccess('short', 'http://testserver')
    with pytest.raises(ValueError): RemoteAccess(KEY, 'http://testserver/path')
    edge = {'id': 'a', 'name': 'A', 'endpoint': 'http://a:8501', 'token_file': 'a.key'}
    with pytest.raises(ValueError): FleetConfig.model_validate({'stations': [edge, edge]})
    with pytest.raises(ValueError): FleetConfig.model_validate({'stations': [{**edge, 'endpoint': 'http://user:password@a'}]})


def test_fleet_routes_mutations_images_evidence_and_offline_independently(tmp_path):
    a_access = RemoteAccess(KEY, 'http://a', 'a')
    b_access = RemoteAccess('b'*48, 'http://b', 'b')
    with TestClient(create_app(tmp_path / 'a/evidence.db', False, a_access)) as a, \
         TestClient(create_app(tmp_path / 'b/evidence.db', False, b_access)) as b:
        (tmp_path/'a.key').write_text(KEY)
        (tmp_path/'b.key').write_text('b'*48)
        config = tmp_path/'fleet.json'
        config.write_text(json.dumps({'stations': [
            {'id': 'a', 'name': '工位 A', 'endpoint': 'http://a', 'token_file': 'a.key'},
            {'id': 'b', 'name': '工位 B', 'endpoint': 'http://b', 'token_file': 'b.key'},
        ]}))
        offline = set()
        requests = []
        def transport(request):
            requests.append(request)
            if request.url.host in offline: raise httpx.ConnectError('offline')
            client = a if request.url.host == 'a' else b
            response = client.request(request.method, str(request.url), headers=dict(request.headers), content=request.read())
            return httpx.Response(response.status_code, headers=response.headers, content=response.content)
        app = create_fleet(config, RemoteAccess('c'*48, 'http://testserver'), httpx.MockTransport(transport))
        with TestClient(app) as hub:
            assert hub.get('/api/fleet').status_code == 401
            assert hub.post('/api/access/login', json={'key': 'c'*48}).status_code == 200
            inventory = hub.get('/api/fleet').json()['stations']
            assert [item['status'] for item in inventory] == ['online', 'online']
            state_a = hub.get('/stations/a/api/state').json()
            state_b = hub.get('/stations/b/api/state').json()
            assert state_a['session'] != state_b['session']
            assert hub.post('/stations/a/api/capture', json={'action': 'sample'}).status_code == 200
            assert hub.get('/stations/a/api/state').json()['frame_count'] == state_a['frame_count']+1
            assert hub.get('/stations/b/api/state').json()['frame_count'] == state_b['frame_count']
            image = hub.get('/stations/a/api/images/current')
            assert image.content.startswith(b'\x89PNG')
            assert image.headers['cache-control'] == 'no-store'
            exported = hub.get('/stations/b/api/export')
            assert exported.json()['session'] == state_b['session']
            assert exported.json()['station_id'] == 'b'
            assert 'attachment' in exported.headers['content-disposition']
            assert hub.post('/stations/a/api/runtime/shutdown').status_code == 403
            assert hub.get('/stations/unknown/api/state').status_code == 404
            offline.add('a')
            inventory = hub.get('/api/fleet').json()['stations']
            assert inventory[0]['status'] == 'offline' and inventory[0]['state'] is None
            assert inventory[1]['status'] == 'online'
            before = len(requests)
            assert hub.post('/stations/a/api/capture', json={'action': 'sample'}).status_code == 502
            assert len(requests) == before+1  # Mutating proxy requests are never retried.
            assert hub.get('/stations/b/api/state').status_code == 200


def test_fleet_wrong_identity_never_sends_action_to_other_edge(tmp_path):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations': [{'id':'a','name':'A','endpoint':'http://wrong','token_file':'a.key'}]}))
    with TestClient(create_app(tmp_path/'wrong/evidence.db', False, RemoteAccess(KEY,'http://wrong','wrong'))) as edge:
        before = edge.get('/api/state',headers={'Authorization':'Bearer '+KEY}).json()['frame_count']
        def transport(request):
            response=edge.request(request.method,str(request.url),headers=dict(request.headers),content=request.read())
            return httpx.Response(response.status_code,headers=response.headers,content=response.content)
        with TestClient(create_fleet(config,RemoteAccess('c'*48,'http://testserver'),httpx.MockTransport(transport))) as hub:
            hub.post('/api/access/login',json={'key':'c'*48})
            assert hub.get('/api/fleet').json()['stations'][0]['status']=='offline'
            assert hub.post('/stations/a/api/capture',json={'action':'sample'}).status_code==502
        assert edge.get('/api/state',headers={'Authorization':'Bearer '+KEY}).json()['frame_count']==before


def test_registry_preflight_conflicts_disable_and_restart(tmp_path):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations': [{'id':'a','name':'A','endpoint':'http://a','token_file':'a.key'}]}))
    calls = []
    def transport(request):
        calls.append(request)
        station = request.headers['x-spark-station-id']
        return httpx.Response(200, headers={'x-spark-station-id': station, 'x-spark-protocol':'1'}, json={
            'station': {'id': station}, 'alert': {'active': False}, 'frame_count': 0,
            'model': {'name':'test-model', 'connected':False, 'resources':{'platform':'Linux','architecture':'x86_64'}}})
    def application():
        return create_fleet(config, RemoteAccess('c'*48, 'http://testserver'), httpx.MockTransport(transport))
    with TestClient(application()) as hub:
        hub.post('/api/access/login',json={'key':'c'*48})
        listing = hub.get('/api/fleet/registry').json()['stations']
        assert 'key' not in listing[0] and KEY not in json.dumps(listing)
        draft = {**listing[0], 'name':'New A', 'enabled':False}
        assert hub.put('/api/fleet/stations/a',json=draft).status_code == 200
        assert hub.put('/api/fleet/stations/a',json=draft).status_code == 409
        assert hub.post('/stations/a/api/capture',json={'action':'sample'}).status_code == 409
        count = len(calls)
        assert hub.get('/api/fleet').json()['stations'][0]['status'] == 'disabled'
        assert len(calls) == count
        new = {'id':'b','name':'B','endpoint':'http://b','key':'b'*48}
        assert hub.post('/api/fleet/preflight',json=new).status_code == 200
        assert hub.post('/api/fleet/stations',json=new).status_code == 200
        assert len(calls) == count + 2  # Saving rechecks, not trusting a past preview.
        new['id'] = 'c'
        assert hub.post('/api/fleet/stations',json=new).status_code == 409
        assert hub.get('/api/fleet').json()['stations'][1]['state']['model']['resources']['platform'] == 'Linux'
    (tmp_path/'a.key').unlink()  # Bootstrap files aren't the registry's ongoing source.
    with TestClient(application()) as hub:
        hub.post('/api/access/login',json={'key':'c'*48})
        listing = hub.get('/api/fleet/registry').json()['stations']
        assert len(listing) == 2 and listing[0]['name'] == 'New A' and not listing[0]['enabled']
    if os.name != 'nt':
        assert (tmp_path/'fleet.fleet.sqlite').stat().st_mode & 0o777 == 0o600


def test_registry_rejects_unverified_endpoint_without_publishing(tmp_path):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations':[{'id':'a','name':'A','endpoint':'http://a','token_file':'a.key'}]}))
    def wrong(request):
        return httpx.Response(200,headers={'x-spark-station-id':'wrong'},json={'station':{'id':'wrong'}})
    with TestClient(create_fleet(config,RemoteAccess('c'*48,'http://testserver'),httpx.MockTransport(wrong))) as hub:
        hub.post('/api/access/login',json={'key':'c'*48})
        draft = hub.get('/api/fleet/registry').json()['stations'][0]
        draft['endpoint'] = 'http://wrong'
        assert hub.put('/api/fleet/stations/a',json=draft).status_code == 422
        assert hub.get('/api/fleet/registry').json()['stations'][0]['endpoint'] == 'http://a'
