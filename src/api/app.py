"""Same-origin REST API and production static host. Bind to loopback, one worker."""

from contextlib import asynccontextmanager
from pathlib import Path
import os
import sqlite3
from typing import Literal
from urllib.parse import urlsplit

import cv2
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import JSONResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.api.service import Workstation
from src.api.deps import path_access, station
from src.api.routers import baseline, line_control, llm, maintenance, monitoring, vision
# Preserve the existing public Command import paths while callers migrate.
from src.api.commands import DatasetImportCommand
from src.api.routers.llm import ModelCommand, ModelPolicy, ModelTarget
from src.api.routers.maintenance import RetentionCommand
from src.api.routers.vision import AssetRemovalCommand, ReleaseImportCommand, VisionCommand, VisionImportCommand
from src.api.routers.baseline import BaselineCommand
from src.api.routers.line_control import LineConfirmation, LineResetCommand
from src.api.routers.monitoring import CaptureCommand, ScenarioCommand, SourceCommand
from src.evaluation import evaluate_replay, compare_replays
from src.datasets import Label, Text
from src.acquisition import acquisition_io
from src.composition import CompositionCommand, PublishCompositionCommand
from src.review_study import Ratings
from src.remote_access import RemoteAccess
from src.path_access import PathAccess

ROOT = Path(__file__).resolve().parents[2]


class ReviewStudyImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=2000)
    ratings_path: str | None = Field(default=None, min_length=1, max_length=2000)


class AssessmentCommand(BaseModel):
    outcome: Literal["confirmed_change", "false_alarm", "insufficient_evidence"]
    note: str = Field(min_length=1, max_length=2000)


class ReviewCommand(BaseModel):
    context: str = Field(default="", max_length=2000)


class ReplayCommand(BaseModel):
    dataset_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class CaptureBatchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    description: str = Field(default="", max_length=2000)


class CaptureAnnotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split: Literal["baseline", "evaluation"]
    conditions: dict[Text, Text] = Field(default_factory=dict, max_length=27)
    label: Label = Field(default_factory=Label)

    @model_validator(mode="after")
    def reserved_conditions(self):
        if {"capture_source", "capture_batch_id", "capture_session"}.intersection(self.conditions):
            raise ValueError("采集条件不能使用 capture_source、capture_batch_id 或 capture_session 系统字段")
        return self


class SavePreviewCommand(CaptureAnnotation):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    origin: Literal["real", "synthetic"]


def create_app(database: Path | None = None, serve_frontend: bool = True, remote: RemoteAccess | None = None) -> FastAPI:
    remote = remote or RemoteAccess.from_environment()
    if database is None and os.environ.get('SPARK_DATABASE'):
        database = Path(os.environ['SPARK_DATABASE']).expanduser().resolve()
    @asynccontextmanager
    async def lifespan(app):
        station = Workstation(database, station_id=remote.station_id if remote else 'local')
        app.state.station = station
        app.state.path_access = PathAccess(remote is not None, station.monitor.store.path)
        if remote:
            station.models.executable_guard = app.state.path_access.executable
        station.start()
        try:
            yield
        finally:
            station.close()

    app = FastAPI(title="Spark Guard Local API", version="0.3.0", lifespan=lifespan)
    app.state.remote = remote
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
                       + ([remote.hostname] if remote else []))
    if not remote:
        @app.get('/api/access')
        def local_access(request: Request):
            return {'mode': 'local', 'authenticated': True, 'station_id': 'local',
                    'paths': path_access(request).capabilities()}

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        # No cross-origin writes, including other local web apps. Vite proxies /api.
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            if urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin writes are not permitted"}, status_code=403)
        s = getattr(request.app.state, 'station', None)
        write = request.method not in ('GET', 'HEAD', 'OPTIONS') and request.url.path.startswith('/api/')
        if write and s:
            with s.lock:
                if s.maintenance_busy: return JSONResponse({'detail': '存储维护进行中，请等待完成后再操作'}, status_code=409)
                s.write_requests += 1
        try:
            response = await call_next(request)
        finally:
            if write and s:
                with s.lock: s.write_requests -= 1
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
        return JSONResponse({'detail': '本地存储暂不可用，请检查磁盘空间与权限；操作结果请以当前状态和证据记录为准。'}, status_code=503)

    # FastAPI 0.142 include_router stores grouped entries without .path/.methods.
    # Keep the public app.routes inventory flat and create app-owned APIRoutes.
    # These routers use unprefixed HTTP routes with default response metadata and
    # no router dependencies/lifespan; register before the frontend catch-all.
    for router in (monitoring.router, baseline.router, line_control.router,
                   llm.router, vision.router, maintenance.router):
        for route in router.routes:
            app.add_api_route(route.path, route.endpoint, methods=route.methods, name=route.name)

    @app.post("/api/acquisition/preview")
    def acquisition_preview(request: Request):
        s = station(request)
        with s.lock:
            return s.preview_capture()

    @app.get("/api/acquisition/preview/image")
    def preview_image(request: Request, token: str = Query(pattern=r"^[a-f0-9]{32}$")):
        s = station(request)
        with s.lock:
            if s.preview is None or s.preview["token"] != token or s.preview_content is None:
                raise HTTPException(404, "预览已失效")
            return Response(s.preview_content, media_type="image/png")

    @app.get("/api/acquisition/batches")
    def capture_batches(request: Request):
        s = station(request)
        with s.lock:
            return s.acquisition.catalog()

    @app.post("/api/acquisition/batches")
    def create_capture_batch(command: CaptureBatchCommand, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            batch = s.acquisition.create(command.name, command.description)
            s.acquisition_revision += 1
            return batch

    @app.get("/api/acquisition/batches/{batch_id}")
    def capture_batch(batch_id: str, request: Request):
        s = station(request)
        with s.lock:
            return s.acquisition.load(batch_id)

    @app.post("/api/acquisition/batches/{batch_id}/samples")
    def save_capture(batch_id: str, command: SavePreviewCommand, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            return s.save_preview(batch_id, **command.model_dump())

    @app.patch("/api/acquisition/batches/{batch_id}/samples/{sample_id}")
    def annotate_capture(batch_id: str, sample_id: str, command: CaptureAnnotation, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            record = s.acquisition.annotate(batch_id, sample_id, **command.model_dump())
            s.acquisition_revision += 1
            return record

    @app.get("/api/acquisition/batches/{batch_id}/samples/{sample_id}/image")
    def capture_image(batch_id: str, sample_id: str, request: Request):
        s = station(request)
        with s.lock:
            return Response(s.acquisition.image_bytes(batch_id, sample_id), media_type="image/png")

    @app.post("/api/acquisition/batches/{batch_id}/publish")
    def publish_capture(batch_id: str, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            result = s.acquisition.publish(batch_id)
            s.acquisition_revision += 1
            return result

    @app.get("/api/datasets")
    def datasets(request: Request):
        return station(request).datasets.catalog()

    @app.post('/api/composition/preflight')
    def composition_preflight(command: CompositionCommand, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            return s.composition.preflight(command)

    @app.post('/api/composition/publish')
    def composition_publish(command: PublishCompositionCommand, request: Request):
        s = station(request)
        with s.lock, acquisition_io():
            result = s.composition.publish(command)
            s.acquisition_revision += 1
            return result

    @app.post("/api/datasets/import")
    def import_dataset(command: DatasetImportCommand, request: Request):
        # Import is isolated from capture; it never changes the active session.
        return station(request).datasets.import_manifest(path_access(request).dataset(command.path))

    @app.get("/api/datasets/{dataset_id}")
    def dataset(dataset_id: str, request: Request):
        return station(request).datasets.load(dataset_id)

    @app.get("/api/datasets/{dataset_id}/images/{index}")
    def dataset_image(dataset_id: str, index: int, request: Request):
        store = station(request).datasets
        manifest = store.load(dataset_id)
        if not 0 <= index < len(manifest["samples"]):
            raise HTTPException(404, "样本不存在")
        frame = store.image(dataset_id, manifest["samples"][index])
        ok, encoded = cv2.imencode(".png", frame)
        if not ok:
            raise RuntimeError("样本图像无法编码")
        return Response(encoded.tobytes(), media_type="image/png")

    @app.post("/api/replay")
    def replay(command: ReplayCommand, request: Request):
        s = station(request)
        with s.lock:
            s.prepare_replay(command.dataset_id, command.result_id)
            return s.replay_state()

    @app.post("/api/inspection-results/import")
    def import_results(command: DatasetImportCommand, request: Request):
        return station(request).results.import_file(path_access(request).checked(command.path))

    @app.get("/api/datasets/{dataset_id}/inspection-results")
    def result_catalog(dataset_id: str, request: Request):
        return station(request).results.catalog(dataset_id)

    @app.get("/api/inspection-results/{result_id}")
    def result_package(result_id: str, request: Request):
        return station(request).results.load(result_id)

    @app.get("/api/replay/export")
    def replay_export(request: Request):
        s = station(request)
        with s.lock:
            return JSONResponse(s.export_replay(), headers={
                "Content-Disposition": 'attachment; filename="spark-replay.json"'})

    @app.get("/api/replays")
    def replays(request: Request):
        s = station(request)
        with s.lock:
            return s.replay_history()

    @app.get("/api/sessions/{session}/replay")
    def past_replay(session: str, request: Request):
        s = station(request)
        with s.lock:
            return JSONResponse(s.export_replay(session), headers={
                "Content-Disposition": 'attachment; filename="spark-replay.json"'})

    @app.get("/api/sessions/{session}/evaluation")
    def evaluation(session: str, request: Request):
        s = station(request)
        with s.lock:
            return evaluate_replay(s.export_replay(session))

    @app.get('/api/review-studies')
    def review_studies(request: Request):
        with acquisition_io(): return station(request).review_studies.list()

    @app.post('/api/review-studies/import')
    def review_study_import(command: ReviewStudyImport, request: Request):
        with acquisition_io():
            return station(request).review_studies.import_study(
                path_access(request).checked(command.path),
                path_access(request).checked(command.ratings_path) if command.ratings_path else None)

    @app.get('/api/review-studies/{report_id}')
    def review_study(report_id: str, request: Request):
        with acquisition_io(): return station(request).review_studies.load(report_id)

    @app.get('/api/review-studies/{report_id}/cards')
    def review_cards(report_id: str, request: Request):
        with acquisition_io(): return station(request).review_studies.cards(report_id)

    @app.post('/api/review-studies/{report_id}/ratings')
    def review_ratings(report_id: str, command: Ratings, request: Request):
        with acquisition_io():
            return station(request).review_studies.apply_ratings(report_id, command.model_dump())

    @app.get("/api/evaluation/compare")
    def evaluation_comparison(request: Request,
                              left: str = Query(min_length=1, max_length=64),
                              right: str = Query(min_length=1, max_length=64)):
        s = station(request)
        with s.lock:
            return compare_replays(s.export_replay(left), s.export_replay(right))

    @app.get("/api/sessions")
    def sessions(request: Request, limit: int = Query(default=30, ge=1, le=100), offset: int = Query(default=0, ge=0)):
        return station(request).monitor.store.sessions(limit, offset)

    @app.get('/api/inbox')
    def inbox(request: Request, limit: int = Query(default=20, ge=1, le=50), before: int | None = Query(default=None, ge=1)):
        return station(request).monitor.store.pending_incidents(limit, before)

    @app.get("/api/sessions/{session}/incidents")
    def incidents(session: str, request: Request, limit: int = Query(default=200, ge=1, le=200),
                  before: int | None = Query(default=None, ge=1), status: Literal['all', 'pending', 'done'] = 'all',
                  search: str = Query(default='', max_length=100), page: bool = False,
                  frame: int | None = Query(default=None, ge=0), baseline_generation: int | None = Query(default=None, ge=1)):
        s = station(request)
        result = s.monitor.store.incident_page(session, limit=limit, before=before, status=status, search=search,
                                             frame=frame, baseline_generation=baseline_generation)
        for item in result['items']:
            lifecycle = lifecycle_events(s.monitor.store, session, item['id'])
            item['lifecycle'] = incident_lifecycle(s, session, {'id': item['id'], 'payload': item}, lifecycle)
        return result if page else result['items']

    def lifecycle_events(store, session: str, incident_id: int):
        events = [*store.all_events(session, kind="incident_recovered", incident_id=incident_id),
                  *store.all_events(session, kind="incident_closed", incident_id=incident_id)]
        return sorted(events, key=lambda e: e["id"])

    def incident_lifecycle(s: Workstation, session: str, event: dict, lifecycle: list):
        related = [e for e in lifecycle if e["payload"]["incident_id"] == event["id"]]
        if related:
            latest = related[-1]
            return {"state": "recovered" if latest["kind"] == "incident_recovered" else "closed",
                    "reason": latest["payload"]["reason"], "frame": latest["payload"]["frame"],
                    "created": latest["created"]}
        if event["payload"]["trigger"] == "operator_bookmark":
            return {"state": "bookmark"}
        with s.lock:
            alert = s.monitor.alerts.snapshot()
            active = (session == s.monitor.session and alert["active"] and
                      alert["episode"]["incident_id"] == event["id"])
        return {"state": "active" if active else "unresolved"}

    def bundle(s: Workstation, session: str, event_id: int):
        store = s.monitor.store
        try:
            event = store.event(session, event_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        if event["kind"] != "incident":
            raise HTTPException(404, "Not an incident")
        related = {kind: store.all_events(session, kind=kind, incident_id=event_id)
                   for kind in ("incident_assessment", "model_review", "model_error", "incident_updated")}
        lifecycle = lifecycle_events(store, session, event_id)
        return {"event": event, "assessments": related["incident_assessment"],
                "reviews": related["model_review"], "errors": related["model_error"],
                "updates": related["incident_updated"],
                "lifecycle": incident_lifecycle(s, session, event, lifecycle),
                "lifecycle_events": [e for e in lifecycle if e["payload"]["incident_id"] == event_id]}

    @app.get("/api/sessions/{session}/incidents/{event_id}")
    def incident(session: str, event_id: int, request: Request):
        s = station(request)
        return bundle(s, session, event_id)

    @app.post("/api/sessions/{session}/incidents/{event_id}/assessment")
    def assessment(session: str, event_id: int, command: AssessmentCommand, request: Request):
        s = station(request)
        with s.lock:
            return {"id": s.monitor.record_incident_assessment(session, event_id, command.outcome, command.note)}

    @app.post("/api/sessions/{session}/incidents/{event_id}/review")
    def review(session: str, event_id: int, command: ReviewCommand, request: Request):
        s = station(request)
        with s.lock:
            if session != s.monitor.session:
                raise ValueError("历史会话可人工复核，模型复核仅支持当前会话")
            model = s.models.snapshot()
            if model['operation'] is not None:
                raise RuntimeError('模型管理操作进行中，请等待完成')
            if not model['connected']:
                raise RuntimeError("请先在本地模型页启动服务或核验连接")
            s.monitor.request_review(command.context, model['name'], model['endpoint'], incident_id=event_id, deployment=model['validation'], policy=model['policy'])
        return {"status": "pending"}

    if serve_frontend and (ROOT / "frontend/dist").is_dir():
        app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True), name="frontend")
    return app


app = create_app()
