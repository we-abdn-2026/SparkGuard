"""Visual asset and realtime vision HTTP adapters; maintenance and locks stay unchanged."""

import asyncio
import hashlib
from pathlib import Path
import tempfile

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator, ValidationError

from src.api.commands import DatasetImportCommand
from src.api.deps import path_access, station


class ReleaseImportCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    protocol: str = Field(min_length=1, max_length=2000)
    weights: str = Field(min_length=1, max_length=2000)
    name: str = Field(min_length=1, max_length=100)


class AssetRemovalCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[a-f0-9]{64}$')


class VisionCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    model_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    timeout_seconds: float = Field(default=2., ge=.1, le=10, allow_inf_nan=False)

    @model_validator(mode='after')
    def single_target(self):
        if (self.path is None) == (self.model_id is None): raise ValueError('请选择一个已登记模型或提供一个模型目录')
        return self


class VisionImportCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=100)


router = APIRouter()


@router.get('/api/vision/models')
def visual_assets(request: Request):
    return station(request).vision_catalog.snapshot()


@router.post('/api/vision/models/transfer')
async def transfer_visual_asset(request: Request, name: str = Query(min_length=1, max_length=100),
                                model_id: str = Query(pattern=r'^[a-f0-9]{64}$')):
    from src.inspection.transfer import MAX_BYTES, unpack_bundle
    s = station(request)
    expected = request.headers.get('x-spark-bundle-sha256', '')
    if len(expected) != 64 or any(c not in 'abcdef0123456789' for c in expected):
        raise HTTPException(422, '缺少传输包摘要')
    with tempfile.TemporaryDirectory(prefix='spark-vision-transfer-') as temporary:
        root = Path(temporary)
        bundle = root/'bundle.zip'
        count, digest = 0, hashlib.sha256()
        with bundle.open('wb') as writer:
            async for chunk in request.stream():
                count += len(chunk)
                if count > MAX_BYTES + 128 * 1024:
                    raise HTTPException(413, '视觉传输包过大')
                writer.write(chunk); digest.update(chunk)
        if digest.hexdigest() != expected:
            raise HTTPException(422, '视觉传输包摘要不一致')
        target = root/'unpacked'; target.mkdir()
        identity = await asyncio.to_thread(unpack_bundle, bundle, target)
        if identity != model_id:
            raise HTTPException(422, '视觉配方身份与发送任务不一致')
        return await asyncio.to_thread(s.vision_catalog.register, target, name)


@router.post('/api/vision/models/import')
def import_visual_asset(command: VisionImportCommand, request: Request):
    try:
        return station(request).vision_catalog.register(path_access(request).checked(command.path, tree=True), command.name)
    except ValidationError as exc:
        raise ValueError('视觉配方格式不受支持或字段缺失，请选择导出的 PaDiM 部署配方目录。') from exc
    except OSError as exc:
        raise ValueError(f'视觉模型登记失败，请检查目录与读写权限：{exc}') from exc


@router.post('/api/vision/models/import-release')
def import_visual_release(command: ReleaseImportCommand, request: Request):
    from src.inspection.release_deployment import export_release
    s = station(request)
    s.begin_maintenance()
    try:
        with tempfile.TemporaryDirectory(prefix='spark-release-deploy-') as temporary:
            target = Path(temporary) / 'deployment'
            export_release(path_access(request).checked(command.protocol, tree=True),
                           path_access(request).checked(command.weights), target)
            return s.vision_catalog.register(target, command.name)
    except (OSError, KeyError, TypeError, ValidationError) as exc:
        raise ValueError('封存协议不完整或文件不可读，请选择含 frozen、分区与封存回执的研发协议目录') from exc
    finally: s.end_maintenance()


def require_asset_inactive(s, model_id):
    with s.lock:
        if s.monitor.vision is not None and s.monitor.vision.id == model_id:
            raise RuntimeError('该视觉模型仍在使用，请先停用或切换后再修复／卸载')


@router.post('/api/vision/models/{model_id}/repair')
def repair_visual_asset(model_id: str, command: DatasetImportCommand, request: Request):
    s = station(request); s.begin_maintenance()
    try:
        require_asset_inactive(s, model_id)
        return s.vision_catalog.repair(model_id, path_access(request).checked(command.path, tree=True))
    except OSError as exc: raise ValueError('修复失败，请检查原配方路径与磁盘权限；原资产保留') from exc
    finally: s.end_maintenance()


@router.get('/api/vision/models/{model_id}/removal-preview')
def removal_preview(model_id: str, request: Request):
    s = station(request)
    require_asset_inactive(s, model_id)
    result = s.vision_catalog.removal_preview(model_id)
    with s.monitor.store.connect() as db:
        result['historical_events'] = db.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT event_id FROM event_projection WHERE inspection_version=? "
            "UNION "
            "SELECT event_id FROM event_projection WHERE detection_version=?"
            ")",
            (model_id, model_id),
        ).fetchone()[0]
    return result


@router.post('/api/vision/models/{model_id}/remove')
def remove_visual_asset(model_id: str, command: AssetRemovalCommand, request: Request):
    s = station(request); s.begin_maintenance()
    try:
        require_asset_inactive(s, model_id)
        return s.vision_catalog.retire(model_id, command.token)
    except OSError as exc: raise ValueError('卸载未完成，原资产或回收副本保留；请检查磁盘权限') from exc
    finally: s.end_maintenance()


@router.post('/api/vision/models/retired/{retirement_id}/restore')
def restore_visual_asset(retirement_id: str, request: Request):
    s = station(request); s.begin_maintenance()
    try: return s.vision_catalog.restore(retirement_id)
    except OSError as exc: raise ValueError('恢复失败，回收文件保留；请检查目录与权限') from exc
    finally: s.end_maintenance()


@router.post('/api/vision/connect')
def connect_vision(command: VisionCommand, request: Request):
    s = station(request)
    root = s.vision_catalog.asset_path(command.model_id) if command.model_id else path_access(request).checked(command.path, tree=True)
    return s.connect_vision(root, command.timeout_seconds, command.model_id)


@router.delete('/api/vision')
def disconnect_vision(request: Request):
    return station(request).disconnect_vision()
