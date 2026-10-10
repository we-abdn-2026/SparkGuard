"""Explicit pilot and batch releases; no automatic progression or retry."""
import asyncio
import json
import time
import uuid
from typing import Annotated
from typing import Literal

import httpx
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.fleet_jobs import JobRequest
from src.llm.spark_client import OFFICIAL_WEIGHT_DIGESTS
from src.protocol import PROTOCOL_VERSION


class ReleaseDraft(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name: str = Field(min_length=1,max_length=100)
    stations: list[Annotated[str,Field(pattern=r'^[a-z][a-z0-9-]{0,47}$')]] = Field(min_length=1,max_length=32)
    pilot: str = Field(min_length=1,max_length=48)
    kind: Literal['language','vision']
    target: str = Field(min_length=1,max_length=100)
    batch_size: int = Field(default=1,ge=1,le=8)

    @model_validator(mode='after')
    def distinct(self):
        if not self.name.strip() or len(set(self.stations))!=len(self.stations) or self.pilot not in self.stations:
            raise ValueError('发布名称、工位选择或试运行工位无效')
        return self


class ReleaseNote(BaseModel):
    model_config=ConfigDict(extra='forbid')
    note: str = Field(min_length=3,max_length=500)


class Releases:
    def __init__(self, registry):
        self.registry=registry
        with registry.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS fleet_releases (id TEXT PRIMARY KEY, record TEXT NOT NULL)')
            db.execute("CREATE INDEX IF NOT EXISTS release_jobs ON fleet_jobs(json_extract(record,'$.release_id'))")
            for row in db.execute("SELECT id,record FROM fleet_releases WHERE json_extract(record,'$.status') IN ('dispatching','pilot_running','batch_running','rollback_running','paused')").fetchall():
                record=json.loads(row['record'])
                for jobrow in db.execute("SELECT record FROM fleet_jobs WHERE json_extract(record,'$.release_id')=?",(record['id'],)).fetchall():
                    job=json.loads(jobrow['record'])
                    if job.get('release_id')==record['id'] and type(job.get('release_stage')) is int and 0<=job['release_stage']<len(record['stages']):
                        stage=record['stages'][job['release_stage']]
                        if job['id'] not in stage['jobs']: stage['jobs'].append(job['id'])
                if record['status'] in ('dispatching','pilot_running','batch_running','rollback_running'):
                    record.update(status='paused',message='网关重启，先核对已有任务；不自动重发或推进',restart_interrupted=True)
                self.write(db,record)

    @staticmethod
    def write(db,record):
        db.execute('INSERT INTO fleet_releases VALUES (?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record',(record['id'],json.dumps(record,ensure_ascii=False)))

    def save(self, record):
        with self.registry.connect() as db: self.write(db,record)
        return record

    def get(self,identity):
        with self.registry.connect() as db: row=db.execute('SELECT record FROM fleet_releases WHERE id=?',(identity,)).fetchone()
        if not row: raise HTTPException(404,'发布计划不存在')
        return json.loads(row[0])

    def listing(self,before=None,limit=20):
        with self.registry.connect() as db:
            rows=db.execute('SELECT rowid,record FROM fleet_releases WHERE rowid < ? ORDER BY rowid DESC LIMIT ?',(before or 2**63-1,limit+1)).fetchall()
        return {'items':[json.loads(row['record']) for row in rows[:limit]],'next_cursor':rows[limit-1]['rowid'] if len(rows)>limit else None}


def install_releases(app,registry,access):
    releases=Releases(registry); app.state.fleet_releases=releases
    lock=asyncio.Lock()

    async def check(edge,kind,target,previous=None):
        if not edge or not edge['enabled']: raise ValueError('工位不存在或停用')
        health=await app.state.fleet_checked_get(edge,'health')
        if health.get('protocol')!=PROTOCOL_VERSION: raise ValueError('协议不兼容')
        state=await app.state.fleet_checked_get(edge,'state')
        if state.get('station',{}).get('id')!=edge['id']: raise ValueError('状态身份不符')
        if kind=='language':
            model=state.get('model',{})
            if (not model.get('connected') or not model.get('owned') or model.get('stale') or model.get('operation')
                    or model.get('pending') or model.get('name') not in OFFICIAL_WEIGHT_DIGESTS):
                raise ValueError('需要空闲且由工位管理的官方模型服务')
            if model.get('details',{}).get('weight_sha256')!=OFFICIAL_WEIGHT_DIGESTS[model['name']]:
                raise ValueError('当前模型身份不完整')
            if previous is not None and model['name']!=previous: raise ValueError('模型选择已改变')
            if model['name']==target: raise ValueError('目标已是当前模型')
            asset=next((a for a in model.get('catalog',[]) if a.get('name')==target),None)
            if not asset or asset.get('file_status')!='checked': raise ValueError('候选文件尚未完成官方校验，请先准备')
            return {'previous':model['name'],'revision':edge['revision'],'protocol':health['protocol'], 'checked_at':time.time()}
        # Registering is not enabling: transfer endpoint performs recipe/dependency checks before publication.
        catalog=await app.state.fleet_checked_get(edge,'vision/models')
        if catalog.get('error'): raise ValueError('边缘视觉目录不可用')
        app.state.fleet_assets.asset_path(target)
        return {'previous':None,'revision':edge['revision'],'protocol':health['protocol'], 'checked_at':time.time(),
                'scope':'视觉目录和协议预检；实际传输后由边缘核验依赖，不自动启用'}

    async def refresh_record(record):
        for stage in record['stages']:
            if not stage.get('jobs'): continue
            statuses=[app.state.fleet_jobs.get(job_id)['status'] for job_id in stage['jobs']]
            stage['statuses']=statuses
        if record['stages'] and record['status'] in ('pilot_running','batch_running','rollback_running','paused'):
            latest=record['stages'][-1]; statuses=latest.get('statuses',[])
            if (not latest.get('dispatch_complete',True) and len(latest.get('jobs',[]))==len(latest['stations'])
                    and {app.state.fleet_jobs.get(j)['station_id'] for j in latest['jobs']}==set(latest['stations'])):
                latest['dispatch_complete']=True
            if not latest.get('dispatch_complete', True):
                record.update(status='paused',message='本阶段未完整确认提交，核对维护历史；不自动补发')
            elif statuses and all(s=='succeeded' for s in statuses):
                if latest['kind']=='rollback':
                    record.update(status='rolled_back',message='已提交的回退任务成功；其余工位未自动更改')
                elif latest['kind']=='pilot':
                    record.update(status='awaiting_pilot',message='试运行任务成功，需人工检查并记录后放行后续批次')
                else:
                    completed={app.state.fleet_jobs.get(j)['station_id'] for stage in record['stages'] if stage['kind']!='rollback' for j in stage.get('jobs',[]) if app.state.fleet_jobs.get(j)['status']=='succeeded'}
                    record.update(status='complete' if len(completed)==len(record['stations']) else 'ready',message='本批次成功；后续仍需显式推进' if len(completed)<len(record['stations']) else '所有发布任务完成；视觉登记不代表启用或检测验收')
            elif statuses and any(s not in ('queued','sending','running') for s in statuses):
                record.update(status='paused',message='任务失败、中断或结果未知，发布暂停；不自动重发')
        return releases.save(record)

    @app.get('/api/fleet/releases')
    def listing(before:int|None=Query(default=None,ge=1),limit:int=Query(default=20,ge=1,le=50)):
        return releases.listing(before,limit)

    @app.post('/api/fleet/releases')
    async def create(command:ReleaseDraft,request:Request):
        if command.kind=='language' and command.target not in OFFICIAL_WEIGHT_DIGESTS: raise HTTPException(422,'仅支持官方 Spark 候选')
        if command.kind=='vision':
            try: app.state.fleet_assets.asset_path(command.target)
            except (ValueError,OSError): raise HTTPException(422,'请选择已核验的集中视觉配方')
        if lock.locked(): raise HTTPException(409,'发布操作进行中')
        async with lock:
            checks={}; failures=[]; parallel=asyncio.Semaphore(8)
            async def inspect(station_id):
                async with parallel:
                    try: checks[station_id]=await check(registry.get(station_id),command.kind,command.target)
                    except (httpx.HTTPError,ValueError,TypeError,KeyError,OSError): failures.append(station_id)
            await asyncio.gather(*(inspect(s) for s in command.stations))
            if failures: raise HTTPException(422, '预检未通过：'+ '、'.join(failures)+'；未发送发布操作，请检查连接、身份、模型文件和运行状态')
            return releases.save({'id':uuid.uuid4().hex,**command.model_dump(),'status':'prepared','actor':access.actor(request)['username'],
                'created':time.time(),'checks':checks,'stages':[],'approvals':[], 'message':'预检通过；尚未发送，先显式试运行一个工位'})

    @app.post('/api/fleet/releases/{identity}/refresh')
    async def refresh(identity:str):
        if lock.locked(): raise HTTPException(409,'发布操作进行中')
        async with lock:
            record=releases.get(identity)
            for stage in record['stages']:
                for job_id in stage.get('jobs',[]):
                    job=app.state.fleet_jobs.get(job_id)
                    if job['status'] in ('running','unknown') and job.get('edge_task_id'):
                        await app.state.fleet_reconcile(job)
            return await refresh_record(record)

    @app.post('/api/fleet/releases/{identity}/approve')
    async def approve(identity:str,command:ReleaseNote,request:Request):
        if lock.locked(): raise HTTPException(409,'发布操作进行中')
        async with lock:
            record=await refresh_record(releases.get(identity))
            if record['status']!='awaiting_pilot' or not command.note.strip(): raise HTTPException(409,'试运行未完成或缺少人工说明')
            record['approvals'].append({'note':command.note.strip(),'actor':access.actor(request)['username'],'created':time.time()})
            record.update(status='ready',message='人工确认试运行；后续批次需明确提交')
            if len(record['stations'])==1: record.update(status='complete',message='单工位试运行及人工确认完成')
            return releases.save(record)

    @app.post('/api/fleet/releases/{identity}/{action}')
    async def progress(identity:str,action:Literal['pilot','advance','rollback'],request:Request):
        if lock.locked(): raise HTTPException(409,'发布操作进行中')
        async with lock:
            record=await refresh_record(releases.get(identity))
            if any(app.state.fleet_jobs.get(j)['status'] in ('queued','sending','running','unknown') for stage in record['stages'] for j in stage.get('jobs',[])):
                raise HTTPException(409,'已有任务进行中或结果待核对；不重发或推进')
            completed={app.state.fleet_jobs.get(j)['station_id'] for stage in record['stages'] if stage['kind']!='rollback' for j in stage.get('jobs',[]) if app.state.fleet_jobs.get(j)['status']=='succeeded'}
            if action=='pilot':
                if record['status']!='prepared': raise HTTPException(409,'当前发布不能再次试运行')
                selected=[record['pilot']]
            elif action=='advance':
                if record['status']!='ready' or not record['approvals']: raise HTTPException(409,'先完成并人工确认试运行，失败发布不可自动继续')
                selected=[s for s in record['stations'] if s not in completed][:record['batch_size']]
            else:
                if record['kind']!='language' or record['status'] in ('rolled_back','rollback_running','dispatching'): raise HTTPException(409,'视觉发布仅登记，不改变运行选择；语言模型回退需可核对记录')
                reverted={app.state.fleet_jobs.get(j)['station_id'] for stage in record['stages'] if stage['kind']=='rollback' for j in stage.get('jobs',[]) if app.state.fleet_jobs.get(j)['status']=='succeeded'}
                selected=[s for s in record['stations'] if s in completed and s not in reverted]
            if not selected: raise HTTPException(409,'没有可推进或可确认回退的工位')
            try:
                if action=='advance':
                    for station_id in completed:
                        edge=registry.get(station_id)
                        if not edge or not edge['enabled'] or edge['revision']!=record['checks'][station_id]['revision']: raise ValueError('已发布登记变化')
                        state=await app.state.fleet_checked_get(edge,'state')
                        if state.get('station',{}).get('id')!=station_id: raise ValueError('已发布身份不符')
                        if record['kind']=='language':
                            model=state.get('model',{})
                            if (model.get('name')!=record['target'] or not model.get('connected') or not model.get('owned')
                                    or model.get('details',{}).get('weight_sha256')!=OFFICIAL_WEIGHT_DIGESTS[record['target']]):
                                raise ValueError('已发布模型改变')
                        else:
                            catalog=await app.state.fleet_checked_get(edge,'vision/models')
                            if not any(a.get('id')==record['target'] and a.get('file_status')=='compatible' for a in catalog.get('assets',[])):
                                raise ValueError('已发布视觉资产不可核验')
                for station_id in selected:
                    edge=registry.get(station_id)
                    if not edge or edge['revision']!=record['checks'][station_id]['revision']: raise ValueError('登记已变更')
                    target=record['checks'][station_id]['previous'] if action=='rollback' else record['target']
                    expected=record['target'] if action=='rollback' else record['checks'][station_id]['previous']
                    await check(edge,record['kind'],target,expected)
            except (httpx.HTTPError,ValueError,TypeError,KeyError,OSError):
                record.update(status='paused',message='发送前连接、身份、文件或当前模型已变化；未发送，需重新核对')
                releases.save(record); raise HTTPException(409,record['message'])
            stage={'kind':action if action!='advance' else 'batch','stations':selected,'jobs':[],'created':time.time(),'dispatch_complete':False}
            record['stages'].append(stage); record.update(status='dispatching',message='发布意图已保存，正在提交独立维护任务')
            releases.save(record)
            try:
                if action=='rollback':
                    for station_id in selected:
                        result=await app.state.fleet_dispatch(JobRequest(stations=[station_id],action='switch',target=record['checks'][station_id]['previous']),access.actor(request)['username'],
                            release=(record['id'],len(record['stages'])-1),expected={station_id:{'revision':record['checks'][station_id]['revision'],'name':record['target']}})
                        stage['jobs'].extend(j['id'] for j in result['jobs']); releases.save(record)
                else:
                    result=await app.state.fleet_dispatch(JobRequest(stations=selected,action='switch' if record['kind']=='language' else 'distribute-vision',target=record['target']),access.actor(request)['username'],
                        release=(record['id'],len(record['stages'])-1),expected={s:{'revision':record['checks'][s]['revision'],'name':record['checks'][s]['previous']} for s in selected})
                    stage['jobs']=[j['id'] for j in result['jobs']]
                stage['dispatch_complete']=True
                record.update(status='rollback_running' if action=='rollback' else 'pilot_running' if action=='pilot' else 'batch_running',message='已提交独立维护任务；接口接受不代表执行成功')
                return releases.save(record)
            except (HTTPException,ValueError,OSError):
                record.update(status='paused',message='提交未完整确认；核对集中维护历史，不自动重发')
                releases.save(record); raise HTTPException(409,record['message'])
