"""Loopback controller retaining actual subprocess ownership, never inferred from a PID."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, Request

from src.api.profiles import claim_database, resolve_profile

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 'spark-app-controller-v1'
OPENER = build_opener(ProxyHandler({}))
IS_WINDOWS = os.name == 'nt'


def write_receipt(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush(); os.fsync(handle.fileno())
        temporary.chmod(0o600)
        for attempt in range(8):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if not IS_WINDOWS or attempt == 7:
                    raise
                time.sleep(0.025)
    finally:
        if temporary: temporary.unlink(missing_ok=True)


@contextmanager
def command_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0); handle.write(b'0'); handle.flush(); handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc: raise RuntimeError('工作台生命周期操作进行中，请稍后重试。') from exc
        try: yield
        finally:
            if os.name == 'nt':
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def controller_request(record, action='status'):
    if action == 'stop':
        # Verify immutable receipt identity before sending a mutating command.
        controller_request(record, 'status')
    parsed = urlsplit(record.get('controller', ''))
    if (record.get('format') != FORMAT or parsed.scheme != 'http' or parsed.hostname != '127.0.0.1'
            or not parsed.port or parsed.path or parsed.query or parsed.fragment or parsed.username):
        raise ValueError('没有可核验的工作台控制器；不会依据旧进程号操作。')
    request = Request(record['controller']+'/'+action, method='POST' if action == 'stop' else 'GET',
                      headers={'Authorization': 'Bearer '+record['token']})
    with OPENER.open(request, timeout=3) as response: result = json.load(response)
    if (result.get('instance') != record['instance']
            or result.get('profile', 'workstation') != record.get('profile', 'workstation')
            or result.get('database') != record.get('database')
            or result.get('port') != record.get('port')):
        raise ValueError('控制器身份、profile 或数据库不匹配。')
    return result


def port_open(port):
    with socket.socket() as connection:
        connection.settimeout(.3)
        return connection.connect_ex(('127.0.0.1', port)) == 0


def status(receipt, port):
    record = {}
    try:
        record = json.loads(receipt.read_text(encoding='utf-8'))
        if not isinstance(record, dict): raise ValueError('控制器记录格式无效。')
        result = controller_request(record)
        if result.get('port') != port: raise ValueError('控制器端口不匹配。')
        result['managed'] = True
        return result
    except (OSError, ValueError, KeyError):
        occupied = port_open(port)
        terminal = record if isinstance(record, dict) and record.get('format') == FORMAT else {}
        return {'managed': False, 'status': 'unmanaged' if occupied else 'offline', 'url': f'http://127.0.0.1:{port}',
                'profile': terminal.get('profile', 'workstation'),
                'last_status': terminal.get('status'), 'last_error': terminal.get('error'), 'database': terminal.get('database'),
                'message': '端口被未受此入口管理的服务占用；请从原启动入口停止。' if occupied else '控制器离线；历史进程记录不代表运行状态。'}


def wait_ready(receipt, port, process, timeout=60):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        if process.poll() is not None: raise RuntimeError('工作台控制器启动失败，请检查启动日志。')
        result = status(receipt, port)
        if result.get('managed'):
            if result['status'] == 'running': return result
            if result['status'] == 'failed': raise RuntimeError(result.get('error') or '工作台启动失败。')
        time.sleep(.1)
    raise RuntimeError('等待工作台启动超时；请查询 status，勿重复启动。')


def start(receipt, port, database, root=ROOT, api_only=False, remote_config=None, profile=None):
    profile = resolve_profile(profile)
    fleet = remote_config is not None and remote_config.get('mode') == 'fleet'
    if fleet and profile != 'workstation':
        raise ValueError('Fleet 使用独立应用，不接受 Edge/Lab profile')
    current = status(receipt, port)
    if current.get('managed') and current['status'] in ('running', 'starting', 'stopping'):
        if current.get('remote_config') != remote_config:
            raise ValueError('该端口已管理不同部署配置，请显式停止后再启动。')
        if current.get('profile', 'workstation') != profile:
            raise ValueError('该端口已管理不同 profile，请先显式停止原服务。')
        if Path(current['database']).resolve() != database.resolve(): raise ValueError('该端口已管理另一数据库，请选择独立端口。')
        return current
    if port_open(port): raise RuntimeError(current.get('message', '端口已被其他服务占用。'))
    if not api_only and not (root/'frontend/dist/index.html').is_file(): raise ValueError('前端未构建，请先执行 python scripts/prepare_workstation.py。')
    database = Path(database).expanduser().resolve() if fleet else claim_database(database, profile)
    record = {'profile': profile, 'format': FORMAT, 'instance': secrets.token_hex(16), 'token': secrets.token_urlsafe(32),
              'port': port, 'url': f'http://127.0.0.1:{port}', 'database': str(database.resolve()),
              'root': str(root.resolve()), 'status': 'starting', 'created': time.time(),
              'remote_config': remote_config}
    write_receipt(receipt, record)
    with (receipt.parent/f'app-{port}-launcher.log').open('ab') as log:
        options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS} if os.name == 'nt' else {'start_new_session': True}
        process = subprocess.Popen([sys.executable, str(root/'scripts/workstation.py'), 'supervise', '--receipt', str(receipt)],
                                   cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
    return wait_ready(receipt, port, process)


def stop(receipt, port):
    current = status(receipt, port)
    if not current.get('managed'):
        if current['status'] == 'unmanaged': raise RuntimeError(current['message'])
        return current
    record = json.loads(receipt.read_text(encoding='utf-8'))
    controller_request(record, 'stop')
    deadline = time.monotonic()+80
    while time.monotonic() < deadline:
        current = status(receipt, port)
        if not current.get('managed'):
            if port_open(port): raise RuntimeError('控制器已退出但端口仍被占用；不会停止其他服务。')
            saved = json.loads(receipt.read_text(encoding='utf-8'))
            if saved.get('status') == 'failed': raise RuntimeError(saved.get('error', '退出失败'))
            return current
        time.sleep(.2)
    raise RuntimeError('工作台仍在关闭；请查询状态，不使用历史 PID 强制结束。')


def supervise(receipt):
    from src.llm.runtime_log import RuntimeLog
    record = json.loads(receipt.read_text(encoding='utf-8'))
    halted = threading.Event(); child = None
    public = {k:v for k,v in record.items() if k != 'token'}
    log = RuntimeLog(receipt.parent/f"app-{record['port']}.log")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self): self.handle_command('status')
        def do_POST(self): self.handle_command('stop')
        def handle_command(self, action):
            if (self.headers.get('Origin') or self.path != '/'+action
                    or not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer '+record['token'])):
                self.send_error(403); return
            observed = dict(public)
            observed.update(controller_alive=True, process_alive=child is not None and child.poll() is None, log_error=log.error)
            if observed['status'] == 'running' and not observed['process_alive']:
                observed.update(status='failed', error='工作台进程已退出，控制器正在保留失败记录。')
            body = json.dumps(observed, ensure_ascii=False).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)
            if action == 'stop': halted.set()
        def log_message(self, *args): pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler); server.daemon_threads = True
    record['controller'] = f'http://127.0.0.1:{server.server_port}'
    public.update(controller=record['controller'], supervisor_pid=os.getpid())
    write_receipt(receipt, {**record, **public})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig, lambda *_: halted.set())
    try:
        if port_open(record['port']): raise RuntimeError('目标端口已被占用，未启动工作台。')
        env = dict(os.environ); env['SPARK_PROFILE'] = resolve_profile(record.get('profile', 'workstation')); env['SPARK_DATABASE'] = record['database']; env['SPARK_APP_INSTANCE'] = record['instance']; env['SPARK_APP_TOKEN'] = record['token']
        remote = record.get('remote_config')
        if remote:
            command = [sys.executable, str(Path(record['root'])/'scripts/serve_remote.py'), remote['mode'],
                       '--host', remote['host'], '--port', str(record['port']), '--origin', remote['origin'],
                       '--token-file', remote['token_file']]
            for name in ('config', 'fleet_db', 'accounts', 'station_id'):
                if remote.get(name):
                    command += ['--' + name.replace('_', '-'), remote[name]]
            if remote['mode'] == 'edge':
                command += ['--database', record['database'], '--profile', record.get('profile', 'workstation')]
        else:
            command = [sys.executable, '-m', 'uvicorn', 'src.api.app:create_app', '--factory',
                       '--host', '127.0.0.1', '--port', str(record['port']), '--workers', '1', '--log-level', 'warning']
        child = subprocess.Popen(command, cwd=record['root'], env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        log.attach(child); public['app_pid'] = child.pid
        deadline = time.monotonic()+45
        while not halted.is_set():
            if child.poll() is not None: raise RuntimeError(f'工作台进程已退出（{child.returncode}），请检查日志。')
            try:
                headers = {'Authorization': 'Bearer '+Path(remote['token_file']).read_text(encoding='utf-8').strip()} if remote else {}
                request = Request(record['url']+'/api/health', headers=headers)
                with OPENER.open(request, timeout=2) as response: health = json.load(response)
                if (health.get('instance') == record['instance']
                        and (remote and remote['mode'] == 'fleet' or health.get('profile') == record.get('profile', 'workstation'))): break
            except (OSError, ValueError): pass
            if time.monotonic() >= deadline: raise RuntimeError('工作台健康检查超时。')
            halted.wait(.2)
        if not halted.is_set():
            public.update(status='running', started=time.time()); write_receipt(receipt, {**record, **public})
        while not halted.wait(.5):
            if child.poll() is not None: raise RuntimeError(f'工作台进程意外退出（{child.returncode}）。')
    except Exception as exc: public.update(status='failed', error=str(exc))
    finally:
        if public['status'] != 'failed': public['status'] = 'stopping'
        try:
            if child is not None and child.poll() is None:
                try:
                    headers = {'Authorization':'Bearer '+record['token']}
                    if remote:
                        headers = {'Authorization':'Bearer '+Path(remote['token_file']).read_text(encoding='utf-8').strip(),
                                   'X-Spark-Controller-Token':record['token']}
                    request = Request(record['url']+'/api/runtime/shutdown', method='POST', headers=headers)
                    with OPENER.open(request, timeout=3) as response: response.read()
                except OSError:
                    # Startup may fail before HTTP is available. This is still
                    # the process handle created by this controller.
                    child.terminate()
                try: child.wait(timeout=65)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait(timeout=5)
                    public.update(status='failed', error='工作台关闭超时，已结束自有进程；请检查中断任务记录。')
            log.finish()
            if public['status'] != 'failed': public['status'] = 'stopped'
            public['finished'] = time.time(); write_receipt(receipt, {**record, **public})
        finally: server.shutdown(); server.server_close()
