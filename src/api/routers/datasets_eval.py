"""Offline composition, replay, evaluation and review study HTTP adapters."""

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.acquisition import acquisition_io
from src.api.deps import path_access, station
from src.api.history import HistoryQueries, capture_history
from src.composition import CompositionCommand, PublishCompositionCommand
from src.review_study import Ratings


class ReviewStudyImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=2000)
    ratings_path: str | None = Field(default=None, min_length=1, max_length=2000)


class ReplayCommand(BaseModel):
    dataset_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


router = APIRouter()


@router.post('/api/composition/preflight')
def composition_preflight(command: CompositionCommand, request: Request):
    s = station(request)
    with s.shared_assets.read_scope(map_os_error=True):
        return s.composition.preflight(command)


@router.post('/api/composition/publish')
def composition_publish(command: PublishCompositionCommand, request: Request):
    s = station(request)
    with s.shared_assets.write_scope(bump_revision=True, map_os_error=True):
        return s.composition.publish(command)


@router.post("/api/replay")
def replay(command: ReplayCommand, request: Request):
    s = station(request)
    with s.lock:
        s.prepare_replay(command.dataset_id, command.result_id)
        return s.replay_state()


@router.get("/api/replay/export")
def replay_export(request: Request):
    return JSONResponse(HistoryQueries(capture_history(station(request))).export_replay(), headers={
        "Content-Disposition": 'attachment; filename="spark-replay.json"'})


@router.get("/api/replays")
def replays(request: Request):
    return HistoryQueries(capture_history(station(request))).replay_history()


@router.get("/api/sessions/{session}/replay")
def past_replay(session: str, request: Request):
    return JSONResponse(HistoryQueries(capture_history(station(request))).export_replay(session), headers={
        "Content-Disposition": 'attachment; filename="spark-replay.json"'})


@router.get("/api/sessions/{session}/evaluation")
def evaluation(session: str, request: Request):
    return HistoryQueries(capture_history(station(request))).evaluate_replay(session)


@router.get('/api/review-studies')
def review_studies(request: Request):
    with acquisition_io(): return station(request).review_studies.list()


@router.post('/api/review-studies/import')
def review_study_import(command: ReviewStudyImport, request: Request):
    with acquisition_io():
        return station(request).review_studies.import_study(
            path_access(request).checked(command.path),
            path_access(request).checked(command.ratings_path) if command.ratings_path else None)


@router.get('/api/review-studies/{report_id}')
def review_study(report_id: str, request: Request):
    with acquisition_io(): return station(request).review_studies.load(report_id)


@router.get('/api/review-studies/{report_id}/cards')
def review_cards(report_id: str, request: Request):
    with acquisition_io(): return station(request).review_studies.cards(report_id)


@router.post('/api/review-studies/{report_id}/ratings')
def review_ratings(report_id: str, command: Ratings, request: Request):
    with acquisition_io():
        return station(request).review_studies.apply_ratings(report_id, command.model_dump())


@router.get("/api/evaluation/compare")
def evaluation_comparison(request: Request,
                          left: str = Query(min_length=1, max_length=64),
                          right: str = Query(min_length=1, max_length=64)):
    return HistoryQueries(capture_history(station(request))).compare_replays(left, right)
