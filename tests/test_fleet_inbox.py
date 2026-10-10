import json
import time

import httpx
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.fleet import create_fleet
from src.remote_access import RemoteAccess
from src.remote_identity import IdentityStore, UserDraft
from src.storage import EvidenceStore


def test_inbox_all_sessions_and_keyset_without_image_payload(tmp_path):
    store=EvidenceStore(tmp_path/'evidence.db')
    ids=[]
    for index in range(25):
        ids.append(store.append('old' if index<10 else 'new','incident',time.time(),{
            'trigger':'test','image':'PRIVATE_IMAGE','source':'synthetic','rule_report':{'drift_type':'optical'}}))
    store.append('old','incident_assessment',time.time(),{'incident_id':ids[0],'outcome':'insufficient_evidence'})
    page=store.pending_incidents(limit=10)
    assert page['pending_count']==24 and len(page['items'])==10
    assert 'PRIVATE_IMAGE' not in json.dumps(page)
    seen=[e['id'] for e in page['items']]
    while page['next_before']:
        page=store.pending_incidents(limit=10,before=page['next_before'])
        seen.extend(e['id'] for e in page['items'])
    assert seen==list(reversed(ids[1:]))
    assert store.pending_incidents(limit=30)['items'][-1]['session']=='old'


def test_fleet_inbox_readonly_roles_partial_coverage_and_identity(tmp_path):
    key='a'*48
    (tmp_path/'edge.key').write_text(key)
    (tmp_path/'fleet.json').write_text(json.dumps({'stations':[{'id':s,'name':s.upper(),'endpoint':f'http://{s}','token_file':'edge.key'} for s in ('a','b')]}))
    accounts=tmp_path/'accounts.sqlite'
    IdentityStore(accounts).save_user(UserDraft(username='viewer',password='secure-password',role='viewer'))
    calls=[]
    wrong=set()
    with TestClient(create_app(tmp_path/'a/evidence.db',False,RemoteAccess(key,'http://a','a'))) as edge:
        station=edge.app.state.station
        event_id=station.monitor.store.append('previous','incident',time.time(),{'trigger':'test','rule_report':{'drift_type':'optical'}})
        def transport(request):
            calls.append(request)
            if request.url.host=='b': raise httpx.ConnectError('offline')
            r=edge.request(request.method,str(request.url),headers=dict(request.headers))
            headers=dict(r.headers)
            if wrong: headers['x-spark-station-id']='other'
            return httpx.Response(r.status_code,headers=headers,content=r.content)
        with TestClient(create_fleet(tmp_path/'fleet.json',RemoteAccess(key,'http://testserver',identity_path=accounts),httpx.MockTransport(transport))) as hub:
            assert hub.get('/api/fleet/inbox').status_code==401
            hub.post('/api/access/login',json={'username':'viewer','password':'secure-password'})
            body=hub.get('/api/fleet/inbox').json()
            assert body['stations'][0]['pending_count']==1 and body['stations'][0]['items'][0]['id']==event_id
            assert body['stations'][1]['pending_count'] is None and body['stations'][1]['status']=='unavailable'
            assert hub.get('/api/fleet/inbox?before=1').status_code==422
            assert hub.get('/api/fleet/inbox?station_id=unknown').status_code==404
            assert all(r.method=='GET' for r in calls)
            wrong.add('a')
            body=hub.get('/api/fleet/inbox?station_id=a').json()
            assert body['stations'][0]['status']=='unavailable' and body['stations'][0]['pending_count'] is None


def test_inbox_rejects_invalid_event_identity_and_cursor(tmp_path):
    key='a'*48
    (tmp_path/'edge.key').write_text(key)
    (tmp_path/'fleet.json').write_text(json.dumps({'stations':[{'id':'a','name':'A','endpoint':'http://a','token_file':'edge.key'}]}))
    body={'scope':'active_database','pending_count':1,'items':[{'id':1,'session':'../other'}],'next_before':None}
    def transport(request):
        return httpx.Response(200,headers={'x-spark-station-id':'a','x-spark-protocol':'1'},json=body)
    with TestClient(create_fleet(tmp_path/'fleet.json',RemoteAccess(key,'http://testserver'),httpx.MockTransport(transport))) as hub:
        hub.post('/api/access/login',json={'key':key})
        assert hub.get('/api/fleet/inbox').json()['stations'][0]['status']=='unavailable'
        body['items'][0]['session']='valid'
        body['next_before']=2
        assert hub.get('/api/fleet/inbox').json()['stations'][0]['status']=='unavailable'
