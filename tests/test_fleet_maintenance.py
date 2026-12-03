import hashlib
import json
import time
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from src.api.app import create_app
from src.fleet import create_fleet
from src.fleet_jobs import FleetJobs, JobRequest
from src.fleet_registry import FleetRegistry
from src.remote_access import RemoteAccess
from src.inspection.transfer import build_bundle, unpack_bundle
from test_model_assets import fixture_recipe

KEY = 's'*48


def setup(tmp_path, transport):
    (tmp_path/'a.key').write_text(KEY)
    config = tmp_path/'fleet.json'
    config.write_text(json.dumps({'stations':[{'id':'a','name':'A','endpoint':'http://a','token_file':'a.key'}]}))
    return create_fleet(config,RemoteAccess(KEY,'http://testserver'),httpx.MockTransport(transport))


def wait_job(hub, job_id, status):
    deadline = time.monotonic()+5
    while time.monotonic()<deadline:
        record = next(row for row in hub.get('/api/fleet/jobs').json()['items'] if row['id']==job_id)
        if record['status']==status: return record
        time.sleep(.02)
    raise AssertionError(record)


def test_deployment_tracks_edge_terminal_and_single_dispatch(tmp_path):
    writes = []
    task_id = 'a'*32
    def transport(request):
        headers = {'x-spark-station-id':'a','x-spark-protocol':'1'}
        if request.method=='POST':
            writes.append(request)
            return httpx.Response(202,headers=headers,json={'task_id':task_id})
        if request.url.path.startswith('/api/model/tasks/'):
            return httpx.Response(200,headers=headers,json={'id':task_id,'action':'check','status':'succeeded','stage':'连接检查完成'})
        return httpx.Response(200,headers=headers,json={'protocol':'1'})
    with TestClient(setup(tmp_path,transport)) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        response = hub.post('/api/fleet/jobs',json={'stations':['a'],'action':'check'})
        job = response.json()['jobs'][0]
        record = wait_job(hub,job['id'],'succeeded')
        assert record['edge_task_id']==task_id and len(writes)==1
        assert hub.post('/api/fleet/jobs',json={'stations':['a','a'],'action':'check'}).status_code==409
        assert hub.post('/api/fleet/jobs',json={'stations':['a'],'action':'prepare','target':'unknown'}).status_code==422


def test_lost_feedback_blocks_resend_until_explicit_confirmation(tmp_path):
    writes = []
    def transport(request):
        if request.method=='POST':
            writes.append(request)
            raise httpx.ReadTimeout('lost response')
        return httpx.Response(200,headers={'x-spark-station-id':'a','x-spark-protocol':'1'},json={'protocol':'1'})
    with TestClient(setup(tmp_path,transport)) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        job = hub.post('/api/fleet/jobs',json={'stations':['a'],'action':'start'}).json()['jobs'][0]
        wait_job(hub,job['id'],'unknown')
        assert len(writes)==1
        assert hub.post('/api/fleet/jobs',json={'stations':['a'],'action':'start'}).status_code==409
        assert hub.post('/api/fleet/jobs/'+job['id']+'/confirm',json={'note':'已在原边缘核对，保留未确认结果'}).status_code==200
        assert hub.get('/api/fleet/jobs').json()['items'][0]['status']=='manually_resolved'
    restored = setup(tmp_path,transport)
    with TestClient(restored) as hub:
        hub.post('/api/access/login',json={'key':KEY})
        assert len(writes)==1
        assert 'confirmation' in hub.get('/api/fleet/jobs').json()['items'][0]


def test_gateway_restart_preserves_edge_task_identity_without_dispatch(tmp_path):
    registry = FleetRegistry(tmp_path/'fleet.sqlite',[{'id':'a','name':'A','endpoint':'http://a','key':KEY}])
    jobs = FleetJobs(registry)
    record = jobs.create(JobRequest(stations=['a'],action='prepare'),'admin')[0]
    jobs.update(record['id'],status='running',edge_task_id='a'*32)
    restored = FleetJobs(registry)
    assert restored.get(record['id'])['status']=='unknown'
    assert restored.get(record['id'])['edge_task_id']=='a'*32
    with pytest.raises(ValueError,match='待核对'):
        restored.create(JobRequest(stations=['a'],action='start'),'admin')


def test_visual_bundle_real_http_proxy_preserves_identity_and_baseline(tmp_path, monkeypatch):
    imports = tmp_path/'imports'; imports.mkdir()
    source,recipe,weight = fixture_recipe(imports)
    monkeypatch.setattr('src.inspection.vision_model.WEIGHTS_SHA256',weight)
    with TestClient(create_app(tmp_path/'edge.db',False,RemoteAccess(KEY,'http://a','a'))) as edge:
        def transport(request):
            response=edge.request(request.method,str(request.url),headers=dict(request.headers),content=request.read())
            return httpx.Response(response.status_code,headers=response.headers,content=response.content)
        with TestClient(setup(tmp_path,transport)) as hub:
            hub.post('/api/access/login',json={'key':KEY})
            identity = hub.post('/api/fleet/assets',json={'path':str(source),'name':'配方传输夹具'}).json()['id']
            before = hub.get('/stations/a/api/state').json()['baseline_generation']
            job = hub.post('/api/fleet/jobs',json={'stations':['a'],'action':'distribute-vision','target':identity}).json()['jobs'][0]
            wait_job(hub,job['id'],'succeeded')
            catalog = hub.get('/stations/a/api/vision/models').json()
            assert catalog['assets'][0]['id']==identity and catalog['assets'][0]['file_status']=='compatible'
            assert hub.get('/stations/a/api/state').json()['baseline_generation']==before
            assert hub.get('/stations/a/api/state').json()['vision_runtime']['status']=='disabled'
            assert (tmp_path/'edge.db-vision-models'/identity/'recipe.json').read_bytes()==(source/'recipe.json').read_bytes()


def test_bundle_rejects_traversal_duplicates_and_digest_mismatch(tmp_path):
    for filename in ('../escape','/escape'):
        bundle = tmp_path/'unsafe.zip'
        with zipfile.ZipFile(bundle,'w') as archive: archive.writestr(filename,b'unsafe')
        target = tmp_path/'target'; target.mkdir(exist_ok=True)
        with pytest.raises(ValueError): unpack_bundle(bundle,target)
    with TestClient(create_app(tmp_path/'edge.db',False)) as edge:
        response = edge.post('/api/vision/models/transfer?name=test&model_id='+'a'*64,
                             content=b'invalid',headers={'x-spark-bundle-sha256':'b'*64})
        assert response.status_code==422
        assert edge.get('/api/vision/models').json()['assets']==[]
