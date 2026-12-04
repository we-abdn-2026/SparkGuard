"""Same-origin REST API and production static host. Bind to loopback, one worker."""

from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

from src.api.service import Workstation
from src.api.profiles import access_metadata, resolve_profile, resolve_database, route_available, lab_database, lab_route_available
from src.api.deps import path_access
from src.api.routers import acquisition, baseline, datasets_eval, line_control, llm, maintenance, monitoring, review, vision, lab_replay
# Preserve the existing public Command import paths while callers migrate.
from src.api.commands import DatasetImportCommand
from src.api.routers.llm import ModelCommand, ModelPolicy, ModelTarget
from src.api.routers.maintenance import RetentionCommand
from src.api.routers.vision import AssetRemovalCommand, ReleaseImportCommand, VisionCommand, VisionImportCommand
from src.api.routers.baseline import BaselineCommand
from src.api.routers.line_control import LineConfirmation, LineResetCommand
from src.api.routers.monitoring import CaptureCommand, ScenarioCommand, SourceCommand
from src.api.routers.acquisition import CaptureAnnotation, CaptureBatchCommand, SavePreviewCommand
from src.api.routers.datasets_eval import CompositionCommand, PublishCompositionCommand, Ratings, ReplayCommand, ReviewStudyImport
from src.api.routers.review import AssessmentCommand, ReviewCommand
from src.evidence_attachments import EvidenceAttachmentError
from src.remote_access import RemoteAccess
from src.path_access import PathAccess

ROOT = Path(__file__).resolve().parents[2]


def create_app(database: Path | None = None, serve_frontend: bool = True, remote: RemoteAccess | None = None,
               profile: str | None = None) -> FastAPI:
    remote = remote or RemoteAccess.from_environment()
    profile = resolve_profile(profile)
    database = resolve_database(database, profile)
    @asynccontextmanager
    async def lifespan(app):
        with ExitStack() as resources:
            station = Workstation(database, station_id=remote.station_id if remote else 'local', profile=profile)
            resources.callback(station.close)
            app.state.station = station
            lab = (station if profile == 'lab' else
                   Workstation(lab_database(database), station_id=remote.station_id if remote else 'local',
                               profile='lab', shared_assets=station))
            if lab is not station:
                resources.callback(lab.close)
            app.state.lab = lab
            app.state.path_access = PathAccess(remote is not None, station.monitor.store.path)
            if remote and station.models is not None:
                station.models.executable_guard = app.state.path_access.executable
            station.start()
            if lab is not station:
                lab.start()
            yield

    app = FastAPI(title="Spark Guard Local API", version="0.3.0", lifespan=lifespan)
    app.state.remote = remote
    app.state.profile = profile
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
                       + ([remote.hostname] if remote else []))
    if not remote:
        @app.get('/api/access')
        def local_access(request: Request):
            return {'mode': 'local', 'authenticated': True, 'station_id': 'local',
                    'paths': path_access(request).capabilities(), **access_metadata(request, 'admin')}

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        # No cross-origin writes, including other local web apps. Vite proxies /api.
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            if urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin writes are not permitted"}, status_code=403)
        s = getattr(request.app.state, 'lab' if request.url.path.startswith('/api/lab/') else 'station', None)
        write = request.method not in ('GET', 'HEAD', 'OPTIONS') and request.url.path.startswith('/api/')
        if write and s:
            def begin_write():
                if (request.url.path in ('/api/lab/datasets/import', '/api/lab/inspection-results/import',
                                         '/api/lab/composition/publish')
                        and s.shared_assets.is_frozen()):
                    return False
                with s.lock:
                    if s.maintenance_busy:
                        return False
                    s.write_requests += 1
                    return True
            if not await run_in_threadpool(begin_write):
                return JSONResponse({'detail': '存储维护进行中，请等待完成后再操作'}, status_code=409)
        try:
            response = await call_next(request)
        finally:
            if write and s:
                def end_write():
                    with s.lock:
                        s.write_requests -= 1
                await run_in_threadpool(end_write)
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if remote:
        remote.install(app)

    @app.exception_handler(ValueError)
    async def invalid_value(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RuntimeError)
    async def invalid_state(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(sqlite3.Error)
    async def unavailable_storage(request, exc):
        if isinstance(exc, EvidenceAttachmentError):
            return JSONResponse({'detail': str(exc)}, status_code=503)
        return JSONResponse({'detail': '本地存储暂不可用，请检查磁盘空间与权限；操作结果请以当前状态和证据记录为准。'}, status_code=503)

    # FastAPI 0.142 include_router stores grouped entries without .path/.methods.
    # Keep the public app.routes inventory flat and create app-owned APIRoutes.
    # These routers use unprefixed HTTP routes with default response metadata and
    # no router dependencies/lifespan; register before the frontend catch-all.
    app.state.capability_routes = []
    for module in (monitoring, baseline, line_control, llm, vision, maintenance,
                   acquisition, datasets_eval, review, lab_replay):
        name = module.__name__.rsplit('.', 1)[-1]
        for route in module.router.routes:
            app.state.capability_routes.append((name, route))
            methods = {method for method in route.methods if route_available(profile, name, method, route.path)}
            if methods:
                app.add_api_route(route.path, route.endpoint, methods=methods, name=route.name)
            lab_methods = {method for method in route.methods if lab_route_available(name, method, route.path)}
            if lab_methods:
                app.add_api_route('/api/lab/' + route.path.removeprefix('/api/'), route.endpoint,
                                  methods=lab_methods, name='lab_' + route.name)

    if serve_frontend and (ROOT / "frontend/dist").is_dir():
        app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True), name="frontend")
    return app


app = create_app()
