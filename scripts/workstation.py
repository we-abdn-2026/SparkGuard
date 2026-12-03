"""Cross-platform lifecycle entry for a managed local workstation."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.api.profiles import PROFILES, default_port, resolve_profile, resolve_database
from src.app_runtime import command_lock, start, status, stop, supervise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'status', 'stop', 'restart', 'supervise'])
    parser.add_argument('--port', type=int)
    parser.add_argument('--profile', choices=PROFILES)
    parser.add_argument('--database', type=Path)
    parser.add_argument('--receipt', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--api-only', action='store_true')
    parser.add_argument('--mode', choices=['local', 'edge', 'fleet'], default='local')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--origin')
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--station-id', default='local')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--fleet-db', type=Path)
    parser.add_argument('--accounts', type=Path)
    args = parser.parse_args()
    profile = resolve_profile(args.profile or os.environ.get('SPARK_PROFILE') or ('edge' if args.mode == 'edge' else 'workstation'))
    args.port = args.port if args.port is not None else default_port(profile)
    if args.mode == 'fleet' and profile != 'workstation': parser.error('Fleet 使用独立应用，不接受 Edge/Lab profile')
    if not 1 <= args.port <= 65535: parser.error('port must be 1..65535')
    receipt = args.receipt or ROOT/'runtime'/f'workstation-{args.port}.json'
    remote_config = None
    if args.mode != 'local' and args.action in ('start', 'restart'):
        if not args.origin or not args.token_file: parser.error('远程运行需要 --origin 和 --token-file')
        if args.mode == 'fleet' and not args.config: parser.error('集中入口需要 --config')
        from src.remote_access import RemoteAccess
        RemoteAccess(args.token_file.read_text().strip(), args.origin, args.station_id if args.mode == 'edge' else None)
        remote_config = {'mode': args.mode, 'host': args.host, 'origin': args.origin,
                         'token_file': str(args.token_file.resolve()), 'station_id': args.station_id if args.mode == 'edge' else None,
                         **{name: str(getattr(args, name).resolve()) if getattr(args, name) else None
                            for name in ('config', 'fleet_db', 'accounts')}}
    try:
        if args.action == 'supervise':
            if not args.receipt: parser.error('supervise requires an explicit receipt')
            supervise(receipt); return 0
        if args.action == 'status': result = status(receipt, args.port)
        else:
            with command_lock(receipt.with_suffix('.lock')):
                current = status(receipt, args.port)
                same_profile = current.get('profile', 'workstation') == profile
                database = (resolve_database(args.database or (current.get('database') if same_profile else None), profile)
                            if args.action != 'stop' else None)
                if args.action == 'restart':
                    if current.get('managed') and not same_profile:
                        raise ValueError('不同 profile 必须先显式停止原服务，不能通过 restart 切换')
                    stop(receipt, args.port)
                result = stop(receipt, args.port) if args.action == 'stop' else start(receipt, args.port, database, api_only=args.api_only, remote_config=remote_config, profile=profile)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] in ('running', 'offline') else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr); return 1


if __name__ == '__main__': raise SystemExit(main())
