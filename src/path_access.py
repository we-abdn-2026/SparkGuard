"""Host path boundary at HTTP adapters; historical measurement code stays frozen."""

import os
from pathlib import Path
import re
import stat

from fastapi import HTTPException


def host_path_endpoint(method, path):
    """Gate old/unrestricted upstreams before Fleet forwards host path requests."""
    target = path[4:] if path.startswith('lab/') else path
    return (target == 'local/paths' or method == 'POST' and (
        target in ('source', 'datasets/import', 'inspection-results/import', 'vision/models/import',
                   'vision/models/import-release', 'vision/connect', 'review-studies/import',
                   'model/configure', 'model/connect', 'model/policy') or
        bool(re.fullmatch(r'vision/models/[^/]+/repair|model/(check|start|restart|prepare|validate|switch|rollback)', target))))


class PathAccess:
    def __init__(self, remote: bool, database: Path):
        self.remote = remote
        # The deployment chooses the database directory, never an HTTP caller.
        self.root = Path(database).expanduser().absolute().parent.resolve() / 'imports'

    def capabilities(self, role='admin', *, browse=True):
        return {'scope': 'managed_imports' if self.remote else 'local_any',
                'roots': [str(self.root)] if self.remote else [],
                'browse': browse and (not self.remote or role == 'admin'),
                'import': not self.remote or role == 'admin',
                'symlinks': not self.remote}

    def executable(self, value):
        if value:
            try:
                self.checked(value)
            except HTTPException as exc:
                # Model lifecycle also runs outside HTTP (autostart/recovery).
                raise ValueError(exc.detail) from exc

    @staticmethod
    def no_links(path):
        # Inspect the original spelling, before resolve() can hide a symlink.
        for ancestor in (*reversed(path.parents), path):
            try:
                mode = ancestor.lstat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(mode) or getattr(ancestor, 'is_junction', lambda: False)():
                raise HTTPException(403, '远程路径禁止符号链接或链接祖先目录，请将文件复制到受管导入目录')

    def checked(self, value, *, tree=False):
        path = Path(value).expanduser()
        if not self.remote:
            return path
        if ('..' in path.parts or (os.name != 'nt' and '\\' in str(path)) or '\x00' in str(path)
                or any(':' in part for part in path.parts if part != path.anchor)):
            raise HTTPException(403, '远程路径禁止目录穿越，请使用受管导入目录内的路径')
        if not path.is_absolute():
            path = self.root / path
        try:
            if not path.is_relative_to(self.root):
                raise HTTPException(403, '远程模式仅允许受管导入目录内的路径，请先由部署人员放入 imports/ 目录')
            self.no_links(self.root)
            self.no_links(path)
            if not path.resolve().is_relative_to(self.root.resolve()):
                raise HTTPException(403, '远程模式仅允许受管导入目录内的路径，请先由部署人员放入 imports/ 目录')
            if not path.exists():
                raise HTTPException(400, '受管导入路径不存在，请先由部署人员放入文件')
            if tree and path.is_dir():
                count = 0
                # Never follow links, including links to another managed location.
                pending = [path]
                while pending:
                    directory = pending.pop()
                    self.no_links(directory)
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            count += 1
                            if count > 100000:
                                raise HTTPException(400, '受管导入目录项目过多，请拆分后导入')
                            self.no_links(Path(entry.path))
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(Path(entry.path))
                            elif not entry.is_file(follow_symlinks=False):
                                raise HTTPException(403, '受管导入仅允许普通文件和目录')
            elif not path.is_file() and not path.is_dir():
                raise HTTPException(403, '受管导入仅允许普通文件和目录')
            return path
        except (OSError, ValueError) as exc:
            raise HTTPException(400, '受管导入路径无法读取，请检查文件与目录权限') from exc

    def dataset(self, value):
        path = self.checked(value)
        if self.remote:
            # Check media before the frozen importer resolves their spelling.
            from src.datasets import Manifest
            try:
                if not path.is_file() or path.stat().st_size > 1024 * 1024:
                    raise HTTPException(400, '清单必须是存在的 JSON 文件，且不超过 1 MiB')
                manifest = Manifest.model_validate_json(path.read_bytes())
            except OSError as exc:
                raise HTTPException(400, '受管数据集清单无法读取，请检查文件权限') from exc
            for sample in manifest.samples:
                self.checked(path.parent / sample.path)
        return path

    def listing(self, value, local_root):
        if not self.remote:
            root = Path(value).expanduser().resolve() if value else local_root
        else:
            # A missing imports directory is empty, never a reason to browse cwd.
            self.no_links(self.root)
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(400, '受管导入目录无法创建，请检查部署目录权限') from exc
            root = self.checked(value or self.root)
        if not root.is_dir():
            raise HTTPException(400, '目录不存在，请输入可访问的目录')
        try:
            entries = list(root.iterdir())
            if self.remote:
                entries = [entry for entry in entries if not entry.is_symlink()
                           and not getattr(entry, 'is_junction', lambda: False)()
                           and (entry.is_file() or entry.is_dir())]
            entries.sort(key=lambda item: (not item.is_dir(), item.name.casefold()))
            return {'path': str(root), 'parent': str(root if self.remote and root == self.root else root.parent),
                    'entries': [{'name': item.name, 'path': str(item), 'directory': item.is_dir()}
                                for item in entries[:500] if not item.name.startswith('.')],
                    'truncated': len(entries) > 500}
        except OSError as exc:
            raise HTTPException(400, '目录无法读取，请检查权限或手动输入路径') from exc
