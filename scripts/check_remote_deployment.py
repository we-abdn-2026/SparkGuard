"""Read-only deployment preflight; never creates accounts, inventory or processes."""
import argparse
import json
from pathlib import Path
import socket
import sqlite3
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.fleet import FleetConfig
from src.remote_access import RemoteAccess
from src.fleet_registry import StationDraft


def check(mode, port, origin, token_file, station_id='local', config=None, accounts=None, fleet_db=None):
    checks = []
    def item(name, work):
        try: work(); checks.append({'name': name, 'status': 'ready'})
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            checks.append({'name': name, 'status': 'failed'})
    def listen():
        if not 1024 <= port <= 65535: raise ValueError('port')
        with socket.socket() as probe: probe.bind(('127.0.0.1', port))
    item('监听端口可用', listen)
    item('前端已构建', lambda: (ROOT/'frontend/dist/index.html').read_bytes())
    def credentials():
        RemoteAccess(token_file.read_text().strip(), origin, station_id if mode=='edge' else None)
        if mode=='edge': StationDraft(id=station_id, name='preflight', endpoint=origin)
    item('来源与认证配置有效', credentials)
    if mode == 'fleet':
        def inventory():
            model = FleetConfig.model_validate_json(config.read_text())
            if fleet_db and fleet_db.exists():
                with sqlite3.connect(fleet_db.resolve().as_uri()+'?mode=ro', uri=True) as db:
                    rows = db.execute('SELECT id,name,endpoint,key,enabled,revision FROM inventory').fetchall()
                    for row in rows: StationDraft(**dict(zip(('id','name','endpoint','key','enabled','revision'), row)))
            else:
                for edge in model.stations:
                    path = Path(edge.token_file)
                    if not path.is_absolute(): path = config.parent/path
                    StationDraft(id=edge.id,name=edge.name,endpoint=edge.endpoint,key=path.read_text().strip())
        item('工位配置与凭据可读取', inventory)
    if accounts:
        def account_check():
            with sqlite3.connect(accounts.resolve().as_uri()+'?mode=ro', uri=True) as db:
                if not db.execute("SELECT 1 FROM users WHERE role='admin' AND enabled=1").fetchone():
                    raise ValueError('admin required')
        item('个人账号库存在启用管理员', account_check)
    return {'ready': all(row['status']=='ready' for row in checks), 'checks': checks,
            'warnings': ([] if accounts else ['尚未配置个人账号，仅限受控密钥演示']) +
                        ([] if urlsplit(origin).scheme=='https' else ['HTTP 仅用于受控本机或内网；公网部署需 TLS']),
            'boundary': '只检查本机配置，不证明远端连接、DNS、TLS 或模型可用。'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['edge','fleet']); p.add_argument('--port',type=int,required=True)
    p.add_argument('--origin',required=True); p.add_argument('--token-file',type=Path,required=True)
    p.add_argument('--station-id',default='local'); p.add_argument('--config',type=Path)
    p.add_argument('--accounts',type=Path); p.add_argument('--fleet-db',type=Path)
    a=p.parse_args()
    if a.mode=='fleet' and not a.config: p.error('fleet 需要 --config')
    result=check(**vars(a)); print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result['ready'] else 1


if __name__=='__main__': raise SystemExit(main())
