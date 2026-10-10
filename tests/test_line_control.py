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
