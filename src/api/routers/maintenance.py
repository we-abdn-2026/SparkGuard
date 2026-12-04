"""Maintenance, path browsing and evidence downloads; original barriers stay unchanged."""

import json
from pathlib import Path
import re
import tempfile
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from src.api.deps import path_access, station, station_id
from src.api.history import HistoryQueries, capture_history
from src.diagnostics import workstation_diagnostics
from src.evidence_attachments import materialize_inline_sqlite_copy, verify_snapshot_attachments
from src.workspace import backup_workspace, retention_preview, archive_sessions, compact_store

ROOT = Path(__file__).resolve().parents[3]


class RetentionCommand(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    before: float = Field(gt=0)
    keep_latest: int = Field(default=5, ge=1, le=10000)
    token: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


router = APIRouter()


@router.get('/api/maintenance/storage')
def storage_info(request: Request):
    return capture_history(station(request)).store.storage_info()


@router.get('/api/local/paths')
def local_paths(request: Request, path: str = Query(default='', max_length=4096)):
    return path_access(request).listing(path, ROOT)


@router.post('/api/maintenance/backup')
def backup(request: Request):
    temporary = tempfile.TemporaryDirectory(prefix='spark-evidence-backup-')
    try:
        root = Path(temporary.name)
        raw_snapshot = root / 'raw-snapshot.sqlite'
        capture_history(station(request)).store.backup(raw_snapshot)
        target = root / 'spark-evidence.sqlite'
        materialize_inline_sqlite_copy(raw_snapshot, target)
        return FileResponse(target, media_type='application/octet-stream', filename='spark-evidence.sqlite',
                            background=BackgroundTask(temporary.cleanup))
    except Exception:
        temporary.cleanup()
        raise


@router.post('/api/maintenance/workspace-backup')
def workspace_backup(request: Request):
    s = station(request)
    freeze = s.shared_assets.freeze_writes()
    try:
        s.begin_maintenance()
    except Exception:
        s.shared_assets.thaw_writes(freeze)
        raise
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix='spark-workspace-backup-')
        target = Path(temporary.name) / 'spark-workspace.zip'
        backup_workspace(s.monitor.store, target)
        return FileResponse(target, media_type='application/zip', filename='spark-workspace.zip',
                            background=BackgroundTask(temporary.cleanup))
    except OSError as exc:
        if temporary is not None:
            temporary.cleanup()
        raise HTTPException(400, '工作空间备份无法完成，请检查磁盘空间和文件权限') from exc
    except Exception:
        if temporary is not None:
            temporary.cleanup()
        raise
    finally:
        try:
            s.end_maintenance()
        finally:
            s.shared_assets.thaw_writes(freeze)


@router.post('/api/maintenance/retention-preview')
def retention(command: RetentionCommand, request: Request):
    context = capture_history(station(request))
    return retention_preview(context.store, context.session, command.before, command.keep_latest)


@router.post('/api/maintenance/archive')
def archive(command: RetentionCommand, request: Request):
    s = station(request)
    s.begin_maintenance()
    try:
        preview = retention_preview(s.monitor.store, s.monitor.session, command.before, command.keep_latest)
        if not command.token or command.token != preview['token']: raise RuntimeError('保留范围已变化，请重新预览后确认归档')
        return archive_sessions(s.monitor.store, preview)
    except OSError as exc:
        raise HTTPException(400, '归档未完成，请检查磁盘空间和权限；原证据或已验证归档仍保留') from exc
    finally: s.end_maintenance()


@router.post('/api/maintenance/compact')
def compact(request: Request):
    s = station(request)
    s.begin_maintenance()
    try: return compact_store(s.monitor.store)
    finally: s.end_maintenance()


@router.get('/api/maintenance/archives')
def archives(request: Request):
    root = capture_history(station(request)).store.path.parent / 'archives'
    items = []
    for path in sorted(root.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
        if re.fullmatch(r'[a-f0-9]{32}', path.stem):
            try:
                info = json.loads(path.read_bytes())
                db_path = path.with_suffix('.sqlite')
                blob_bytes = 0
                attachments = info.get('attachments')
                if isinstance(attachments, dict):
                    blobs = attachments.get('blobs', {})
                    if blobs:
                        companion = db_path.with_name(db_path.name + '-attachments')
                        if companion.is_symlink() or not companion.is_dir():
                            raise ValueError('归档伴随附件缺失')
                        blob_bytes = sum(int(entry['bytes']) for entry in blobs.values())
                items.append({
                    'id': path.stem,
                    'created': info['created'],
                    'events': info['preview']['events'],
                    'sessions': len(info['preview']['sessions']),
                    'bytes': db_path.stat().st_size + blob_bytes,
                })
            except (OSError, ValueError, KeyError, TypeError):
                items.append({'id': path.stem, 'error': '归档记录或文件不可用，原文件保留'})
    return items


@router.get('/api/maintenance/archives/{archive_id}')
def archive_download(archive_id: str, request: Request):
    if not re.fullmatch(r'[a-f0-9]{32}', archive_id): raise HTTPException(404, '归档不存在')
    root = capture_history(station(request)).store.path.parent / 'archives'
    target = root / (archive_id + '.sqlite')
    if target.is_symlink() or not target.is_file(): raise HTTPException(404, '归档文件不存在或不属于受管文件')
    from src.datasets import file_digest
    try: info = json.loads(target.with_suffix('.json').read_bytes())
    except (OSError, ValueError) as exc: raise HTTPException(400, '归档清单不可用') from exc
    if file_digest(target) != info['sha256']: raise HTTPException(400, '归档摘要不匹配，拒绝下载为有效备份')
    refs = verify_snapshot_attachments(target, expected_manifest=info.get('attachments'))
    if not refs:
        return FileResponse(target, media_type='application/octet-stream', filename=f'spark-archive-{archive_id}.sqlite')
    temporary = tempfile.TemporaryDirectory(prefix='spark-archive-download-')
    try:
        download_copy = Path(temporary.name) / f'spark-archive-{archive_id}.sqlite'
        materialize_inline_sqlite_copy(
            target,
            download_copy,
            expected_manifest=info.get('attachments'),
        )
        return FileResponse(
            download_copy,
            media_type='application/octet-stream',
            filename=f'spark-archive-{archive_id}.sqlite',
            background=BackgroundTask(temporary.cleanup),
        )
    except Exception:
        temporary.cleanup()
        raise


@router.get('/api/diagnostics')
def diagnostics(request: Request):
    return JSONResponse(workstation_diagnostics(station(request)),
                        headers={'Content-Disposition': 'attachment; filename="spark-workstation-diagnostics.json"'})


@router.get("/api/export")
def export(request: Request):
    temporary = tempfile.TemporaryDirectory(prefix='spark-session-export-')
    try:
        target = Path(temporary.name) / 'spark-evidence.json'
        stream = HistoryQueries(capture_history(station(request))).export_session(station_id(request))
        with target.open('wb') as output:
            for chunk in stream:
                output.write(chunk)
        return FileResponse(
            target,
            media_type="application/json",
            filename="spark-evidence.json",
            background=BackgroundTask(temporary.cleanup),
        )
    except Exception:
        temporary.cleanup()
        raise
