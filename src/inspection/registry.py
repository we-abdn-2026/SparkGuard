"""Outer visual version dispatch; sealed implementations and their hashes stay intact.

Future methods get new specs and implementation files. Never add this module to
the historical METHOD_FILES/deployment_digest lists or mutate a live registry.
The production runtime uses visual_worker; sealed method implementations stay frozen.
"""

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Callable, Iterable, Mapping, Protocol

import cv2
from pydantic import BaseModel

from src.inspection import advanced_visual, patch_memory_visual, release_deployment, vision_model

ORIGINAL_FILES = ('recipe.json', 'weights.pth', 'statistics.npz', 'reference.png')


class VisualModel(Protocol):
    id: str
    producer: dict
    recipe: dict

    def predict(self, frame) -> dict: ...


@dataclass(frozen=True)
class VisualMethodSpec:
    method: str
    schema_version: int
    recipe_model: type[BaseModel]
    method_sha256: Callable[[], str]
    required_files: Callable[[dict], tuple[str, ...]]
    check_asset: Callable[[Path], tuple[Path, dict]]
    load_model: Callable[..., VisualModel]
    modes: tuple[str, ...] = ('raw', 'aligned')
    # Only historical catalog records may omit their explicit file inventory.
    catalog_default_files: tuple[str, ...] | None = None
    catalog_files_from_stamps: bool = False

    def __post_init__(self):
        if (not isinstance(self.method, str) or not self.method or
                type(self.schema_version) is not int or self.schema_version < 1 or
                not isinstance(self.modes, tuple) or not self.modes or
                any(not isinstance(mode, str) or not mode for mode in self.modes) or
                (self.catalog_default_files is not None and not isinstance(self.catalog_default_files, tuple))):
            raise ValueError('视觉方法注册信息无效')


def make_visual_registry(specs: Iterable[VisualMethodSpec]) -> Mapping[str, VisualMethodSpec]:
    """Build a detached immutable registry; duplicate identities cannot override v1."""
    registered = {}
    for spec in specs:
        if spec.method in registered:
            raise ValueError('视觉方法身份重复，不能替换已注册方法')
        registered[spec.method] = spec
    return MappingProxyType(registered)


VISUAL_METHODS = make_visual_registry((
    VisualMethodSpec(
        method='padim-resnet18-v1', schema_version=1, recipe_model=vision_model.Recipe,
        method_sha256=vision_model.method_digest, required_files=lambda recipe: ORIGINAL_FILES,
        check_asset=vision_model.validated_files, load_model=vision_model.VisionModel,
        catalog_default_files=ORIGINAL_FILES,
    ),
    VisualMethodSpec(
        method='frozen-padim-v1', schema_version=2, recipe_model=release_deployment.DeploymentRecipe,
        method_sha256=release_deployment.deployment_digest,
        required_files=lambda recipe: ('recipe.json', *recipe['files']),
        check_asset=release_deployment.validated_deployment, load_model=release_deployment.FrozenVisionModel,
        catalog_files_from_stamps=True,
    ),
    VisualMethodSpec(
        method=patch_memory_visual.PATCH_MEMORY_METHOD,
        schema_version=3,
        recipe_model=patch_memory_visual.PatchMemoryRecipe,
        method_sha256=patch_memory_visual.patch_memory_method_digest,
        required_files=patch_memory_visual.patch_memory_required_files,
        check_asset=patch_memory_visual.validated_patch_memory_asset,
        load_model=patch_memory_visual.DensePatchVisionModel,
    ),
    VisualMethodSpec(
        method=advanced_visual.ADVANCED_VISUAL_METHOD,
        schema_version=4,
        recipe_model=advanced_visual.StratifiedVisualRecipe,
        method_sha256=advanced_visual.advanced_visual_method_digest,
        required_files=advanced_visual.advanced_visual_required_files,
        check_asset=advanced_visual.validated_advanced_visual_asset,
        load_model=advanced_visual.StratifiedShrinkageVisionModel,
        modes=advanced_visual.ADVANCED_VISUAL_MODES,
    ),
))


def get_visual_method(method, *, registry=VISUAL_METHODS) -> VisualMethodSpec:
    try:
        return registry[method]
    except (KeyError, TypeError) as exc:
        raise ValueError('未知视觉方法，请选择已注册方法的部署配方目录') from exc


def validate_visual_recipe(recipe, *, registry=VISUAL_METHODS) -> tuple[VisualMethodSpec, dict]:
    if not isinstance(recipe, dict):
        raise ValueError('视觉配方必须为对象')
    spec = get_visual_method(recipe.get('method'), registry=registry)
    schema = recipe.get('schema_version')
    if type(schema) is not int or schema != spec.schema_version:
        raise ValueError('未知视觉 schema_version，不能替换为其他版本')
    validated = spec.recipe_model.model_validate(recipe).model_dump()
    if validated['method'] != spec.method or validated['mode'] not in spec.modes:
        raise ValueError('视觉配方与注册方法身份或模式不匹配')
    return spec, validated


def checked_visual_file_names(files) -> tuple[str, ...]:
    names = tuple(files)
    if (not 1 <= len(names) <= 32 or any(not isinstance(name, str) for name in names) or
            len(set(names)) != len(names) or 'recipe.json' not in names):
        raise ValueError('视觉资产文件清单无效')
    for name in names:
        path = PurePosixPath(name)
        if (not name or path.is_absolute() or PureWindowsPath(name).drive or
                '..' in path.parts or '\\' in name or '\x00' in name or
                str(path) != name or path == PurePosixPath('.')):
            raise ValueError('视觉资产文件路径越界或无效')
    return names


def visual_asset_files(recipe, *, registry=VISUAL_METHODS) -> tuple[str, ...]:
    spec, validated = validate_visual_recipe(recipe, registry=registry)
    return checked_visual_file_names(spec.required_files(validated))


def visual_method_digest(method, *, registry=VISUAL_METHODS) -> str:
    return get_visual_method(method, registry=registry).method_sha256()


def checked_visual_asset(root, *, registry=VISUAL_METHODS) -> tuple[Path, dict]:
    root = Path(root).expanduser().resolve()
    path = (root / 'recipe.json').resolve()
    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > 128 * 1024:
        raise ValueError('视觉配方缺失、越界或过大')
    spec, recipe = validate_visual_recipe(json.loads(path.read_bytes()), registry=registry)
    if recipe['method_sha256'] != spec.method_sha256():
        raise ValueError('视觉方法版本摘要不匹配')
    for name in visual_asset_files(recipe, registry=registry):
        asset = (root / name).resolve()
        if not asset.is_relative_to(root) or not asset.is_file():
            raise ValueError('视觉资产文件缺失或越界')
    checked_root, checked_recipe = spec.check_asset(root)
    if checked_root != root or checked_recipe != recipe:
        raise ValueError('视觉资产校验期间配方身份发生变化')
    return checked_root, checked_recipe


def load_visual_asset(root, features=None, *, registry=VISUAL_METHODS) -> VisualModel:
    root, recipe = checked_visual_asset(root, registry=registry)
    return get_visual_method(recipe['method'], registry=registry).load_model(root, features)


def visual_worker(connection, root, *, include_spatial=False):
    """Spawn-safe S5 entry, preserving the frozen worker wire/error contract."""
    try:
        model = load_visual_asset(root)
        tap = None
        if include_spatial:
            from src.inspection.spatial_evidence import SpatialModelTap
            tap = SpatialModelTap(model, root=root)
        connection.send({'ready': True, 'id': model.id, 'producer': model.producer, 'mode': model.recipe['mode']})
        while True:
            sequence, frame = connection.recv()
            spatial = None
            try:
                if tap is not None:
                    prediction, spatial = tap.predict_with_spatial(frame)
                else:
                    prediction = model.predict(frame)
            except (RuntimeError, ValueError, cv2.error, FloatingPointError) as exc:
                prediction = {'status': 'error', 'error': f'视觉推理失败：{type(exc).__name__}: {exc}'[:2000]}
                if tap is not None:
                    from src.inspection.spatial_evidence import unavailable_spatial_evidence
                    spatial = {
                        'spatial_evidence': unavailable_spatial_evidence(
                            'worker_inference_error',
                            source_kind='local_visual',
                            provenance=str(model.producer.get('provenance') or 'upstream'),
                        ),
                        'mask_56': None,
                        'heatmap_png': None,
                    }
            if include_spatial:
                connection.send({'sequence': sequence, 'prediction': prediction, 'spatial': spatial})
            else:
                connection.send({'sequence': sequence, 'prediction': prediction})
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        try:
            connection.send({'ready': False, 'error': f'视觉进程失败：{type(exc).__name__}: {exc}'[:2000]})
        except (EOFError, BrokenPipeError, OSError):
            pass
    finally:
        connection.close()
