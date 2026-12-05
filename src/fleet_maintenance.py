"""Gateway orchestration. Edge task IDs and asset digests remain authoritative."""
import asyncio
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from src.fleet_canary import install_canary
from src.fleet_jobs import FleetJobs, JobRequest
from src.inspection.catalog import VisionCatalog
from src.datasets import file_digest
from src.inspection.transfer import build_bundle
from src.protocol import PROTOCOL_VERSION
from src.llm.spark_client import OFFICIAL_WEIGHT_DIGESTS


class AssetImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=2000)
    name: str = Field(min_length=1, max_length=100)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: str = Field(min_length=3, max_length=500)


def install_maintenance(app, registry, access):
    jobs = FleetJobs(registry)
    catalog = VisionCatalog(registry.path)
    app.state.fleet_jobs = jobs
    app.state.fleet_assets = catalog
    app.state.fleet_workers = set()

    def headers(edge):
        return {'Authorization':'Bearer '+edge['key'], 'X-Spark-Station-Id':edge['id']}

    async def checked_get(edge, path):
        response = await app.state.client.get(edge['endpoint']+'/api/'+path, headers=headers(edge), timeout=4)
        response.raise_for_status()
        if response.headers.get('x-spark-station-id') != edge['id'] or response.headers.get('x-spark-protocol') != PROTOCOL_VERSION:
            raise ValueError('工位身份或协议不兼容')
        return response.json()

    async def reconcile(record):
        edge = registry.get(record['station_id'])
        if not edge or not edge['enabled'] or edge['revision'] != record['station_revision']:
            return jobs.update(record['id'], status='unknown', message='工位登记已变化；请进入原边缘核对任务')
        if not record['edge_task_id']:
            return record
        try:
            task = await checked_get(edge, 'model/tasks/'+record['edge_task_id'])
            if task.get('id') != record['edge_task_id'] or task.get('action') != record['action'] or (record['target'] and task.get('target') != record['target']):
                raise ValueError('边缘任务身份不一致')
            status = task.get('status')
            if status in ('succeeded', 'failed', 'cancelled', 'interrupted'):
                return jobs.update(record['id'], status=status, finished=task.get('finished') or time.time(),
                                   message=task.get('error') or task.get('stage') or status)
            return jobs.update(record['id'], message=task.get('stage') or '边缘任务进行中')
        except (httpx.HTTPError, ValueError, TypeError):
            return jobs.update(record['id'], message='边缘任务暂不可读；不重发，等待再次核对')

    async def execute(job_id):
        record = jobs.get(job_id)
        edge = registry.get(record['station_id'])
        if not edge or not edge['enabled'] or edge['revision'] != record['station_revision']:
            jobs.update(job_id, status='failed', message='发送前工位登记已变化，未发送', finished=time.time())
            return
        try:
            health = await checked_get(edge, 'health')
            if health.get('protocol') != PROTOCOL_VERSION:
                raise ValueError('工位协议不兼容')
        except (httpx.HTTPError, ValueError, TypeError):
            jobs.update(job_id, status='failed', message='发送前连接或身份检查失败，未发送', finished=time.time())
            return
        sent = False
        try:
            if record['action'] == 'distribute-vision':
                with tempfile.TemporaryDirectory(prefix='spark-fleet-asset-') as temporary:
                    bundle = Path(temporary)/'asset.zip'
                    model_id = await asyncio.to_thread(build_bundle, catalog.asset_path(record['target']), bundle)
                    digest = await asyncio.to_thread(lambda: file_digest(bundle))
                    name = catalog.assets[model_id]['name']
                    async def chunks():
                        with bundle.open('rb') as reader:
                            while data := reader.read(1024*1024):
                                yield data
                    jobs.update(job_id, status='sending', message='已留存维护意图，正在发送视觉配方')
                    sent = True
                    response = await app.state.client.post(edge['endpoint']+'/api/vision/models/transfer?'+
                        urlencode({'model_id':model_id, 'name':name}), content=chunks(),
                        headers={**headers(edge),'Content-Type':'application/zip','X-Spark-Bundle-Sha256':digest})
                response.raise_for_status()
                if response.headers.get('x-spark-station-id') != edge['id'] or response.headers.get('x-spark-protocol') != PROTOCOL_VERSION or response.json().get('id') != model_id:
                    raise ValueError('资产发布反馈身份不一致')
                jobs.update(job_id, status='succeeded', message='视觉配方已核验并登记；尚未启用', finished=time.time())
                return
            jobs.update(job_id, status='sending', message='已留存维护意图，正在发送')
            sent = True
            response = await app.state.client.post(edge['endpoint']+'/api/model/'+record['action'],
                json={'name':record['target']} if record['target'] else {}, headers=headers(edge))
            response.raise_for_status()
            body = response.json()
            task_id = body.get('task_id')
            if (response.headers.get('x-spark-station-id') != edge['id'] or response.status_code != 202
                    or not isinstance(task_id,str) or len(task_id)!=32 or any(c not in '0123456789abcdef' for c in task_id)):
                raise ValueError('边缘任务反馈无法核验')
            jobs.update(job_id, edge_task_id=task_id, status='running', message='边缘已接受；等待任务终态')
            while True:
                current = await reconcile(jobs.get(job_id))
                if current['status'] != 'running':
                    return
                await asyncio.sleep(3)
        except asyncio.CancelledError:
            jobs.update(job_id, status='unknown', message='集中入口关闭，执行结果待核对；不重发')
            raise
        except httpx.HTTPStatusError as error:
            status = 'failed' if error.response.status_code < 500 else 'unknown'
            detail = ''
            try:
                value = error.response.json().get('detail')
                detail = value[:300] if isinstance(value,str) else ''
            except (ValueError, AttributeError):
                pass
            jobs.update(job_id, status=status,
                        message=('边缘拒绝维护请求' if status=='failed' else '边缘响应异常，执行结果待核对') + (': '+detail if detail else ''),
                        finished=time.time() if status=='failed' else None)
        except (httpx.HTTPError, ValueError, OSError, KeyError, TypeError):
            jobs.update(job_id, status='unknown' if sent else 'failed',
                        message='未取得可核验反馈；进入工位核对后人工处理，不自动重发' if sent else '发送前资产准备失败，未发送',
                        finished=None if sent else time.time())

    @app.get('/api/fleet/assets')
    def assets():
        return catalog.snapshot()

    @app.post('/api/fleet/assets')
    async def import_asset(command: AssetImport):
        source = await asyncio.to_thread(app.state.path_access.checked, command.path, tree=True)
        try:
            return await asyncio.to_thread(catalog.register, source, command.name)
        except (ValueError, OSError) as error:
            raise HTTPException(422, '资产无法校验，请检查配方目录及依赖版本') from error

    @app.get('/api/fleet/jobs')
    def listing(before: int | None = Query(default=None, ge=1), limit: int = Query(default=20, ge=1, le=50), attention: bool = False):
        return jobs.listing(before, limit, attention)

    @app.post('/api/fleet/jobs')
    async def submit(command: JobRequest, request: Request):
        if command.action == 'distribute-vision':
            if not command.target:
                raise HTTPException(422, '请选择已登记视觉配方')
            try:
                catalog.asset_path(command.target)
            except ValueError as error:
                raise HTTPException(422, str(error))
        elif command.target is not None and command.target not in OFFICIAL_WEIGHT_DIGESTS:
            raise HTTPException(422, '仅支持官方 Spark 模型候选')
        actor = access.actor(request)
        try:
            records = jobs.create(command, actor['username'])
        except ValueError as error:
            raise HTTPException(409, str(error))
        for record in records:
            task = asyncio.create_task(execute(record['id']))
            app.state.fleet_workers.add(task)
            task.add_done_callback(app.state.fleet_workers.discard)
        return {'jobs': records}

    @app.post('/api/fleet/jobs/{job_id}/reconcile')
    async def reconcile_job(job_id: str):
        try:
            record = jobs.get(job_id)
        except ValueError as error:
            raise HTTPException(404, str(error))
        if record['status'] not in ('running', 'unknown') or not record['edge_task_id']:
            raise HTTPException(409, '当前任务没有可查询的边缘任务身份')
        return await reconcile(record)

    @app.post('/api/fleet/jobs/{job_id}/confirm')
    def confirm_job(job_id: str, command: Confirmation, request: Request):
        try:
            record = jobs.get(job_id)
        except ValueError as error:
            raise HTTPException(404, str(error))
        if record['status'] != 'unknown':
            raise HTTPException(409, '仅未确认任务需要人工核对')
        if not command.note.strip():
            raise HTTPException(422, '请记录核对说明')
        return jobs.update(job_id, status='manually_resolved', finished=time.time(),
            message='人工结束待核对状态；不表示任务成功', confirmation=command.note.strip(),
            confirmed_by=access.actor(request)['username'])

    def spawn_job(job_id: str) -> None:
        task = asyncio.create_task(execute(job_id))
        app.state.fleet_workers.add(task)
        task.add_done_callback(app.state.fleet_workers.discard)

    install_canary(
        app,
        registry,
        access,
        jobs=jobs,
        catalog=catalog,
        spawn_job=spawn_job,
        reconcile_job_fn=reconcile,
    )
