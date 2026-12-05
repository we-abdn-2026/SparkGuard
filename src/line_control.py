"""Auditable simulated stop latch; physical device adapters are not enabled."""

import json
import threading
from functools import wraps
import time
from typing import Literal, Protocol
import uuid

from pydantic import BaseModel, ConfigDict, Field


class StopPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool = False
    consecutive_frames: int = Field(default=3, ge=1, le=30)
    rule_types: list[Literal['optical', 'illumination', 'mechanical', 'product']] = Field(
        default_factory=lambda: ['optical'], min_length=1, max_length=4)


class LineAdapter(Protocol):
    kind: str

    def execute(self, command_id: str, action: str) -> dict:
        """Return explicit command identity and acknowledged device state, or fail."""
        ...


class SimulationSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    scenario: Literal['normal', 'delayed', 'rejected', 'timeout', 'disconnected'] = 'normal'
    delay_seconds: float = Field(default=1., ge=.1, le=5.)
    timeout_seconds: float = Field(default=2., ge=.1, le=5.)


class SimulatedLine:
    kind = 'simulator'

    def __init__(self):
        self.settings = SimulationSettings()
        self.cancel = threading.Event()

    def execute(self, command_id, action):
        setting = self.settings
        if setting.scenario == 'disconnected':
            raise ConnectionError('模拟连接已断开，未取得执行反馈')
        if setting.scenario == 'rejected':
            return {'command_id':command_id, 'state':'unknown', 'simulated':True,
                    'acknowledged':False, 'reason':'模拟器拒绝执行命令'}
        if setting.scenario in ('delayed', 'timeout'):
            wait = min(setting.delay_seconds, setting.timeout_seconds) if setting.scenario == 'delayed' else setting.timeout_seconds
            if self.cancel.wait(wait):
                raise RuntimeError('模拟执行中断，结果待确认')
            if setting.scenario == 'timeout' or setting.delay_seconds > setting.timeout_seconds:
                raise TimeoutError('模拟反馈超时，结果待确认')
        return {'command_id': command_id, 'state': 'stopped' if action == 'stop' else 'running',
                'simulated': True, 'acknowledged': True}


def serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return call


class LineControl:
    def __init__(self, store, session, adapter: LineAdapter | None = None, station_id='local'):
        self.lock = threading.RLock()
        self.worker = None
        self.closed = False
        self.store = store
        self.session = session
        self.station_id = station_id
        self.adapter = adapter or SimulatedLine()
        if self.adapter.kind != 'simulator':
            raise ValueError('实际设备控制尚未接入，当前只支持模拟适配器')
        with store.connect() as db:
            row = db.execute('SELECT payload FROM line_control WHERE id=1').fetchone()
        self.value = json.loads(row[0]) if row else {
            'state': 'running', 'policy': StopPolicy().model_dump(), 'streak': 0,
            'last_command': None, 'last_feedback': None, 'error': '', 'reason': '尚未启用自动停线'}
        # Restart disarms automatic triggering, never resumes or resends commands.
        self.value['policy'] = StopPolicy.model_validate(self.value['policy']).model_dump()
        self.value['policy']['enabled'] = False
        self.value['streak'] = 0
        was_pending = self.value['state'] == 'pending'
        if was_pending:
            self.value.update(state='unknown', error='上次命令执行结果未确认；不自动重发')
        if was_pending and self.value.get('last_command'):
            command = self.value['last_command']
            self._record('line_control_error', {'command_id':command['id'],'error':self.value['error']},command['session'])
        self.last_frame = None
        self.context = None
        self._record('line_control_restart', {'reason': '自动停线关闭，已保存的停线状态保留'})

    def _record(self, kind, payload, session=None):
        with self.store.connect() as db:
            self.store.append(session or self.session, kind, time.time(), {'simulated': True, 'station_id':self.station_id, **payload}, connection=db)
            if kind == 'line_command':
                db.execute('INSERT INTO line_commands(id,created,session,command,result,error) VALUES(?,?,?,?,?,?)',
                           (payload['id'], payload['created'], payload['session'], json.dumps(payload,ensure_ascii=False), 'pending', ''))
            elif kind in ('line_feedback', 'line_control_error'):
                db.execute('UPDATE line_commands SET result=?,feedback=?,error=? WHERE id=?',
                           ('succeeded' if kind=='line_feedback' else 'unknown',
                            json.dumps(payload.get('feedback'),ensure_ascii=False), payload.get('error',''), payload['command_id']))
            elif kind == 'line_confirmation':
                db.execute('UPDATE line_commands SET confirmation=? WHERE id=?',
                           (json.dumps(payload,ensure_ascii=False), payload['command_id']))
            db.execute('INSERT INTO line_control(id,payload) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                       (json.dumps(self.value, ensure_ascii=False, allow_nan=False),))

    @serialized
    def snapshot(self):
        return {**json.loads(json.dumps(self.value)), 'adapter': 'simulator', 'physical_connected': False,
                'station_id':self.station_id, 'simulation': self.adapter.settings.model_dump()}

    @serialized
    def configure(self, policy, latest):
        policy = StopPolicy.model_validate(policy).model_dump()
        if policy['enabled'] and self.value['state'] != 'running':
            raise RuntimeError('请先人工确认模拟产线状态，再启用自动停线')
        previous = self.snapshot()
        self.value.update(policy=policy, streak=0, reason='等待启用后的新测量' if policy['enabled'] else '自动停线已关闭')
        self.last_frame = (latest['session'], latest['frame']) if latest else None
        self.context = None
        try: self._record('line_control_policy', {'policy': policy})
        except Exception:
            self.value = {key: previous[key] for key in self.value}
            raise
        return self.snapshot()

    @serialized
    def interrupt(self, reason):
        self.value['streak'] = 0
        self.value['reason'] = reason

    def apply_regime_reset_in_tx(self, db, *, session: str, regime_id: str, version_id: str, actor: str):
        """Persist line-control streak/context reset & auto-stop disarm in caller's transaction.

        Preserves `stopped` and `unknown` latches; only returns an in-memory commit callback
        so a transaction rollback leaves live `LineControl` state untouched.
        """
        with self.lock:
            if self.value['state'] == 'pending':
                raise RuntimeError('模拟控制命令待反馈，请等待完成后切换工况')
            next_value = json.loads(json.dumps(self.value))
            next_value['streak'] = 0
            next_value['policy'] = {**next_value['policy'], 'enabled': False}
            if next_value['state'] == 'running':
                next_value['reason'] = '工况已切换，自动停线已关闭，须重新显式启用'
            self.store.append(
                session,
                'line_control_context_reset',
                time.time(),
                {
                    'simulated': True,
                    'station_id': self.station_id,
                    'reason': 'regime_activated',
                    'regime_id': regime_id,
                    'version_id': version_id,
                    'actor': actor,
                    'preserved_state': next_value['state'],
                    'policy_enabled': False,
                },
                connection=db,
            )
            db.execute(
                'INSERT INTO line_control(id,payload) VALUES(1,?) '
                'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                (json.dumps(next_value, ensure_ascii=False, allow_nan=False),),
            )

            def commit_memory():
                with self.lock:
                    self.session = session
                    self.value = next_value
                    self.last_frame = None
                    self.context = None

            return commit_memory

    @serialized
    def observe(self, latest):
        frame = (latest['session'], latest['frame'])
        if frame == self.last_frame: return
        previous = self.last_frame
        self.last_frame = frame
        context = (latest['session'], latest['baseline_generation'])
        if context != self.context or (previous and (previous[0] != frame[0] or frame[1] != previous[1]+1)):
            self.value['streak'] = 0
        self.context = context
        if not self.value['policy']['enabled'] or self.value['state'] != 'running': return
        report = latest['rule_report']
        eligible = (not latest['warmup'] and latest['detection']['status'] == 'ok' and
                    report['drift_detected'] and report['drift_type'] in self.value['policy']['rule_types'])
        if not eligible:
            self.interrupt('该帧未满足触发条件；不可用和预热帧不计数')
            return
        self.value['streak'] += 1
        self.value['reason'] = f"连续触发 {self.value['streak']} 帧"
        if self.value['streak'] >= self.value['policy']['consecutive_frames']:
            self._execute('stop', 'automatic_rule', latest)

    def _execute(self, action, reason, latest=None, actor='system'):
        if self.closed:
            raise RuntimeError('模拟控制器正在关闭')
        command = {'id': uuid.uuid4().hex, 'station_id':self.station_id, 'action': action, 'reason': reason,
                   'session': self.session, 'measurement': None if latest is None else {
                       key: latest[key] for key in ('session', 'frame', 'baseline_generation')},
                   'incident_id': (latest or {}).get('alert', {}).get('episode', {}).get('incident_id')
                       if (latest or {}).get('alert', {}).get('episode') else None,
                   'policy': self.value['policy'].copy(), 'created': time.time(), 'actor':actor,
                   'simulation':self.adapter.settings.model_dump()}
        prior = self.snapshot()
        self.value.update(state='pending', last_command=command, last_feedback=None, error='')
        try: self._record('line_command', command)
        except Exception:
            self.value = {key: prior[key] for key in self.value}
            raise
        if self.adapter.settings.scenario != 'normal':
            self.worker = threading.Thread(target=self._finish, args=(command,), name='simulated-line-command', daemon=True)
            self.worker.start()
            return self.snapshot()
        self._finish(command)
        return self.snapshot()

    def _finish(self, command):
        feedback = None
        try:
            feedback = self.adapter.execute(command['id'], command['action'])
            expected = 'stopped' if command['action'] == 'stop' else 'running'
            if (not isinstance(feedback,dict) or feedback.get('command_id') != command['id'] or feedback.get('state') != expected or
                    feedback.get('simulated') is not True or feedback.get('acknowledged') is not True):
                raise RuntimeError(feedback.get('reason') if isinstance(feedback,dict) and feedback.get('reason') else '模拟执行反馈缺失或与命令不匹配')
            with self.lock:
                if self.closed: return
                self.value.update(state=expected, last_feedback=feedback, streak=0,
                                  reason='模拟停线已确认' if command['action']=='stop' else '人工复位已确认')
                self._record('line_feedback', {'command_id':command['id'], 'feedback':feedback}, command['session'])
        except Exception as exc:
            with self.lock:
                if self.closed: return
                self.value.update(state='unknown', last_feedback=feedback, error=str(exc), streak=0, reason='执行结果待确认')
                self.value['policy']['enabled'] = False
                self._record('line_control_error', {'command_id':command['id'], 'error':str(exc), 'feedback':feedback}, command['session'])

    @serialized
    def configure_simulation(self, settings):
        if self.value['state']=='pending':
            raise RuntimeError('模拟命令待反馈，不能修改执行场景')
        setting = SimulationSettings.model_validate(settings)
        prior = self.adapter.settings
        self.adapter.settings = setting
        try:
            self._record('line_simulation', {'settings':setting.model_dump()})
        except Exception:
            self.adapter.settings = prior
            raise
        return self.snapshot()

    @serialized
    def confirm(self, note, state, actor='operator'):
        if self.value['state']!='unknown' or state not in ('running','stopped') or len(note.strip())<3:
            raise ValueError('仅待确认状态允许人工确认；请选择模拟状态并填写说明')
        prior = self.snapshot()
        command = self.value['last_command']
        self.value.update(state=state, streak=0, error='', reason='人工确认模拟状态；自动触发已关闭')
        self.value['policy']['enabled']=False
        try:
            self._record('line_confirmation', {'command_id':command['id'], 'state':state, 'note':note.strip(),
                                               'actor':actor, 'created':time.time()}, command['session'])
        except Exception:
            self.value = {key:prior[key] for key in self.value}
            raise
        return self.snapshot()

    def history(self, before=None, limit=20):
        with self.store.connect() as db:
            rows = db.execute('SELECT id,created,session,command,result,feedback,error,confirmation,rowid FROM line_commands '
                              'WHERE rowid < ? ORDER BY rowid DESC LIMIT ?', (before or 2**63-1,limit+1)).fetchall()
        items = [{'simulated':True,'station_id':self.station_id,'id':r[0],'created':r[1],'session':r[2],'command':json.loads(r[3]),'result':r[4],
                  'feedback':json.loads(r[5]) if r[5] else None,'error':r[6],
                  'confirmation':json.loads(r[7]) if r[7] else None} for r in rows[:limit]]
        return {'items':items, 'next_cursor':rows[limit-1][8] if len(rows)>limit else None}

    def close(self):
        with self.lock:
            self.closed = True
            self.adapter.cancel.set()
            if self.value['state']=='pending':
                command = self.value['last_command']
                self.value.update(state='unknown',error='关闭前未取得反馈，结果待确认',streak=0)
                self.value['policy']['enabled']=False
                self._record('line_control_error', {'command_id':command['id'],'error':self.value['error']},command['session'])
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2)

    @serialized
    def manual_stop(self, latest, actor='operator'):
        if self.value['state'] != 'running':
            raise RuntimeError('模拟产线已停线或状态待确认，不重复发送停线命令')
        return self._execute('stop', 'operator_test', latest, actor)

    @serialized
    def reset(self, note, actor='operator'):
        if not note.strip(): raise ValueError('请填写人工复位说明')
        if self.value['state'] not in ('stopped', 'unknown'):
            raise RuntimeError('当前无需人工复位')
        self.value['policy']['enabled'] = False
        self.last_frame = None
        self.context = None
        return self._execute('reset', note.strip()[:2000], actor=actor)
