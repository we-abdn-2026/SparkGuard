import json
import sqlite3
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from src.fleet import create_fleet
from src.fleet_backup import backup_fleet, restore_fleet
from src.fleet_jobs import FleetJobs, JobRequest
from src.fleet_registry import FleetRegistry
from src.remote_access import RemoteAccess
from src.remote_identity import IdentityStore, UserDraft


def data(tmp_path):
    registry=FleetRegistry(tmp_path/'fleet.sqlite',[{'id':'a','name':'A','endpoint':'http://a','key':'x'*48}])
    jobs=FleetJobs(registry)
    record=jobs.create(JobRequest(stations=['a'],action='start'),'admin')[0]
    jobs.update(record['id'],status='sending',edge_task_id='a'*32)
    with registry.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS fleet_releases (id TEXT PRIMARY KEY,record TEXT NOT NULL)')
        db.execute('INSERT INTO fleet_releases VALUES (?,?)',('release',json.dumps({'id':'release','status':'batch_running','stages':[]})))
    accounts=IdentityStore(tmp_path/'accounts.sqlite')
    accounts.save_user(UserDraft(username='admin',password='a-long-secret-password',role='admin'))
    accounts.intent({'username':'admin','role':'admin'},'POST','/api/fleet/jobs')
    return registry,jobs,record,accounts


def test_online_snapshot_restore_inactive_preserves_original_and_credentials(tmp_path):
    registry,jobs,record,accounts=data(tmp_path)
    package=tmp_path/'protected.zip'
    result=backup_fleet(registry.path,accounts.path,package)
    assert 'x'*48 not in json.dumps(result) and 'a-long-secret-password' not in json.dumps(result)
    restored=tmp_path/'restore'
    restore_fleet(package,restored)
    assert jobs.get(record['id'])['status']=='sending' and registry.get('a')['enabled']
    with sqlite3.connect(restored/'fleet.sqlite') as db:
        assert db.execute('SELECT enabled,revision FROM inventory').fetchone()==(0,2)
        row=db.execute('SELECT record FROM fleet_jobs').fetchone()
        assert json.loads(row[0])['status']=='unknown' and json.loads(row[0])['edge_task_id']=='a'*32
        release=json.loads(db.execute('SELECT record FROM fleet_releases').fetchone()[0])
        assert release['status']=='paused' and release['restart_interrupted']
    copy=IdentityStore(restored/'accounts.sqlite')
    assert copy.authenticate('admin','a-long-secret-password')['role']=='admin'
    assert copy.audit()['items'][0]['result']=='unknown_after_restore'
    assert json.loads((restored/'fleet.json').read_text())=={'stations':[]}
    before=package.read_bytes()
    with pytest.raises(ValueError): backup_fleet(registry.path,accounts.path,package)
    with pytest.raises(ValueError): restore_fleet(package,restored)
    assert package.read_bytes()==before


@pytest.mark.parametrize('mutation',['digest','protocol','traversal','duplicate','compressed'])
def test_corrupt_and_untrusted_packages_never_publish(tmp_path,mutation):
    registry,_,_,accounts=data(tmp_path)
    good=tmp_path/'good.zip'; backup_fleet(registry.path,accounts.path,good)
    with zipfile.ZipFile(good) as archive:
        members={name:archive.read(name) for name in archive.namelist()}
    manifest=json.loads(members['manifest.json'])
    if mutation=='digest': manifest['files']['fleet.sqlite']['sha256']='a'*64
    if mutation=='protocol': manifest['protocol']='unknown'
    members['manifest.json']=json.dumps(manifest).encode()
    bad=tmp_path/'bad.zip'
    with zipfile.ZipFile(bad,'w',compression=zipfile.ZIP_DEFLATED if mutation=='compressed' else zipfile.ZIP_STORED) as archive:
        for name,value in members.items(): archive.writestr(name,value)
        if mutation=='traversal': archive.writestr('../escape',b'x')
        if mutation=='duplicate': archive.writestr('fleet.sqlite',members['fleet.sqlite'])
    with pytest.raises(ValueError): restore_fleet(bad,tmp_path/'restore')
    assert not (tmp_path/'restore').exists() and not (tmp_path/'escape').exists()


def test_api_role_ack_and_restored_gateway_starts_disabled(tmp_path):
    registry,_,_,accounts=data(tmp_path)
    accounts.save_user(UserDraft(username='viewer',password='a-long-view-password',role='viewer'))
    config=tmp_path/'fleet.json'; config.write_text(json.dumps({'stations':[]}))
    def offline(request): raise httpx.ConnectError('offline')
    app=create_fleet(config,RemoteAccess('y'*48,'http://testserver',identity_path=accounts.path),httpx.MockTransport(offline),registry.path)
    with TestClient(app) as client:
        client.post('/api/access/login',json={'username':'viewer','password':'a-long-view-password'})
        assert client.get('/api/fleet/operations').status_code==403
        client.post('/api/access/logout',json={})
        client.post('/api/access/login',json={'username':'admin','password':'a-long-secret-password'})
        package=tmp_path/'copy.zip'
        assert client.post('/api/fleet/operations/backup',json={'destination':str(package)}).status_code==422
        assert not package.exists()
        assert client.post('/api/fleet/operations/backup',json={'destination':str(package),'acknowledge_credentials':True}).status_code==200
        restored=tmp_path/'restored'
        assert client.post('/api/fleet/operations/restore',json={'source':str(package),'destination':str(restored),'acknowledge_credentials':True}).status_code==200
    restored_app=create_fleet(restored/'fleet.json',RemoteAccess('z'*48,'http://testserver',identity_path=restored/'accounts.sqlite'),httpx.MockTransport(offline),restored/'fleet.sqlite')
    with TestClient(restored_app) as client:
        client.post('/api/access/login',json={'username':'admin','password':'a-long-secret-password'})
        assert client.get('/api/fleet').json()['stations'][0]['status']=='disabled'
