"""Owned immutable visual recipe assets and explicit, inactive-on-restart selections."""

import copy
import json
from pathlib import Path
import shutil
import threading
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.acquisition import write_json
from src.datasets import digest
from src.inspection.vision_model import validated_files, method_digest

FILES = ('recipe.json', 'weights.pth', 'statistics.npz', 'reference.png')


def stamps(root):
    result = {}
    for name in FILES:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file(): return None
        stat = path.stat()
        result[name] = [stat.st_size, stat.st_mtime_ns]
    return result


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    model_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    timeout_seconds: float = Field(ge=.1, le=10)
    created: float


class Asset(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    id: str = Field(pattern=r'^[a-f0-9]{64}$')
    name: str = Field(min_length=1, max_length=100)
    mode: Literal['raw', 'aligned']
    method: Literal['padim-resnet18-v1']
    method_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    created: float
    stamps: dict[str, list[int]]


class VisionCatalog:
    def __init__(self, database):
        self.root = database.with_name(database.name + '-vision-models').resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'catalog.json'
        self.lock = threading.RLock()
        self.assets, self.selections, self.error = {}, [], ''
        if self.path.exists():
            try:
                if self.path.stat().st_size > 1024 ** 2: raise ValueError('视觉资产目录记录过大')
                data = json.loads(self.path.read_bytes())
                if data['schema_version'] != 1: raise ValueError('视觉资产目录版本不支持')
                assets = data['assets']
                if not isinstance(assets, dict) or len(assets) > 50: raise ValueError('视觉资产记录无效')
                for model_id, asset in assets.items():
                    if len(model_id) != 64 or any(c not in 'abcdef0123456789' for c in model_id):
                        raise ValueError('视觉资产身份无效')
                    assets[model_id] = Asset.model_validate(asset).model_dump()
                    if asset['id'] != model_id or set(asset['stamps']) != set(FILES): raise ValueError('视觉资产格式无效')
                selections = [Selection.model_validate(item).model_dump() for item in data.get('selections', [])]
                if any(item['model_id'] not in assets for item in selections): raise ValueError('视觉配置引用未知资产')
                self.assets, self.selections = assets, selections[-20:]
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.error = f'视觉资产目录无法读取，原文件已保留：{exc}'

    def _save(self, assets, selections):
        if self.error: raise RuntimeError(self.error)
        write_json(self.path, {'schema_version': 1, 'assets': assets, 'selections': selections})

    def register(self, source, name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError('视觉模型名称须为 1..100 字符')
        with self.lock:
            if self.error: raise RuntimeError(self.error)
            root, recipe = validated_files(source)
            model_id = digest(recipe)
            if model_id in self.assets:
                validated_files(self.root / model_id)
                return copy.deepcopy(self.assets[model_id])
            if len(self.assets) >= 50: raise ValueError('视觉模型目录最多登记 50 个版本')
            target = self.root / model_id
            temporary = self.root / ('.import-' + uuid.uuid4().hex)
            temporary.mkdir()
            published = False
            try:
                for filename in FILES:
                    path = (root / filename).resolve()
                    if not path.is_relative_to(root): raise ValueError('视觉模型文件越界')
                    shutil.copyfile(path, temporary / filename)
                _, copied = validated_files(temporary)
                if digest(copied) != model_id: raise ValueError('视觉模型导入期间发生变化')
                if target.exists():
                    _, existing = validated_files(target)
                    if digest(existing) != model_id: raise ValueError('已有视觉资产身份冲突')
                else:
                    temporary.rename(target)
                    published = True
                asset = {'id': model_id, 'name': name.strip(), 'mode': recipe['mode'],
                         'method': recipe['method'], 'method_sha256': recipe['method_sha256'],
                         'created': time.time(), 'stamps': stamps(target)}
                assets = {**self.assets, model_id: asset}
                self._save(assets, self.selections)
                self.assets = assets
                return copy.deepcopy(asset)
            except Exception:
                if published: shutil.rmtree(target)
                raise
            finally:
                shutil.rmtree(temporary, ignore_errors=True)

    def asset_path(self, model_id):
        with self.lock:
            if self.error: raise RuntimeError(self.error)
            if model_id not in self.assets: raise ValueError('视觉模型尚未登记')
            return self.root / model_id

    def record_selection(self, model_id, timeout_seconds):
        selection = Selection.model_validate({'model_id': model_id, 'timeout_seconds': timeout_seconds, 'created': time.time()}).model_dump()
        with self.lock:
            self.asset_path(model_id)
            records = (self.selections + [selection])[-20:]
            self._save(self.assets, records)
            self.selections = records

    def snapshot(self):
        with self.lock:
            current_method = method_digest()
            result = []
            for asset in self.assets.values():
                try:
                    current = stamps(self.root / asset['id'])
                    status = 'missing' if current is None else 'changed' if current != asset['stamps'] else 'compatible' if current_method == asset['method_sha256'] else 'incompatible'
                except OSError: status = 'missing'
                result.append({**asset, 'file_status': status})
            return {'assets': result, 'selections': copy.deepcopy(self.selections), 'error': self.error}
