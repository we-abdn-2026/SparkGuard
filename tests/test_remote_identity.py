import json
from fastapi.testclient import TestClient
import httpx
import pytest

from src.api.app import create_app
from src.fleet import create_fleet
from src.remote_access import RemoteAccess
from src.remote_identity import IdentityStore, UserDraft

KEY = 's' * 48
PASSWORD = 'a-private-password'


def test_account_roles_revocation_last_admin_and_audit(tmp_path):
    accounts = tmp_path/'accounts.sqlite'
    store = IdentityStore(accounts)
    store.save_user(UserDraft(username='admin',password=PASSWORD,role='admin'),bootstrap=True)
    store.save_user(UserDraft(username='viewer',password=PASSWORD,role='viewer'))
    store.save_user(UserDraft(username='operator',password=PASSWORD,role='operator'))
    access = RemoteAccess(KEY,'http://testserver','a',accounts)
    with TestClient(create_app(tmp_path/'evidence.db',False,access)) as client:
        assert client.post('/api/access/login',json=[]).status_code == 401
        assert client.post('/api/access/login',json={'key':KEY}).status_code == 401
        assert client.post('/api/access/login',json={'username':'viewer','password':PASSWORD}).status_code == 200
        assert client.get('/api/access').json()['user']['role'] == 'viewer'
        initial = client.get('/api/state').json()['frame_count']
        assert client.post('/api/capture',json={'action':'sample'}).status_code == 403
        assert client.get('/api/access/audit').status_code == 403
        viewer_cookie = client.cookies.get('spark_session')
        assert client.post('/api/access/logout',json={}).status_code == 200
        client.post('/api/access/login',json={'username':'operator','password':PASSWORD})
        assert client.post('/api/capture',json={'action':'sample'}).status_code == 200
        assert client.get('/api/state').json()['frame_count'] == initial + 1
        assert client.post('/api/model/policy',json={}).status_code == 403
        assert client.post('/api/line-control/policy',json={}).status_code == 403
        client.post('/api/access/logout',json={})
        client.post('/api/access/login',json={'username':'admin','password':PASSWORD})
        users = client.get('/api/access/users').json()['users']
        viewer = next(user for user in users if user['username'] == 'viewer')
        assert client.post('/api/access/users',json={**viewer,'enabled':False}).status_code == 200
        assert client.post('/api/access/users',json={**viewer,'enabled':True}).status_code == 409
        admin = next(user for user in users if user['username'] == 'admin')
        assert client.post('/api/access/users',json={**admin,'enabled':False}).status_code == 409
        audit = client.get('/api/access/audit?limit=2').json()
        assert len(audit['items']) == 2 and audit['next_cursor']
        assert client.get('/api/access/audit?before='+str(audit['next_cursor'])).json()['items']
        all_items = client.get('/api/access/audit').json()['items']
        assert any(item['actor']=='viewer' and item['result']=='denied' for item in all_items)
        assert any(item['actor']=='admin' and item['path']=='/api/access/login' and item['result']=='http_accepted' for item in all_items)
        assert any(item['actor']=='operator' and item['result']=='http_accepted' for item in all_items)
        assert PASSWORD not in json.dumps(all_items) and KEY not in json.dumps(all_items)
        # A currently valid session is revoked by role/password/enabled changes.
        access.sessions['revoked'] = {'username':'viewer','revision':1,'expires':10**12}
        client.cookies.set('spark_session','revoked')
        assert client.get('/api/state').status_code == 401
    assert 'digest' not in json.dumps(store.users())
    with pytest.raises(ValueError,match='初始化'):
        store.save_user(UserDraft(username='second',password=PASSWORD,role='admin'),bootstrap=True)
    pending = store.intent({'username':'admin','role':'admin'},'POST','/api/model/start')
    assert IdentityStore(accounts).audit()['items'][0]['result']=='unknown_after_restart'


def test_audit_failure_prevents_side_effect(tmp_path, monkeypatch):
    access = RemoteAccess(KEY,'http://testserver','a',tmp_path/'accounts.sqlite')
    with TestClient(create_app(tmp_path/'evidence.db',False,access)) as client:
        auth = {'Authorization':'Bearer '+KEY}
        before = client.get('/api/state',headers=auth).json()['frame_count']
        def broken(*args): raise OSError('disk failure')
        monkeypatch.setattr(access.identity,'intent',broken)
        assert client.post('/api/capture',json={'action':'sample'},headers=auth).status_code == 503
        assert client.get('/api/state',headers=auth).json()['frame_count'] == before


def test_gateway_roles_and_version_gate_precede_mutations(tmp_path):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations':[{'id':'a','name':'A','endpoint':'http://a','token_file':'a.key'}]}))
    accounts = tmp_path/'accounts.sqlite'
    store = IdentityStore(accounts)
    store.save_user(UserDraft(username='operator',password=PASSWORD,role='operator'))
    writes = []
    protocol = ['old']
    def transport(request):
        if request.method != 'GET': writes.append(request)
        return httpx.Response(200,headers={'x-spark-station-id':'a','x-spark-protocol':protocol[0]},
                              json={'protocol':protocol[0], 'station':{'id':'a'},'alert':{},'frame_count':0})
    access = RemoteAccess(KEY,'http://testserver',identity_path=accounts)
    with TestClient(create_fleet(config,access,httpx.MockTransport(transport))) as client:
        client.post('/api/access/login',json={'username':'operator','password':PASSWORD})
        assert client.post('/api/fleet/stations',json={}).status_code == 403
        assert client.post('/stations/a/api/model/start',json={}).status_code == 403
        assert client.post('/stations/a/api/capture',json={'action':'sample'}).status_code == 502
        assert not writes
        protocol[0] = '1'
        assert client.post('/stations/a/api/capture',json={'action':'sample'}).status_code == 200
        assert len(writes) == 1
        rows = store.audit()['items']
        assert any(row['result']=='unknown' for row in rows)
