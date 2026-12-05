"""Server-owned deployment profiles, route availability and effective action grants.

No request input selects a profile. Capability names are router endpoint names;
body-dispatched capture/model actions are additionally expanded for UI consumers.
Grants intersect physical availability with the existing HTTP authorization policy.
"""

import json
import os
from pathlib import Path
import re
import tempfile

from src.remote_identity import permitted

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ('workstation', 'edge', 'lab')
DEFAULT_DATABASE = ROOT / 'data/db/drift_monitor.db'
LAB_DATABASE = ROOT / 'data/lab/lab.db'


def resolve_profile(profile=None):
    value = profile if profile is not None else os.environ.get('SPARK_PROFILE', 'workstation')
    if value not in PROFILES:
        raise ValueError('profile 必须是 workstation、edge 或 lab')
    return value


def default_port():
    return 8501


def lab_database(database):
    """Evidence domains stay separate even when a caller supplies a temporary DB."""
    if database == DEFAULT_DATABASE.resolve():
        return resolve_database(LAB_DATABASE, 'lab')
    return resolve_database(database.parent / f'{database.stem}-lab' / 'lab.db', 'lab')


def resolve_database(database, profile):
    value = database if database is not None else os.environ.get('SPARK_DATABASE')
    path = Path(value or (LAB_DATABASE if profile == 'lab' else DEFAULT_DATABASE)).expanduser().resolve()
    if profile == 'lab' and path.parent == DEFAULT_DATABASE.parent.resolve():
        raise ValueError('Lab 必须使用独立数据目录，禁止混用生产 drift_monitor.db 或其资产目录')
    if profile != 'lab' and path.parent == LAB_DATABASE.parent.resolve():
        raise ValueError('产线运行时禁止使用 Lab 数据目录')
    return path


def claim_database(database, profile):
    """Persist directory ownership before opening evidence, including across ports.

    All managed datasets/assets are siblings of the DB, so isolation binds the
    directory too. Atomic link publication prevents concurrent Lab/Edge claims
    from accepting the same unowned workspace. No evidence is migrated/rewritten.
    """
    path = resolve_database(database, profile)
    domain = 'lab' if profile == 'lab' else 'runtime'
    marker = path.parent / '.spark-profile.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_nlink > 1:
        raise ValueError('运行数据库禁止硬链接，无法保证 Edge/Lab 隔离')
    if not marker.exists():
        if domain == 'lab' and any(path.parent.iterdir()):
            raise ValueError('Lab 拒绝未标记的既有数据库或非空目录；请使用新目录显式导入数据')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                json.dump({'format': 'spark-profile-directory-v1', 'domain': domain}, handle)
                handle.flush(); os.fsync(handle.fileno())
            temporary.chmod(0o600)
            try: os.link(temporary, marker)
            except FileExistsError: pass
        finally:
            if temporary: temporary.unlink(missing_ok=True)
    try:
        record = json.loads(marker.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise ValueError('运行目录 profile 标记不可读，拒绝启动') from exc
    if record != {'format': 'spark-profile-directory-v1', 'domain': domain}:
        raise ValueError('Edge/Workstation 与 Lab 禁止共用数据库或数据目录')
    return path


PRODUCTION_ADDITIVE_MODULES = frozenset(
    {
        'hard_cases',
        'fault_cases',
        'vision_adaptation',
        'rca_tools',
        'shift_briefing',
        'compliance_audit',
        'regimes',
        'inspection_stream',
        'forecasting',
    }
)
LAB_ONLY_ADDITIVE_MODULES = frozenset({'forecast_backtests'})


def route_available(profile, module, method, path):
    if module in LAB_ONLY_ADDITIVE_MODULES:
        return False
    if module in PRODUCTION_ADDITIVE_MODULES:
        return profile in ('workstation', 'edge')
    if profile == 'workstation':
        return module != 'lab_replay'
    if profile == 'edge':
        return module not in ('datasets_eval', 'lab_replay')
    # Offline Lab has no capture, baseline mutation, model runtime or controls.
    if module in ('datasets_eval', 'lab_replay'):
        return True
    if module == 'monitoring':
        return path in ('/api/health', '/api/runtime/shutdown', '/api/state', '/api/images/{kind}')
    if module == 'baseline':
        return method == 'GET'
    if module == 'acquisition':
        return (path.startswith(('/api/datasets', '/api/inspection-results'))
                or method == 'GET' and path.startswith('/api/acquisition/batches'))
    if module == 'review':
        return method == 'GET'
    if module == 'maintenance':
        return path in ('/api/diagnostics', '/api/local/paths')
    return False


def capabilities(profile, role, inventory):
    """Browser grants only; controller-token operations are never browser actions."""
    result = {}
    for module, route in inventory:
        group = result.setdefault(module, {})
        for method in sorted(route.methods):
            allowed = (route.path != '/api/runtime/shutdown'
                       and role in ('viewer', 'operator', 'admin')
                       and route_available(profile, module, method, route.path)
                       and permitted(role, method, re.sub(r'\{[^}]+\}', '1', route.path)))
            group[route.name] = bool(allowed)
            if route.path == '/api/capture':
                group.update({action: bool(allowed) for action in ('sample', 'start', 'pause', 'bookmark')})
            elif route.path == '/api/model/{action}':
                group.update({action: bool(allowed) for action in
                              ('check', 'start', 'stop', 'restart', 'prepare', 'validate', 'switch', 'rollback')})
    return result


def lab_route_available(module, method, path):
    if module in LAB_ONLY_ADDITIVE_MODULES:
        return True
    if module in PRODUCTION_ADDITIVE_MODULES:
        return False
    if module == 'monitoring':
        return path in ('/api/state', '/api/images/{kind}')
    if module == 'maintenance':
        return path == '/api/local/paths'
    return route_available('lab', module, method, path)


def access_metadata(request, role):
    profile = getattr(request.app.state, 'profile', 'fleet')
    inventory = getattr(request.app.state, 'capability_routes', ())
    is_lab = request.url.path.startswith('/api/lab/')
    grants = capabilities('lab' if is_lab else profile, role, inventory)
    if is_lab:
        for module, route in inventory:
            for method in route.methods:
                grants[module][route.name] = bool(role == 'admin' and
                    lab_route_available(module, method, route.path))
        grants['monitoring'].update({action: role == 'admin' for action in ('start', 'pause', 'sample')})
    grants['lab'] = role == 'admin'
    return {'profile': 'lab' if is_lab else profile, 'capabilities': grants}
