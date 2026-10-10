"""Persistent gateway inventory. Keys never leave the server-owned database."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StationDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,47}$')
    name: str = Field(min_length=1, max_length=100)
    endpoint: str = Field(max_length=300)
    key: str | None = Field(default=None, min_length=32, max_length=256)
    enabled: bool = True
    revision: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def validate_fields(self):
        self.name = self.name.strip()
        parsed = urlsplit(self.endpoint)
        if (not self.name or parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in ('', '/')
                or parsed.query or parsed.fragment):
            raise ValueError('名称不能为空；工位地址不得包含路径、参数或凭据')
        try:
            parsed.port
        except ValueError as error:
            raise ValueError('工位端口不合法') from error
        self.endpoint = self.endpoint.rstrip('/')
        if self.key is not None and (not self.key.isascii() or any(c.isspace() for c in self.key)):
            raise ValueError('访问密钥必须为 32–256 个 ASCII 非空白字符')
        return self


class RegistryConflict(ValueError):
    pass


class FleetRegistry:
    def __init__(self, path: Path, seeds):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite DELETE journaling avoids leaving credentials in permissive WAL files.
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        path.chmod(0o600)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS inventory (id TEXT PRIMARY KEY, name TEXT NOT NULL, '
                       'endpoint TEXT UNIQUE NOT NULL, key TEXT NOT NULL, enabled INTEGER NOT NULL, '
                       'revision INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS inventory_meta (seeded INTEGER NOT NULL)')
            if not db.execute('SELECT 1 FROM inventory_meta').fetchone():
                for item in seeds:
                    draft = StationDraft(**item)
                    if not draft.key:
                        raise ValueError('初始工位缺少密钥')
                    db.execute('INSERT INTO inventory VALUES (?,?,?,?,?,1)',
                               (draft.id, draft.name, draft.endpoint, draft.key, draft.enabled))
                db.execute('INSERT INTO inventory_meta VALUES (1)')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def stations(self, public=False):
        with self.connect() as db:
            rows = [dict(row) for row in db.execute('SELECT * FROM inventory ORDER BY rowid')]
        for row in rows:
            row['enabled'] = bool(row['enabled'])
            if public:
                row.pop('key')
        return rows

    def get(self, station_id):
        return next((row for row in self.stations() if row['id'] == station_id), None)

    def save(self, draft: StationDraft, creating=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM inventory WHERE id=?', (draft.id,)).fetchone()
            if creating:
                if previous or draft.revision is not None:
                    raise RegistryConflict('工位标识已存在或创建请求含旧版本')
                if db.execute('SELECT COUNT(*) FROM inventory').fetchone()[0] >= 32:
                    raise RegistryConflict('最多登记 32 个工位（含停用工位）')
                if not draft.key:
                    raise ValueError('新增工位需要访问密钥')
                revision = 1
            else:
                if not previous or previous['revision'] != draft.revision:
                    raise RegistryConflict('工位已变更，请刷新后重新编辑')
                revision = previous['revision'] + 1
            key = draft.key or previous['key']
            try:
                if creating:
                    db.execute('INSERT INTO inventory VALUES (?,?,?,?,?,?)',
                               (draft.id, draft.name, draft.endpoint, key, draft.enabled, revision))
                else:
                    db.execute('UPDATE inventory SET name=?,endpoint=?,key=?,enabled=?,revision=? WHERE id=?',
                               (draft.name, draft.endpoint, key, draft.enabled, revision, draft.id))
            except sqlite3.IntegrityError as error:
                raise RegistryConflict('工位标识或边缘地址已登记') from error
        return next(row for row in self.stations(public=True) if row['id'] == draft.id)
