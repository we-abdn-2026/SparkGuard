"""Bounded visual deployment transport, verified before catalog publication."""
import hashlib
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import zipfile

from src.datasets import digest
from src.inspection.registry import VISUAL_METHODS, checked_visual_asset, visual_asset_files

MAX_BYTES = 256 * 1024**2


def build_bundle(source, target, *, registry=VISUAL_METHODS):
    root, recipe = checked_visual_asset(source, registry=registry)
    files = visual_asset_files(recipe, registry=registry)
    if len(files) > 32 or sum((root / name).stat().st_size for name in files) > MAX_BYTES:
        raise ValueError('视觉资产超过传输限制')
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_STORED) as archive:
        for name in files:
            archive.write(root / name, name)
    # Verify source identity after copying; no unvalidated copy leaves the gateway.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='spark-bundle-check-') as temporary:
        identity = unpack_bundle(target, Path(temporary), registry=registry)
        if identity != digest(recipe):
            raise ValueError('打包期间视觉资产发生变化')
    return digest(recipe)


def unpack_bundle(source, target, *, registry=VISUAL_METHODS):
    if Path(source).stat().st_size > MAX_BYTES + 128 * 1024:
        raise ValueError('视觉传输包过大')
    target = target.resolve()
    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        if not 1 <= len(infos) <= 32 or len({info.filename for info in infos}) != len(infos):
            raise ValueError('视觉传输包文件数量或名称不合法')
        if sum(info.file_size for info in infos) > MAX_BYTES:
            raise ValueError('视觉传输包展开后过大')
        for info in infos:
            path = PurePosixPath(info.filename)
            mode = info.external_attr >> 16
            if (path.is_absolute() or PureWindowsPath(info.filename).drive or
                    '..' in path.parts or '\\' in info.filename or info.is_dir()
                    or info.flag_bits & 1 or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                    or str(path) != info.filename
                    or info.file_size > MAX_BYTES or info.compress_size > MAX_BYTES):
                raise ValueError('视觉传输包含不允许的文件')
            destination = target / path
            if not destination.resolve().is_relative_to(target):
                raise ValueError('视觉传输包目标路径越界')
            destination.parent.mkdir(parents=True, exist_ok=True)
            count = 0
            with archive.open(info) as reader, destination.open('xb') as writer:
                while chunk := reader.read(1024 * 1024):
                    count += len(chunk)
                    if count > info.file_size:
                        raise ValueError('视觉传输包文件长度不一致')
                    writer.write(chunk)
    _, recipe = checked_visual_asset(target, registry=registry)
    if set(visual_asset_files(recipe, registry=registry)) != {info.filename for info in infos}:
        raise ValueError('视觉传输包包含配方之外的文件')
    return digest(recipe)
