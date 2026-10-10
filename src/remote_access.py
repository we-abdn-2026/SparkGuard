"""Explicit remote access, bounded browser sessions and edge identity checks."""

import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse


class RemoteAccess:
    def __init__(self, token: str, origin: str, station_id: str | None = None):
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
        return cls(Path(path).read_text().strip(), os.environ.get('SPARK_PUBLIC_ORIGIN', ''),
                   os.environ.get('SPARK_STATION_ID', 'local'))

    def authorized(self, request: Request):
        bearer = request.headers.get('authorization', '')
        if bearer and bearer.isascii() and secrets.compare_digest(bearer, 'Bearer ' + self.token):
            return True
        with self.lock:
            now = time.time()
            self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
            return request.cookies.get('spark_session') in self.sessions

    def install(self, app, mode='edge'):
        @app.middleware('http')
        async def authenticate(request: Request, call_next):
            path = request.url.path
            if path.startswith('/api/') or '/api/' in path:
                origin = request.headers.get('origin')
                if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin and origin != self.origin:
                    return JSONResponse({'detail': '不允许跨来源操作'}, status_code=403)
                if path not in ('/api/access', '/api/access/login') and not self.authorized(request):
                    return JSONResponse({'detail': '远程会话已过期，请重新登录'}, status_code=401)
                expected = request.headers.get('x-spark-station-id')
                if expected and self.station_id and expected != self.station_id:
                    return JSONResponse({'detail': '工位身份不匹配，操作未执行'}, status_code=409)
            response = await call_next(request)
            if path.startswith('/api/') or '/api/' in path:
                response.headers['Cache-Control'] = 'no-store'
                if self.station_id:
                    response.headers['X-Spark-Station-Id'] = self.station_id
            return response

        @app.get('/api/access')
        def access(request: Request):
            return {'mode': mode, 'authenticated': self.authorized(request), 'station_id': self.station_id}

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
                supplied = json.loads(body)['key']
            except (ValueError, KeyError, TypeError):
                supplied = ''
            if not isinstance(supplied, str) or not supplied.isascii() or not secrets.compare_digest(supplied, self.token):
                return JSONResponse({'detail': '访问密钥不正确'}, status_code=401)
            session = secrets.token_urlsafe(32)
            with self.lock:
                self.sessions = {k: v for k, v in self.sessions.items() if v > time.time()}
                if len(self.sessions) >= 256:
                    return JSONResponse({'detail': '活跃会话已达上限'}, status_code=429)
                self.sessions[session] = time.time() + 8 * 3600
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
