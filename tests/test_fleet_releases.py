import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.fleet import create_fleet
from src.remote_access import RemoteAccess
from src.remote_identity import IdentityStore, UserDraft
from src.llm.spark_client import OFFICIAL_WEIGHT_DIGESTS

KEY='s'*48
OLD='spark-drift:1.7b-q4'
NEW='spark-drift:4b-q4'


def setup(tmp_path):
    (tmp_path/'edge.key').write_text(KEY)
    config=tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations':[{'id':s,'name':s.upper(),'endpoint':f'http://{s}','token_file':'edge.key'} for s in ('a','b')]}))
    current={'a':OLD,'b':OLD}; writes=[]; tasks={}; rejected=set(); offline=set()
    def transport(request):
        station=request.url.host
        if station in offline: raise httpx.ConnectError('offline')
        headers={'x-spark-station-id':station,'x-spark-protocol':'1'}
        if request.url.path=='/api/health': return httpx.Response(200,headers=headers,json={'protocol':'1'})
        if request.url.path=='/api/state': return httpx.Response(200,headers=headers,json={
            'station':{'id':station},'model':{'name':current[station],'connected':True,'owned':True,'stale':False,
                'operation':None,'pending':False,'details':{'weight_sha256':OFFICIAL_WEIGHT_DIGESTS[current[station]]},'catalog':[{'name':n,'file_status':'checked'} for n in (OLD,NEW)]}})
        if request.method=='POST':
            body=json.loads(request.content); writes.append((station,body))
            if body.get('expected_name')!=current[station]: return httpx.Response(409,headers=headers,json={'detail':'changed'})
            identity=f'{len(writes):032x}'
            tasks[identity]={'id':identity,'action':'switch','target':body['name'],'status':'failed' if station in rejected else 'succeeded','stage':'模拟任务终态','finished':time.time()}
            if station not in rejected: current[station]=body['name']
            return httpx.Response(202,headers=headers,json={'task_id':identity})
        return httpx.Response(200,headers=headers,json=tasks[request.url.path.rsplit('/',1)[-1]])
    def app(): return create_fleet(config,RemoteAccess(KEY,'http://testserver'),httpx.MockTransport(transport))
    return app,current,writes,rejected,offline


def plan(hub,stations=('a','b')):
    response=hub.post('/api/fleet/releases',json={'name':'候选模型发布','stations':list(stations),'pilot':'a','kind':'language','target':NEW,'batch_size':1})
    assert response.status_code==200,response.text
    return response.json()


def wait(hub,identity,status):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        response=hub.post(f'/api/fleet/releases/{identity}/refresh')
        assert response.status_code==200,response.text
        record=response.json()
        if record['status']==status:return record
        time.sleep(.02)
    raise AssertionError(record)


def test_pilot_approval_explicit_batches_and_identity_rollback(tmp_path):
    app,current,writes,_,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        record=plan(hub); identity=record['id']
        assert not writes and record['checks']['a']['previous']==OLD
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==409
        assert hub.post(f'/api/fleet/releases/{identity}/pilot').status_code==200
        record=wait(hub,identity,'awaiting_pilot')
        assert len(writes)==1 and current=={'a':NEW,'b':OLD}
        assert hub.post(f'/api/fleet/releases/{identity}/pilot').status_code==409
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==409
        assert hub.post(f'/api/fleet/releases/{identity}/approve',json={'note':'核对完成，允许下一批'}).status_code==200
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==200
        wait(hub,identity,'complete')
        assert len(writes)==2
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==200
        wait(hub,identity,'rolled_back')
        assert current=={'a':OLD,'b':OLD} and len(writes)==4
        assert all(body['expected_name']==NEW for _,body in writes[2:])
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==409


def test_failure_pauses_and_only_confirmed_success_is_rollback_target(tmp_path):
    app,current,writes,rejected,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        identity=plan(hub)['id']; hub.post(f'/api/fleet/releases/{identity}/pilot')
        wait(hub,identity,'awaiting_pilot')
        hub.post(f'/api/fleet/releases/{identity}/approve',json={'note':'人工检查完成'})
        rejected.add('b'); hub.post(f'/api/fleet/releases/{identity}/advance')
        wait(hub,identity,'paused')
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==409
        assert len(writes)==2
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==200
        wait(hub,identity,'rolled_back')
        assert writes[-1][0]=='a' and len(writes)==3


def test_preflight_failure_and_changed_state_never_dispatch(tmp_path):
    app,current,writes,_,offline=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        offline.add('b')
        assert hub.post('/api/fleet/releases',json={'name':'preflight','stations':['a','b'],'pilot':'a','kind':'language','target':NEW}).status_code==422
        assert not writes and not hub.get('/api/fleet/releases').json()['items']
        offline.clear(); identity=plan(hub)['id']
        current['a']=NEW
        assert hub.post(f'/api/fleet/releases/{identity}/pilot').status_code==409
        assert not writes


def test_restart_keeps_job_links_and_no_resend(tmp_path):
    app,current,writes,_,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        identity=plan(hub)['id']; hub.post(f'/api/fleet/releases/{identity}/pilot')
        record=wait(hub,identity,'awaiting_pilot')
        # Simulate crash after jobs were durably created but before links were saved.
        record['status']='dispatching'; record['stages'][0]['jobs']=[]
        hub.app.state.fleet_releases.save(record)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        record=hub.get('/api/fleet/releases').json()['items'][0]
        assert record['status']=='paused' and record['stages'][0]['jobs']
        wait(hub,identity,'awaiting_pilot')
        assert len(writes)==1


def test_pilot_model_changed_after_approval_blocks_next_batch(tmp_path):
    app,current,writes,_,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        identity=plan(hub)['id'];hub.post(f'/api/fleet/releases/{identity}/pilot');wait(hub,identity,'awaiting_pilot')
        hub.post(f'/api/fleet/releases/{identity}/approve',json={'note':'试运行人工确认完成'})
        current['a']=OLD
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==409
        assert len(writes)==1


def test_edge_expected_name_gate_before_task_creation(tmp_path):
    with TestClient(create_app(tmp_path/'edge.db',False)) as edge:
        station=edge.app.state.station
        station.models.name=OLD
        before=len(station.models.tasks.snapshot())
        response=edge.post('/api/model/switch',json={'name':NEW,'expected_name':NEW})
        assert response.status_code==409
        assert len(station.models.tasks.snapshot())==before


def test_visual_release_real_http_registers_without_enable_or_baseline_change(tmp_path,monkeypatch):
    from test_model_assets import fixture_recipe
    source,_,weight=fixture_recipe(tmp_path)
    monkeypatch.setattr('src.inspection.vision_model.WEIGHTS_SHA256',weight)
    (tmp_path/'edge.key').write_text(KEY)
    config=tmp_path/'fleet.json'; config.write_text(json.dumps({'stations':[{'id':'a','name':'A','endpoint':'http://a','token_file':'edge.key'}]}))
    with TestClient(create_app(tmp_path/'edge.db',False,RemoteAccess(KEY,'http://a','a'))) as edge:
        def transport(request):
            r=edge.request(request.method,str(request.url),headers=dict(request.headers),content=request.read())
            return httpx.Response(r.status_code,headers=r.headers,content=r.content)
        with TestClient(create_fleet(config,RemoteAccess(KEY,'http://testserver'),httpx.MockTransport(transport))) as hub:
            hub.post('/api/access/login',json={'key':KEY})
            target=hub.post('/api/fleet/assets',json={'path':str(source),'name':'视觉发布传输夹具'}).json()['id']
            before=hub.get('/stations/a/api/state').json()['baseline_generation']
            response=hub.post('/api/fleet/releases',json={'name':'视觉资产登记','stations':['a'],'pilot':'a','kind':'vision','target':target})
            assert response.status_code==200,response.text
            identity=response.json()['id']
            assert hub.post(f'/api/fleet/releases/{identity}/pilot').status_code==200
            wait(hub,identity,'awaiting_pilot')
            assert hub.post(f'/api/fleet/releases/{identity}/approve',json={'note':'核对配方身份和未启用状态'}).json()['status']=='complete'
            state=hub.get('/stations/a/api/state').json()
            assert state['baseline_generation']==before and state['vision_runtime']['status']=='disabled'
            assert hub.get('/stations/a/api/vision/models').json()['assets'][0]['id']==target
            assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==409


def test_unknown_feedback_never_advances_or_rolls_back(tmp_path):
    app,_,writes,_,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        identity=plan(hub)['id'];hub.post(f'/api/fleet/releases/{identity}/pilot')
        record=wait(hub,identity,'awaiting_pilot')
        job_id=record['stages'][0]['jobs'][0]
        hub.app.state.fleet_jobs.update(job_id,status='unknown',edge_task_id=None,message='原反馈丢失')
        record['status']='pilot_running';hub.app.state.fleet_releases.save(record)
        wait(hub,identity,'paused')
        assert hub.post(f'/api/fleet/releases/{identity}/advance').status_code==409
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==409
        assert len(writes)==1


def test_partial_rollback_submission_is_not_complete_and_does_not_repeat_success(tmp_path):
    app,current,writes,_,_=setup(tmp_path)
    with TestClient(app()) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        identity=plan(hub)['id'];hub.post(f'/api/fleet/releases/{identity}/pilot');wait(hub,identity,'awaiting_pilot')
        hub.post(f'/api/fleet/releases/{identity}/approve',json={'note':'允许显式继续发布'})
        hub.post(f'/api/fleet/releases/{identity}/advance');wait(hub,identity,'complete')
        original=hub.app.state.fleet_dispatch
        async def interrupted(command,*args,**kwargs):
            if command.stations==['b']: raise ValueError('submission interrupted')
            return await original(command,*args,**kwargs)
        hub.app.state.fleet_dispatch=interrupted
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==409
        wait(hub,identity,'paused')
        deadline=time.monotonic()+5
        while current['a']!=OLD and time.monotonic()<deadline:time.sleep(.01)
        assert current=={'a':OLD,'b':NEW}
        hub.app.state.fleet_dispatch=original
        assert hub.post(f'/api/fleet/releases/{identity}/rollback').status_code==200
        wait(hub,identity,'rolled_back')
        assert current=={'a':OLD,'b':OLD} and len(writes)==4
