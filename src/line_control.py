"""Auditable simulated stop latch; physical device adapters are not enabled."""

import json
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


class SimulatedLine:
    kind = 'simulator'

    def execute(self, command_id, action):
        return {'command_id': command_id, 'state': 'stopped' if action == 'stop' else 'running',
                'simulated': True, 'acknowledged': True}


class LineControl:
    def __init__(self, store, session, adapter: LineAdapter | None = None, station_id='local'):
        self.store = store
        self.session = session
        self.station_id = station_id
        self.adapter = adapter or SimulatedLine()
        if self.adapter.kind != 'simulator':
            raise ValueError('实际设备控制尚未接入，当前只支持模拟适配器')
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS line_control (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
            row = db.execute('SELECT payload FROM line_control WHERE id=1').fetchone()
        self.value = json.loads(row[0]) if row else {
            'state': 'running', 'policy': StopPolicy().model_dump(), 'streak': 0,
            'last_command': None, 'last_feedback': None, 'error': '', 'reason': '尚未启用自动停线'}
        # Restart disarms automatic triggering, never resumes or resends commands.
        self.value['policy'] = StopPolicy.model_validate(self.value['policy']).model_dump()
        self.value['policy']['enabled'] = False
        self.value['streak'] = 0
        if self.value['state'] == 'pending':
            self.value.update(state='unknown', error='上次命令执行结果未确认；不自动重发')
        self.last_frame = None
        self.context = None
        self._record('line_control_restart', {'reason': '自动停线关闭，已保存的停线状态保留'})

    def _record(self, kind, payload):
        with self.store.connect() as db:
            self.store.append(self.session, kind, time.time(), {'simulated': True, 'station_id':self.station_id, **payload}, connection=db)
            db.execute('INSERT INTO line_control(id,payload) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                       (json.dumps(self.value, ensure_ascii=False, allow_nan=False),))

    def snapshot(self):
        return {**json.loads(json.dumps(self.value)), 'adapter': 'simulator', 'physical_connected': False,
                'station_id':self.station_id}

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

    def interrupt(self, reason):
        self.value['streak'] = 0
        self.value['reason'] = reason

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

    def _execute(self, action, reason, latest=None):
        command = {'id': uuid.uuid4().hex, 'station_id':self.station_id, 'action': action, 'reason': reason,
                   'session': self.session, 'measurement': None if latest is None else {
                       key: latest[key] for key in ('session', 'frame', 'baseline_generation')},
                   'incident_id': (latest or {}).get('alert', {}).get('episode', {}).get('incident_id')
                       if (latest or {}).get('alert', {}).get('episode') else None,
                   'policy': self.value['policy'].copy(), 'created': time.time()}
        prior = self.snapshot()
        self.value.update(state='pending', last_command=command, last_feedback=None, error='')
        try: self._record('line_command', command)
        except Exception:
            self.value = {key: prior[key] for key in self.value}
            raise
        try:
            feedback = self.adapter.execute(command['id'], action)
            expected = 'stopped' if action == 'stop' else 'running'
            if (feedback.get('command_id') != command['id'] or feedback.get('state') != expected or
                    feedback.get('simulated') is not True or feedback.get('acknowledged') is not True):
                raise RuntimeError('模拟执行反馈缺失或与命令不匹配')
            self.value.update(state=expected, last_feedback=feedback, streak=0,
                              reason='模拟停线已确认' if action=='stop' else '人工复位已确认')
            self._record('line_feedback', {'command_id': command['id'], 'feedback': feedback})
        except Exception as exc:
            self.value.update(state='unknown', error=str(exc), streak=0, reason='执行结果待确认')
            self.value['policy']['enabled'] = False
            self._record('line_control_error', {'command_id': command['id'], 'error': str(exc)})
        return self.snapshot()

    def manual_stop(self, latest):
        if self.value['state'] != 'running':
            raise RuntimeError('模拟产线已停线或状态待确认，不重复发送停线命令')
        return self._execute('stop', 'operator_test', latest)

    def reset(self, note):
        if not note.strip(): raise ValueError('请填写人工复位说明')
        if self.value['state'] not in ('stopped', 'unknown'):
            raise RuntimeError('当前无需人工复位')
        self.value['policy']['enabled'] = False
        self.last_frame = None
        self.context = None
        return self._execute('reset', note.strip()[:2000])
