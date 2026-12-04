"""Configured edge workstations, same-origin proxy, no shared capture state."""

from contextlib import asynccontextmanager
import asyncio
import time
import os
import secrets
import signal
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.remote_access import RemoteAccess
from src.path_access import PathAccess, host_path_endpoint
from src.protocol import PROTOCOL_VERSION, PRODUCT_VERSION
from src.fleet_maintenance import install_maintenance
from src.fleet_registry import FleetRegistry, StationDraft, RegistryConflict
from src.fleet_inbox import install_inbox

ROOT = Path(__file__).resolve().parents[1]


class Edge(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,47}$')
    name: str = Field(min_length=1, max_length=100)
    endpoint: str = Field(max_length=300)
    token_file: str = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def valid_endpoint(self):
        parsed = urlsplit(self.endpoint)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or
                parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('工位地址不能包含路径、参数或凭据')
        self.endpoint = self.endpoint.rstrip('/')
        return self


class FleetConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stations: list[Edge] = Field(min_length=1, max_length=32)

    @model_validator(mode='after')
    def unique(self):
        if len({item.id for item in self.stations}) != len(self.stations):
            raise ValueError('工位 ID 重复')
        if len({item.endpoint for item in self.stations}) != len(self.stations):
            raise ValueError('同一边缘服务不能登记为多个工位')
        return self


def create_fleet(config_path: Path, access: RemoteAccess, transport=None, registry_path: Path | None = None):
    config = FleetConfig.model_validate_json(config_path.read_text())
    def seeds():
        for edge in config.stations:
            token_path = Path(edge.token_file)
            if not token_path.is_absolute():
                token_path = config_path.parent / token_path
            yield {'id': edge.id, 'name': edge.name, 'endpoint': edge.endpoint,
                   'key': token_path.read_text().strip()}
    registry = FleetRegistry(registry_path or config_path.with_suffix('.fleet.sqlite'), seeds())

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=3), trust_env=False,
                                     follow_redirects=False, transport=transport) as client:
            app.state.client = client
            try:
                yield
            finally:
                workers = list(app.state.fleet_workers)
                for worker in workers:
                    worker.cancel()
                if workers:
                    await asyncio.gather(*workers, return_exceptions=True)

    app = FastAPI(title='Spark Guard Fleet', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[access.hostname, 'testserver', '127.0.0.1', 'localhost'])
    app.state.path_access = PathAccess(True, registry.path)
    access.install(app, mode='fleet')
    install_maintenance(app, registry, access)
    install_inbox(app, registry)

    app.state.registry = registry

    def headers(edge):
        return {'Authorization': 'Bearer ' + edge['key'], 'X-Spark-Station-Id': edge['id']}

    async def edge_access(edge):
        try:
            response = await app.state.client.get(edge['endpoint'] + '/api/access', headers=headers(edge), timeout=4)
            response.raise_for_status()
            data = response.json()
            paths = data.get('paths')
            if (response.headers.get('x-spark-station-id') != edge['id'] or
                    response.headers.get('x-spark-protocol') != PROTOCOL_VERSION or
                    data.get('station_id') != edge['id'] or data.get('mode') != 'edge' or
                    not isinstance(paths, dict) or paths.get('scope') != 'managed_imports' or
                    paths.get('symlinks') is not False or not isinstance(paths.get('roots'), list) or
                    not paths['roots'] or any(not isinstance(root, str) or not root for root in paths['roots'])):
                raise ValueError('工位路径边界无法核验')
            return data
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            raise HTTPException(502, '工位路径边界无法核验，请检查边缘服务版本和身份')

    async def probe(edge):
        response = await app.state.client.get(edge['endpoint'] + '/api/state', headers=headers(edge), timeout=4)
        if response.headers.get('x-spark-station-id') != edge['id']:
            raise ValueError('边缘身份无法核验')
        response.raise_for_status()
        if response.headers.get('x-spark-protocol') != PROTOCOL_VERSION:
            raise ValueError('边缘协议版本不兼容，请升级边缘服务')
        state = response.json()
        if not isinstance(state, dict) or state.get('station', {}).get('id') != edge['id']:
            raise ValueError('工位状态身份不匹配')
        if not isinstance(state.get('alert'), dict) or not isinstance(state.get('frame_count'), int):
            raise ValueError('边缘状态协议不完整')
        return state

    @app.post('/api/runtime/shutdown')
    def shutdown_owned_gateway(request: Request):
        token = os.environ.get('SPARK_APP_TOKEN', '')
        if not token or request.headers.get('origin') or not secrets.compare_digest(request.headers.get('x-spark-controller-token', ''), token):
            raise HTTPException(403, '此操作只允许创建网关的本机控制器执行')
        timer = threading.Timer(.2, lambda: signal.raise_signal(signal.SIGTERM))
        timer.daemon = True; timer.start()
        return {'status':'stopping'}

    @app.get('/api/health')
    def health():
        return {'status': 'ok', 'version': PRODUCT_VERSION, 'protocol': PROTOCOL_VERSION,
                'instance': os.environ.get('SPARK_APP_INSTANCE'), 'station_id': None}

    @app.get('/api/fleet/registry')
    def inventory():
        return {'stations': registry.stations(public=True)}

    async def check_draft(draft):
        previous = registry.get(draft.id)
        if draft.key is None and previous is None:
            raise HTTPException(422, '新增工位需要访问密钥')
        edge = draft.model_dump()
        edge['key'] = draft.key or previous['key']
        try:
            await probe(edge)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(422, '连接预检失败：检查地址、密钥与工位身份')
        return {'ok': True, 'station_id': draft.id, 'checked_at': time.time()}

    @app.post('/api/fleet/preflight')
    async def preflight(draft: StationDraft):
        return await check_draft(draft)

    async def save(draft, creating=False):
        previous = registry.get(draft.id)
        if creating or previous is None or draft.endpoint != previous['endpoint'] or draft.key:
            await check_draft(draft)
        try:
            return registry.save(draft, creating=creating)
        except RegistryConflict as error:
            raise HTTPException(409, str(error))
        except ValueError as error:
            raise HTTPException(422, str(error))

    @app.post('/api/fleet/stations')
    async def add_station(draft: StationDraft):
        return await save(draft, creating=True)

    @app.put('/api/fleet/stations/{station_id}')
    async def edit_station(station_id: str, draft: StationDraft):
        if draft.id != station_id:
            raise HTTPException(422, '工位标识不可修改')
        return await save(draft)


    @app.get('/api/fleet')
    async def fleet(request: Request):
        async def inspect(edge):
            result = {key: edge[key] for key in ('id', 'name', 'enabled', 'revision')}
            result.update(status='offline' if edge['enabled'] else 'disabled', error='', state=None,
                          observed_at=None, queried_at=time.time())
            if not edge['enabled']:
                return result
            started = time.monotonic()
            try:
                state = await probe(edge)
                summary = {key: state.get(key) for key in
                           ('session', 'running', 'frame_count', 'capture_error', 'alert', 'line_control', 'vision_runtime')}
                model = state.get('model') or {}
                summary['model'] = {key: model.get(key) for key in
                                    ('name', 'connected', 'stale', 'checked_at', 'resources', 'resources_checked_at')}
                result.update(status='online', state=summary, observed_at=time.time())
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                result['error'] = '边缘服务不可用或身份不匹配；未替代为正常状态'
            result['latency_ms'] = round((time.monotonic() - started) * 1000)
            return result
        return {'stations': await asyncio.gather(*(inspect(edge) for edge in registry.stations())),
                'queried_at': time.time()}

    @app.api_route('/stations/{station_id}/api/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'])
    async def proxy(station_id: str, path: str, request: Request):
        edge = registry.get(station_id)
        if edge is None:
            raise HTTPException(404, '工位不存在')
        if not edge['enabled']:
            raise HTTPException(409, '工位已停用；边缘采集未受影响')
        if path == 'access' and request.method == 'GET':
            data = await edge_access(edge)
            actor = access.actor(request)
            data['user'] = actor
            # The edge response used the service credential; intersect its physical
            # capabilities with the current browser actor, never expose admin grants.
            from src.api.profiles import capabilities
            from src.api.routers import monitoring, baseline, line_control, llm, vision, maintenance, acquisition, datasets_eval, review, lab_replay
            inventory = [(module.__name__.rsplit('.', 1)[-1], route)
                         for module in (monitoring, baseline, line_control, llm, vision, maintenance, acquisition, datasets_eval, review, lab_replay)
                         for route in module.router.routes]
            grants = capabilities(data['profile'], actor['role'], inventory)
            data['capabilities'] = {
                group: (bool(actions and actor['role'] == 'admin') if group == 'lab' else
                        {action: bool(allowed and grants.get(group, {}).get(action, False))
                         for action, allowed in actions.items()})
                for group, actions in data.get('capabilities', {}).items()}
            data['paths']['browse'] = data['paths']['import'] = actor['role'] == 'admin'
            return data
        if path.startswith(('runtime/', 'access', 'fleet')) or '..' in path.split('/'):
            raise HTTPException(403, '该接口不允许通过集中入口调用')
        if host_path_endpoint(request.method, path):
            await edge_access(edge)
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            try:
                check = await app.state.client.get(edge['endpoint'] + '/api/health', headers=headers(edge), timeout=4)
                check.raise_for_status()
                if (check.headers.get('x-spark-station-id') != edge['id'] or
                        check.headers.get('x-spark-protocol') != PROTOCOL_VERSION or
                        check.json().get('protocol') != PROTOCOL_VERSION):
                    raise ValueError('工位协议或身份不兼容')
            except (httpx.HTTPError, ValueError, TypeError):
                return JSONResponse({'detail': '工位身份或协议检查失败，操作未发送'}, status_code=502)
        # Never forward user-controlled Host, Authorization, Cookie or Origin.
        forwarded = headers(edge)
        forwarded['X-Spark-Actor'] = access.actor(request)['username']
        for key in ('content-type', 'accept'):
            if key in request.headers:
                forwarded[key] = request.headers[key]
        url = edge['endpoint'] + '/api/' + path
        query = request.url.query
        if query:
            url += '?' + query
        try:
            upstream = app.state.client.build_request(request.method, url, headers=forwarded,
                                                     content=request.stream())
            response = await app.state.client.send(upstream, stream=True)
        except httpx.HTTPError:
            return JSONResponse({'detail': '工位连接中断。操作可能已送达，请核对状态后再决定是否重试。'}, status_code=502)
        if response.headers.get('x-spark-station-id') != edge['id']:
            await response.aclose()
            return JSONResponse({'detail': '工位身份核验失败'}, status_code=502)
        selected = {key: value for key, value in response.headers.items()
                    if key in ('content-type', 'content-disposition')}
        return StreamingResponse(response.aiter_bytes(), status_code=response.status_code,
                                 headers=selected, background=BackgroundTask(response.aclose))

    if (ROOT / 'frontend/dist').is_dir():
        app.mount('/assets', StaticFiles(directory=ROOT / 'frontend/dist/assets'), name='assets')

        @app.get('/stations/{station_id}/')
        def station_page(station_id: str):
            if registry.get(station_id) is None:
                raise HTTPException(404, '工位不存在')
            return FileResponse(ROOT / 'frontend/dist/index.html')

        app.mount('/', StaticFiles(directory=ROOT / 'frontend/dist', html=True), name='frontend')
    return app
