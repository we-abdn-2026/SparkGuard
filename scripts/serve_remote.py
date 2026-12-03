"""Run an authenticated edge workstation or a configured central fleet gateway."""

import argparse
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.api.profiles import PROFILES, default_port, resolve_profile
from src.remote_access import RemoteAccess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['edge', 'fleet'])
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int)
    parser.add_argument('--profile', choices=PROFILES)
    parser.add_argument('--origin', required=True)
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--station-id', default='local')
    parser.add_argument('--database', type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--fleet-db', type=Path)
    parser.add_argument('--accounts', type=Path)
    args = parser.parse_args()
    profile = resolve_profile(args.profile or os.environ.get('SPARK_PROFILE') or ('edge' if args.mode == 'edge' else 'workstation'))
    if args.mode == 'fleet' and profile != 'workstation': parser.error('Fleet 使用独立应用，不接受 Edge/Lab profile')
    args.port = args.port if args.port is not None else default_port(profile)
    if not 1 <= args.port <= 65535:
        parser.error('端口必须在 1–65535 范围内')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,47}', args.station_id):
        parser.error('工位 ID 使用小写字母、数字和连字符')
    if args.mode == 'edge' and args.config:
        parser.error('边缘模式不接受集中入口配置')
    if args.mode == 'fleet' and (not args.config or args.database):
        parser.error('集中入口需要 --config，不使用共享数据库')
    access = RemoteAccess(args.token_file.read_text().strip(), args.origin,
                          args.station_id if args.mode == 'edge' else None, args.accounts)
    if args.mode == 'edge':
        from src.api.app import create_app
        app = create_app(args.database, remote=access, profile=profile)
    else:
        from src.fleet import create_fleet
        app = create_fleet(args.config, access, registry_path=args.fleet_db)
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, workers=1)


if __name__ == '__main__':
    main()
