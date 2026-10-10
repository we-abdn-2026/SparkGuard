"""Durable per-edge deployment intents. Restart never resends a mutation."""
import json
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.fleet_registry import FleetRegistry

ACTIVE = ('queued', 'sending', 'running')


class JobRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stations: list[str] = Field(min_length=1, max_length=32)
    action: Literal['check', 'prepare', 'start', 'stop', 'restart', 'validate', 'switch', 'rollback', 'distribute-vision']
    target: str | None = Field(default=None, max_length=100)


class FleetJobs:
    def __init__(self, registry: FleetRegistry):
        self.registry = registry
        with registry.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS fleet_jobs (id TEXT PRIMARY KEY, created REAL NOT NULL, station_id TEXT NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS fleet_job_state ON fleet_jobs(status,station_id)')
            for row in db.execute("SELECT record FROM fleet_jobs WHERE status IN ('queued','sending','running')").fetchall():
                record = json.loads(row[0])
                if record['status'] in ACTIVE:
                    record.update(status='interrupted' if record['status']=='queued' else 'unknown',
                                  finished=time.time(), message='集中入口重启；核对边缘任务与当前状态，不自动重发')
                    self.write(db, record)

    @staticmethod
    def write(db, record):
        db.execute('INSERT INTO fleet_jobs VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record,status=excluded.status',
                   (record['id'], record['created'], record['station_id'], record['status'], json.dumps(record, ensure_ascii=False)))

    def get(self, job_id):
        with self.registry.connect() as db:
            row = db.execute('SELECT record FROM fleet_jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise ValueError('维护任务不存在')
        return json.loads(row[0])

    def create(self, request, actor, release=None, expected=None):
        ids = list(dict.fromkeys(request.stations))
        if len(ids) != len(request.stations):
            raise ValueError('同一请求不可重复选择工位')
        with self.registry.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            busy = {row[0] for row in db.execute("SELECT station_id FROM fleet_jobs WHERE status IN ('queued','sending','running','unknown')")}
            edges = []
            for station_id in ids:
                row = db.execute('SELECT * FROM inventory WHERE id=?', (station_id,)).fetchone()
                if not row or not row['enabled']:
                    raise ValueError('目标工位不存在或已停用')
                if station_id in busy:
                    raise ValueError('目标工位仍有进行中或结果待核对的维护任务')
                if expected and row['revision']!=expected[station_id]['revision']:
                    raise ValueError('工位登记在预检后变化')
                edges.append(dict(row))
            jobs = []
            for edge in edges:
                record = {'id': uuid.uuid4().hex, 'station_id':edge['id'], 'station_revision':edge['revision'],
                          'action':request.action, 'target':request.target, 'actor':actor, 'created':time.time(),
                          'status':'queued', 'message':'等待发送', 'edge_task_id':None, 'finished':None}
                if release: record.update(release_id=release[0],release_stage=release[1])
                if expected: record['expected_name']=expected[edge['id']].get('name')
                self.write(db, record)
                jobs.append(record)
        return jobs

    def update(self, job_id, **values):
        with self.registry.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT record FROM fleet_jobs WHERE id=?', (job_id,)).fetchone()
            record = {**json.loads(row[0]), **values}
            self.write(db, record)
        return record

    def listing(self, before=None, limit=30, attention=False):
        with self.registry.connect() as db:
            raw = db.execute(
                'SELECT record,rowid FROM fleet_jobs WHERE rowid < ? ' +
                ("AND status IN ('queued','sending','running','unknown','failed','interrupted') " if attention else '') +
                'ORDER BY rowid DESC LIMIT ?',
                (before or 2**63-1, limit+1)).fetchall()
            rows = [json.loads(row[0]) for row in raw]
        return {'items':rows[:limit], 'next_cursor':raw[limit-1][1] if len(rows)>limit else None}
