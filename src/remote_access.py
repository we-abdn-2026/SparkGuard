"""Explicit remote access, bounded browser sessions and edge identity checks."""

import asyncio
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import Request, HTTPException, Query
from src.remote_identity import IdentityStore, UserDraft, permitted
from src.protocol import PROTOCOL_VERSION
from fastapi.responses import JSONResponse


class RemoteAccess:
    def __init__(self, token: str, origin: str, station_id: str | None = None, identity_path: Path | None = None):
        parsed = urlsplit(origin)
        if not token.isascii() or len(token) < 32 or len(token) > 256 or any(c.isspace() for c in token):
            raise ValueError('远程访问密钥必须为 32–256 个非空白字符')
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
                or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('请配置完整的远程服务来源地址，不包含路径或凭据')
        self.token = token
        self.origin = origin.rstrip('/')
        self.hostname = parsed.hostname
        self.secure = parsed.scheme == 'https'
        self.station_id = station_id
        self.identity = IdentityStore(identity_path) if identity_path else None
        self.sessions = {}
        self.attempts = {}
        self.lock = threading.Lock()

    @classmethod
    def from_environment(cls):
        path = os.environ.get('SPARK_REMOTE_TOKEN_FILE')
        if not path:
            if os.environ.get('SPARK_PUBLIC_ORIGIN'):
                raise ValueError('远程服务必须配置 SPARK_REMOTE_TOKEN_FILE')
            return None
        return cls(Path(path).read_text(encoding='utf-8').strip(), os.environ.get('SPARK_PUBLIC_ORIGIN', ''),
                   os.environ.get('SPARK_STATION_ID', 'local'),
                   Path(os.environ['SPARK_ACCOUNTS']) if os.environ.get('SPARK_ACCOUNTS') else None)

    def actor(self, request: Request):
        bearer = request.headers.get('authorization', '')
        if bearer and bearer.isascii() and secrets.compare_digest(bearer, 'Bearer ' + self.token):
            return {'username': 'service', 'role': 'admin'}
        with self.lock:
            now = time.time()
            self.sessions = {key: value for key, value in self.sessions.items()
                             if (value['expires'] if isinstance(value, dict) else value) > now}
            session = self.sessions.get(request.cookies.get('spark_session'))
        if not session:
            return None
        if isinstance(session, dict):
            return self.identity.actor(session['username'], session['revision'])
        return {'username': 'shared-key', 'role': 'admin'}

    def authorized(self, request: Request):
        return self.actor(request) is not None

    def install(self, app, mode='edge'):
        @app.middleware('http')
        async def authenticate(request: Request, call_next):
            path = request.url.path
            api = path.startswith('/api/') or '/api/' in path
            audit_id = None
            actor = await asyncio.to_thread(self.actor, request) if api else None
            if api:
                origin = request.headers.get('origin')
                if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin and origin != self.origin:
                    return JSONResponse({'detail': '不允许跨来源操作'}, status_code=403)
                if path not in ('/api/access', '/api/access/login') and actor is None:
                    return JSONResponse({'detail': '远程会话已过期，请重新登录'}, status_code=401)
                if self.identity and request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    # Durability precedes any side effect. Failure to journal prevents execution.
                    try:
                        audit_id = await asyncio.to_thread(self.identity.intent,
                            actor or {'username': 'unauthenticated', 'role': 'none'}, request.method, path)
                    except Exception:
                        return JSONResponse({'detail': '审计记录不可写，操作未执行'}, status_code=503)
                if actor and not permitted(actor['role'], request.method, path):
                    if audit_id:
                        await asyncio.to_thread(self.identity.finish, audit_id, 'denied', 403)
                    return JSONResponse({'detail': '当前账号无权执行该操作'}, status_code=403)
                expected = request.headers.get('x-spark-station-id')
                if expected and self.station_id and expected != self.station_id:
                    if audit_id:
                        await asyncio.to_thread(self.identity.finish, audit_id, 'denied_identity', 409)
                    return JSONResponse({'detail': '工位身份不匹配，操作未执行'}, status_code=409)
            try:
                response = await call_next(request)
            except Exception:
                if audit_id:
                    await asyncio.to_thread(self.identity.finish, audit_id, 'unknown')
                raise
            if audit_id:
                # HTTP acceptance isn't device feedback or completion of an asynchronous task.
                result = 'http_accepted' if response.status_code < 400 else 'unknown' if response.status_code >= 500 else 'http_rejected'
                await asyncio.to_thread(self.identity.finish, audit_id, result, response.status_code,
                                        getattr(request.state, 'login_actor', None))
            if api:
                response.headers['Cache-Control'] = 'no-store'
                response.headers['X-Spark-Protocol'] = PROTOCOL_VERSION
                if self.station_id:
                    response.headers['X-Spark-Station-Id'] = self.station_id
            return response

        @app.get('/api/access')
        def access(request: Request):
            from src.api.profiles import access_metadata
            actor = self.actor(request)
            return {**access_metadata(request, actor['role'] if actor else None), 'mode': mode, 'authenticated': actor is not None, 'station_id': self.station_id,
                    'account_login': self.identity is not None, 'user': actor,
                    'paths': app.state.path_access.capabilities(actor['role'], browse=mode != 'fleet') if actor else None}

        @app.post('/api/access/login')
        async def login(request: Request):
            address = request.client.host if request.client else 'unknown'
            with self.lock:
                now = time.time()
                self.attempts = {key: values for key, values in self.attempts.items() if values[-1] > now - 60}
                values = [t for t in self.attempts.get(address, []) if t > now - 60]
                if len(values) >= 8 or len(self.attempts) >= 1000:
                    return JSONResponse({'detail': '登录尝试过多，请稍后重试'}, status_code=429)
                self.attempts[address] = values + [now]
            body = await request.body()
            if len(body) > 4096:
                return JSONResponse({'detail': '登录输入过长'}, status_code=400)
            try:
                import json
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError('登录输入必须为对象')
                supplied = data.get('key', '')
            except (ValueError, KeyError, TypeError):
                data = {}
                supplied = ''
            actor = None
            if self.identity:
                username, password = data.get('username'), data.get('password')
                if isinstance(username, str) and isinstance(password, str) and len(username) <= 48 and 12 <= len(password) <= 256:
                    actor = await asyncio.to_thread(self.identity.authenticate, username, password)
                if not actor:
                    return JSONResponse({'detail': '账号或密码不正确'}, status_code=401)
            elif not isinstance(supplied, str) or not supplied.isascii() or not secrets.compare_digest(supplied, self.token):
                return JSONResponse({'detail': '访问密钥不正确'}, status_code=401)
            session = secrets.token_urlsafe(32)
            with self.lock:
                self.sessions = {k: v for k, v in self.sessions.items() if (v['expires'] if isinstance(v, dict) else v) > time.time()}
                if len(self.sessions) >= 256:
                    return JSONResponse({'detail': '活跃会话已达上限'}, status_code=429)
                self.sessions[session] = {**actor, 'expires': time.time() + 8 * 3600} if actor else time.time() + 8 * 3600
            request.state.login_actor = actor
            response = JSONResponse({'ok': True})
            response.set_cookie('spark_session', session, max_age=8 * 3600, httponly=True,
                                secure=self.secure, samesite='strict', path='/')
            return response

        @app.post('/api/access/logout')
        def logout(request: Request):
            with self.lock:
                self.sessions.pop(request.cookies.get('spark_session'), None)
            response = JSONResponse({'ok': True})
            response.delete_cookie('spark_session', path='/')
            return response

        if self.identity:
            @app.get('/api/access/users')
            def users():
                return {'users': self.identity.users()}

            @app.post('/api/access/users')
            async def save_user(draft: UserDraft):
                try:
                    return await asyncio.to_thread(self.identity.save_user, draft)
                except ValueError as error:
                    raise HTTPException(409, str(error))

            @app.get('/api/access/audit')
            def audit(before: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=100)):
                return self.identity.audit(before, limit)
