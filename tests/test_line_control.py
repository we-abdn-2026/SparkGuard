import sqlite3

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.line_control import LineControl, SimulatedLine
from src.storage import EvidenceStore


def frame(number, generation=1, drift=True, status='ok', warmup=False):
    return {'session':'s','frame':number,'baseline_generation':generation,'warmup':warmup,
            'detection':{'status':status},'rule_report':{'drift_detected':drift,'drift_type':'optical'},
            'alert':{'episode':{'incident_id':10}}}


def enabled(count=3):
    return {'enabled':True,'consecutive_frames':count,'rule_types':['optical']}


def test_consecutive_eligible_frames_stop_once_and_never_auto_resume(tmp_path):
    store=EvidenceStore(tmp_path/'evidence.db'); control=LineControl(store,'s')
    control.configure(enabled(),frame(1))
    control.observe(frame(1))  # Existing measurement is never reprocessed.
    control.observe(frame(2)); control.observe(frame(2))
    assert control.snapshot()['streak']==1
    control.observe(frame(3)); control.observe(frame(4))
    assert control.snapshot()['state']=='stopped'
    command=control.snapshot()['last_command']
    assert command['measurement']['frame']==4 and command['incident_id']==10
    control.observe(frame(5)); control.observe(frame(6,drift=False))
    assert control.snapshot()['state']=='stopped'
    assert len(store.all_events('s','line_command'))==1
    assert control.reset('人工确认模拟工位后复位')['state']=='running'
    assert not control.snapshot()['policy']['enabled']
    restarted=LineControl(store,'s2')
    assert restarted.snapshot()['state']=='running'
    assert not restarted.snapshot()['policy']['enabled']


@pytest.mark.parametrize('gap',[{'status':'failed'},{'warmup':True},{'drift':False}])
def test_unavailable_warmup_clear_frames_break_streak(tmp_path,gap):
    control=LineControl(EvidenceStore(tmp_path/'evidence.db'),'s')
    control.configure(enabled(),frame(1));control.observe(frame(2));control.observe(frame(3,**gap));control.observe(frame(4))
    assert control.snapshot()['streak']==1 and control.snapshot()['state']=='running'
    control.interrupt('采集失败');control.observe(frame(5))
    assert control.snapshot()['streak']==1


def test_generation_session_and_missing_frame_break_streak(tmp_path):
    control=LineControl(EvidenceStore(tmp_path/'evidence.db'),'s')
    control.configure(enabled(),frame(1));control.observe(frame(2));control.observe(frame(3,generation=2))
    assert control.snapshot()['streak']==1
    control.observe(frame(5,generation=2));assert control.snapshot()['streak']==1
    changed=frame(6,generation=2);changed['session']='s2';control.session='s2';control.observe(changed)
    assert control.snapshot()['streak']==1


def test_failed_ack_is_unknown_disarmed_and_not_retried_on_restart(tmp_path):
    class NoAck(SimulatedLine):
        def execute(self,command_id,action): return {'command_id':'wrong','state':'stopped'}
    store=EvidenceStore(tmp_path/'evidence.db');control=LineControl(store,'s',NoAck())
    control.configure(enabled(1),None);control.observe(frame(1))
    assert control.snapshot()['state']=='unknown'
    assert not control.snapshot()['policy']['enabled']
    assert control.snapshot()['error']
    restarted=LineControl(store,'s2')
    assert restarted.snapshot()['state']=='unknown'
    assert len(store.all_events('s','line_command'))==1
    with pytest.raises(RuntimeError):restarted.configure(enabled(),None)
    assert restarted.reset('确认模拟状态')['state']=='running'


def test_intent_must_be_persisted_before_any_adapter_call(tmp_path,monkeypatch):
    calls=[]
    class Recording(SimulatedLine):
        def execute(self,*args):calls.append(args);return super().execute(*args)
    store=EvidenceStore(tmp_path/'evidence.db');control=LineControl(store,'s',Recording())
    original=store.append
    def fail(session,kind,*args,**kwargs):
        if kind=='line_command':raise sqlite3.OperationalError('disk full')
        return original(session,kind,*args,**kwargs)
    monkeypatch.setattr(store,'append',fail)
    with pytest.raises(sqlite3.OperationalError):control.manual_stop(frame(1))
    assert not calls and control.snapshot()['state']=='running'


def test_stop_state_survives_restart_but_auto_trigger_never_rearms(tmp_path):
    store=EvidenceStore(tmp_path/'evidence.db');control=LineControl(store,'s')
    control.manual_stop(frame(1))
    restarted=LineControl(store,'s2')
    assert restarted.snapshot()['state']=='stopped'
    assert not restarted.snapshot()['policy']['enabled']
    assert restarted.snapshot()['last_feedback']['simulated']


def test_restart_after_persisted_intent_requires_confirmation_and_never_resends(tmp_path):
    class Interrupted(SimulatedLine):
        def execute(self, command_id, action):
            raise SystemExit('simulated process interruption')
    store = EvidenceStore(tmp_path/'evidence.db')
    control = LineControl(store, 's', Interrupted())
    control.configure(enabled(), None)
    with pytest.raises(SystemExit):
        control.manual_stop(frame(1))
    assert control.snapshot()['state'] == 'pending'
    restarted = LineControl(store, 's2')
    assert restarted.snapshot()['state'] == 'unknown'
    assert not restarted.snapshot()['policy']['enabled']
    assert restarted.snapshot()['last_feedback'] is None
    assert len(store.all_events('s', 'line_command')) == 1
    assert not store.all_events('s2', 'line_command')


def test_feedback_storage_failure_remains_unknown_and_disarmed(tmp_path, monkeypatch):
    store = EvidenceStore(tmp_path/'evidence.db')
    control = LineControl(store, 's')
    control.configure(enabled(), None)
    original = store.append
    def fail_feedback(session, kind, *args, **kwargs):
        if kind == 'line_feedback':
            raise sqlite3.OperationalError('disk full')
        return original(session, kind, *args, **kwargs)
    monkeypatch.setattr(store, 'append', fail_feedback)
    result = control.manual_stop(frame(1))
    assert result['state'] == 'unknown' and result['error'] == 'disk full'
    assert not result['policy']['enabled']
    assert not store.all_events('s', 'line_feedback')
    assert LineControl(store, 's2').snapshot()['state'] == 'unknown'


def test_api_synthetic_rule_stop_export_and_manual_reset(tmp_path):
    with TestClient(create_app(tmp_path/'evidence.db',False)) as client:
        assert client.get('/api/state').json()['line_control']['adapter']=='simulator'
        assert client.post('/api/line-control/policy',json=enabled()).status_code==200
        client.post('/api/scenario',json={'scenario':'focus_change','intensity':.8})
        for _ in range(3):assert client.post('/api/capture',json={'action':'sample'}).status_code==200
        state=client.get('/api/state').json()['line_control']
        assert state['state']=='stopped' and state['last_feedback']['acknowledged']
        client.post('/api/scenario',json={'scenario':'none','intensity':0})
        for _ in range(4):client.post('/api/capture',json={'action':'sample'})
        assert client.get('/api/state').json()['line_control']['state']=='stopped'
        assert client.post('/api/line-control/reset',json={'note':' '}).status_code==400
        assert client.post('/api/line-control/reset',json={'note':'人工确认演示恢复'}).json()['state']=='running'
        events=client.get('/api/export').json()['events']
        assert all(e['payload']['simulated'] for e in events if e['kind'].startswith('line_'))
        assert any(e['kind']=='line_command' for e in events)
        assert any(e['kind']=='line_feedback' for e in events)
        assert client.post('/api/line-control/policy',json={**enabled(),'adapter':'plc'}).status_code==422


@pytest.mark.parametrize('scenario', ['delayed','rejected','timeout','disconnected'])
def test_bounded_simulated_feedback_and_durable_confirmation(tmp_path, scenario):
    import time
    store=EvidenceStore(tmp_path/'evidence.db');control=LineControl(store,'s')
    control.configure_simulation({'scenario':scenario,'delay_seconds':.1,'timeout_seconds':.2})
    response=control.manual_stop(frame(1),'alice')
    assert response['state']=='pending'  # Async feedback never blocks sampling's lock.
    control.worker.join(2)
    history=control.history()['items'][0]
    assert history['command']['actor']=='alice'
    assert history['command']['simulation']['scenario']==scenario
    if scenario=='delayed':
        assert control.snapshot()['state']=='stopped' and history['result']=='succeeded'
    else:
        assert control.snapshot()['state']=='unknown' and history['result']=='unknown'
        command=control.snapshot()['last_command']['id']
        control.confirm('已人工检查模拟状态','stopped','bob')
        assert control.snapshot()['state']=='stopped'
        assert control.snapshot()['last_command']['id']==command
        history=control.history()['items'][0]
        assert history['result']=='unknown' and history['confirmation']['actor']=='bob'
        assert len(store.all_events('s','line_command'))==1
    restarted=LineControl(store,'s2')
    assert restarted.snapshot()['simulation']['scenario']=='normal'
    assert not restarted.snapshot()['policy']['enabled']
    restored_history = restarted.history()['items'][0]
    assert restored_history['id']==history['id']
    assert restored_history['feedback']==history['feedback'] and restored_history['confirmation']==history['confirmation']


def test_pending_shutdown_preserves_unknown_without_late_success(tmp_path):
    store=EvidenceStore(tmp_path/'evidence.db');control=LineControl(store,'s')
    control.configure_simulation({'scenario':'delayed','delay_seconds':5,'timeout_seconds':5})
    control.manual_stop(frame(1))
    with pytest.raises(RuntimeError,match='待反馈'):
        control.configure_simulation({'scenario':'normal'})
    control.close()
    assert not control.worker.is_alive()
    assert control.snapshot()['state']=='unknown'
    assert control.history()['items'][0]['result']=='unknown'
    assert not store.all_events('s','line_feedback')


def test_history_pagination_tied_times_and_legacy_migration(tmp_path, monkeypatch):
    store=EvidenceStore(tmp_path/'evidence.db'); control=LineControl(store,'s')
    monkeypatch.setattr('src.line_control.time.time',lambda:123.)
    for _ in range(4):
        control.manual_stop(frame(1));control.reset('检查后人工复位')
    first=control.history(limit=3);second=control.history(first['next_cursor'],3);third=control.history(second['next_cursor'],3)
    ids=[row['id'] for page in (first,second,third) for row in page['items']]
    assert len(ids)==8 and len(set(ids))==8
    with store.connect() as db:
        db.execute('DROP TABLE line_commands')
        db.execute('PRAGMA user_version=0')  # Recreate a pre-versioned database.
    restored=LineControl(EvidenceStore(store.path),'s2')
    assert all(row['result']=='succeeded' for row in restored.history()['items'])


def test_delay_leaves_sampling_available_and_api_confirmation(tmp_path, monkeypatch):
    import threading
    import time
    with TestClient(create_app(tmp_path/'evidence.db',False)) as client:
        adapter = client.app.state.station.line_control.adapter
        entered, release = threading.Event(), threading.Event()
        execute = adapter.execute
        def held(command_id, action):
            entered.set()
            if not release.wait(5): raise TimeoutError('test release missing')
            return {'command_id':command_id,'state':'stopped' if action=='stop' else 'running','simulated':True,'acknowledged':True}
        monkeypatch.setattr(adapter,'execute',held)
        client.post('/api/line-control/simulation',json={'scenario':'delayed','delay_seconds':1,'timeout_seconds':2})
        try:
            assert client.post('/api/line-control/stop').json()['state']=='pending'
            assert entered.wait(1)
            assert client.post('/api/capture',json={'action':'sample'}).status_code==200
            assert client.get('/api/state').json()['line_control']['state']=='pending'
        finally:
            release.set()
            client.app.state.station.line_control.worker.join(2)
        assert client.get('/api/state').json()['line_control']['state']=='stopped'
        client.post('/api/line-control/reset',json={'note':'人工复位'})
        client.app.state.station.line_control.worker.join(2)
        monkeypatch.setattr(adapter,'execute',execute)
        client.post('/api/line-control/simulation',json={'scenario':'disconnected'})
        client.post('/api/line-control/stop')
        client.app.state.station.line_control.worker.join(2)
        assert client.get('/api/state').json()['line_control']['state']=='unknown'
        assert client.post('/api/line-control/confirm',json={'state':'running','note':'已核对模拟运行状态'}).json()['state']=='running'
        row=client.get('/api/line-control/history').json()['items'][0]
        assert row['result']=='unknown' and row['confirmation']['actor']=='local-operator'


def test_storage_maintenance_cannot_race_pending_control_feedback(tmp_path):
    with TestClient(create_app(tmp_path/'evidence.db',False)) as client:
        client.post('/api/line-control/simulation',json={'scenario':'delayed','delay_seconds':5,'timeout_seconds':5})
        assert client.post('/api/line-control/stop').json()['state']=='pending'
        response = client.post('/api/maintenance/workspace-backup')
        assert response.status_code == 409 and '控制反馈' in response.json()['detail']
        assert client.get('/api/state').json()['line_control']['state']=='pending'
        client.app.state.station.line_control.close()
        assert client.post('/api/maintenance/workspace-backup').status_code == 200


def test_control_shutdown_storage_failure_still_closes_models_and_capture(tmp_path, monkeypatch):
    from src.api.service import Workstation
    station = Workstation(tmp_path/'evidence.db')
    closed = []
    close_models, close_monitor = station.models.close, station.monitor.close
    def fail_control(): raise sqlite3.OperationalError('control journal full')
    def models():
        closed.append('models'); close_models()
    def monitor():
        closed.append('monitor'); close_monitor()
    monkeypatch.setattr(station.line_control,'close',fail_control)
    monkeypatch.setattr(station.models,'close',models)
    monkeypatch.setattr(station.monitor,'close',monitor)
    with pytest.raises(sqlite3.OperationalError,match='journal full'):
        station.close()
    assert closed == ['models','monitor'] and station.stop.is_set()
