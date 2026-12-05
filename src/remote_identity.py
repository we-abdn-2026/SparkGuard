"""Personal accounts and durable HTTP operation audit, separate from service keys."""
import hashlib
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from pydantic import BaseModel, ConfigDict, Field

ROLES = ('viewer', 'operator', 'admin')


class UserDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(pattern=r'^[a-z][a-z0-9_.-]{0,47}$')
    password: str | None = Field(default=None, min_length=12, max_length=256)
    role: str = Field(pattern=r'^(viewer|operator|admin)$')
    enabled: bool = True
    revision: int | None = Field(default=None, ge=1)


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()


class IdentityStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        path.chmod(0o600)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, salt TEXT NOT NULL, '
                       'digest TEXT NOT NULL, role TEXT NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS access_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                       'created REAL NOT NULL, finished REAL, actor TEXT NOT NULL, role TEXT NOT NULL, '
                       'method TEXT NOT NULL, path TEXT NOT NULL, result TEXT NOT NULL, status INTEGER)')
            db.execute("UPDATE access_audit SET result='unknown_after_restart' WHERE result='intent'")
        self.dummy_salt = secrets.token_hex(16)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def users(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT username,role,enabled,revision FROM users ORDER BY username')]

    def actor(self, username, revision):
        with self.connect() as db:
            row = db.execute('SELECT username,role,enabled,revision FROM users WHERE username=?', (username,)).fetchone()
        return dict(row) if row and row['enabled'] and row['revision'] == revision else None

    def authenticate(self, username, password):
        with self.connect() as db:
            row = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        digest = password_hash(password, row['salt'] if row else self.dummy_salt)
        if row and row['enabled'] and secrets.compare_digest(digest, row['digest']):
            return {'username': row['username'], 'role': row['role'], 'revision': row['revision']}
        return None

    def save_user(self, draft: UserDraft, bootstrap=False):
        salt = secrets.token_hex(16)
        digest = password_hash(draft.password, salt) if draft.password else None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM users WHERE username=?', (draft.username,)).fetchone()
            if bootstrap and db.execute('SELECT 1 FROM users').fetchone():
                raise ValueError('账号库已初始化；请通过管理员账号维护')
            if existing and existing['revision'] != draft.revision or not existing and draft.revision is not None:
                raise ValueError('账号已变更，请刷新后重新编辑')
            if existing and existing['role'] == 'admin' and existing['enabled'] and (draft.role != 'admin' or not draft.enabled):
                count = db.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND enabled=1").fetchone()[0]
                if count <= 1:
                    raise ValueError('不能停用或降级最后一个管理员')
            if not existing and (not digest or not draft.enabled and bootstrap or bootstrap and draft.role != 'admin'):
                raise ValueError('新增账号需要密码；首次初始化须为启用的管理员')
            revision = existing['revision'] + 1 if existing else 1
            db.execute('INSERT OR REPLACE INTO users VALUES (?,?,?,?,?,?)',
                       (draft.username, salt if digest else existing['salt'], digest or existing['digest'],
                        draft.role, draft.enabled, revision))
        return {'username': draft.username, 'role': draft.role, 'enabled': draft.enabled, 'revision': revision}

    def intent(self, actor, method, path):
        # Strip query and never save request bodies, passwords, cookies or service keys.
        with self.connect() as db:
            cursor = db.execute('INSERT INTO access_audit (created,actor,role,method,path,result) VALUES (?,?,?,?,?,?)',
                                (time.time(), actor['username'], actor['role'], method, path[:1000], 'intent'))
            return cursor.lastrowid

    def finish(self, audit_id, result, status=None, actor=None):
        with self.connect() as db:
            if actor:
                db.execute('UPDATE access_audit SET actor=?,role=? WHERE id=?',
                           (actor['username'], actor['role'], audit_id))
            db.execute('UPDATE access_audit SET finished=?,result=?,status=? WHERE id=?',
                       (time.time(), result, status, audit_id))

    def audit(self, before=None, limit=50):
        with self.connect() as db:
            rows = [dict(row) for row in db.execute('SELECT * FROM access_audit WHERE id < ? ORDER BY id DESC LIMIT ?',
                                                   (before or 2**63-1, min(max(limit, 1), 100)+1))]
        return {'items': rows[:limit], 'next_cursor': rows[limit-1]['id'] if len(rows) > limit else None}


def permitted(role, method, path):
    route = '/api/' + path.split('/api/', 1)[1] if '/api/' in path else path
    if route == '/api/lab' or route.startswith('/api/lab/'):
        return role == 'admin'
    if route in ('/api/access', '/api/access/login', '/api/access/logout'):
        return True
    if role == 'admin':
        return True
    if route == '/api/local/paths':
        return False
    if route.startswith(('/api/access/users', '/api/access/audit', '/api/fleet/registry', '/api/fleet/jobs', '/api/fleet/assets', '/api/fleet/canary')):
        return False
    if method in ('GET', 'HEAD', 'OPTIONS'):
        return True
    if role != 'operator':
        return False
    return bool(route in ('/api/capture', '/api/baseline', '/api/replay', '/api/replay/step', '/api/acquisition/preview')
                or re.fullmatch(r'/api/line-control/(stop|reset|confirm)', route)
                or re.fullmatch(r'/api/sessions/[^/]+/incidents/\d+/(assessment|review|hard-case|fault-case)', route)
                or re.fullmatch(r'/api/regimes/[^/]+/activate', route)
                or re.fullmatch(r'/api/acquisition/batches(?:/[^/]+/(?:samples(?:/[^/]+)?|publish))?', route))
