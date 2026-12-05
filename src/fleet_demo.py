"""Isolated loopback fleet profiles using the existing authenticated controllers."""
import json
from pathlib import Path
import secrets
import shutil
import tempfile

from src.app_runtime import command_lock, port_open, start, status, stop, write_receipt
from src.remote_identity import IdentityStore, UserDraft
from src.llm.policy import DEFAULT_POLICY

FORMAT = 'spark-fleet-demo-v1'


def prepare(directory, password, ports=(8506, 8507, 8505)):
    directory = Path(directory).absolute()
    if directory.exists() or directory.is_symlink():
        raise ValueError('演示目录已存在；不会覆盖账号、配置或证据，请使用 status 或选择新目录。')
    if len(set(ports)) != 3 or any(not 1024 <= p <= 65535 for p in ports) or {8501, 11435} & set(ports):
        raise ValueError('需要三个不同的 1024–65535 端口，不能占用日常 8501／11435。')
    UserDraft(username='admin', password=password, role='admin')
    directory.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.fleet-prepare-', dir=directory.parent))
    temporary.chmod(0o700)
    try:
        profiles = []
        for index, (name, port) in enumerate(zip(('demo-a', 'demo-b', 'gateway'), ports)):
            key = temporary / f'{name}.key'
            key.write_text(secrets.token_urlsafe(48) + '\n', encoding='utf-8'); key.chmod(0o600)
            profiles.append({'id': name, 'port': port, 'origin': f'http://127.0.0.1:{port}'})
            if name != 'gateway':
                database = temporary / name / 'evidence.db'
                database.parent.mkdir()
                write_receipt(database.with_name('evidence.db-model.json'), {
                    'name': 'spark-drift:1.7b-q4', 'endpoint': f'http://127.0.0.1:{11436 + index}',
                    'executable': '', 'validations': [], 'previous_name': None,
                    'deployments': {}, 'policy': {**DEFAULT_POLICY, 'autostart': False, 'auto_restart': False}})
        IdentityStore(temporary / 'accounts.sqlite').save_user(
            UserDraft(username='admin', password=password, role='admin'), bootstrap=True)
        write_receipt(temporary / 'fleet.json', {'stations': [
            {'id': p['id'], 'name': f'演示工位 {"A" if i == 0 else "B"}',
             'endpoint': p['origin'], 'token_file': f"{p['id']}.key"} for i, p in enumerate(profiles[:2])]})
        write_receipt(temporary / 'plan.json', {'format': FORMAT, 'profiles': profiles})
        temporary.rename(directory)
    finally:
        if temporary.exists(): shutil.rmtree(temporary)
    return {'directory': str(directory), 'url': profiles[-1]['origin'], 'username': 'admin',
            'message': '独立演示已准备，尚未启动；密码和密钥不显示。模型自动动作关闭。'}


def profiles(directory):
    directory = Path(directory).resolve(strict=True)
    plan = json.loads((directory / 'plan.json').read_text(encoding='utf-8'))
    rows = plan.get('profiles', [])
    if plan.get('format') != FORMAT or [p.get('id') for p in rows] != ['demo-a', 'demo-b', 'gateway']:
        raise ValueError('不是受支持的独立演示目录。')
    ports = [p['port'] for p in rows]
    if len(set(ports)) != 3 or any(type(p) is not int or not 1024 <= p <= 65535 for p in ports) or {8501, 11435} & set(ports):
        raise ValueError('演示端口配置无效。')
    for row in rows:
        if row['origin'] != f"http://127.0.0.1:{row['port']}":
            raise ValueError('演示仅支持回环地址。')
        gateway = row['id'] == 'gateway'
        row['receipt'] = directory / f"{row['id']}-controller.json"
        row['database'] = directory / row['id'] / 'evidence.db'
        row['config'] = {'mode': 'fleet' if gateway else 'edge', 'host': '127.0.0.1',
            'origin': row['origin'], 'token_file': str(directory / f"{row['id']}.key"),
            'station_id': None if gateway else row['id'],
            'config': str(directory / 'fleet.json') if gateway else None,
            'fleet_db': str(directory / 'fleet.sqlite') if gateway else None,
            'accounts': str(directory / 'accounts.sqlite') if gateway else None}
    return directory, rows


def operate(directory, action):
    directory, rows = profiles(directory)
    with command_lock(directory / 'demo.lock'):
        observed = [(row, status(row['receipt'], row['port'])) for row in rows]
        if action == 'status':
            return {'url': rows[-1]['origin'], 'profiles': [
                {'id': r['id'], 'url': r['origin'], 'status': s['status'], 'managed': s['managed'],
                 'message': s.get('error') or s.get('message', '')} for r, s in observed]}
        for row, current in observed:
            if current.get('managed') and current.get('remote_config') != row['config']:
                raise ValueError('演示控制器的部署身份不匹配；未操作任何进程。')
            if current['status'] == 'unmanaged':
                raise RuntimeError('演示端口被其他服务占用；请从原入口停止或选择新演示目录。')
        if action in ('stop', 'restart'):
            for row in reversed(rows): stop(row['receipt'], row['port'])
        if action in ('start', 'restart'):
            created = []
            try:
                for row in rows:
                    current = status(row['receipt'], row['port'])
                    if not current.get('managed'):
                        if port_open(row['port']): raise RuntimeError('启动前端口已被占用。')
                        created.append(row)
                    start(row['receipt'], row['port'], row['database'], remote_config=row['config'])
            except Exception:
                # Only controllers created by this invocation are candidates for rollback.
                for row in reversed(created):
                    try: stop(row['receipt'], row['port'])
                    except (ValueError, RuntimeError, OSError): pass
                raise
        elif action != 'stop':
            raise ValueError('不支持的演示操作。')
    return operate(directory, 'status')
