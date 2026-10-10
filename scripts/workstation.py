"""Cross-platform lifecycle entry for a managed local workstation."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.app_runtime import command_lock, start, status, stop, supervise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'status', 'stop', 'restart', 'supervise'])
    parser.add_argument('--port', type=int, default=8501)
    parser.add_argument('--database', type=Path)
    parser.add_argument('--receipt', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--api-only', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535: parser.error('port must be 1..65535')
    receipt = args.receipt or ROOT/'runtime'/f'workstation-{args.port}.json'
    try:
        if args.action == 'supervise':
            if not args.receipt: parser.error('supervise requires an explicit receipt')
            supervise(receipt); return 0
        if args.action == 'status': result = status(receipt, args.port)
        else:
            with command_lock(receipt.with_suffix('.lock')):
                current = status(receipt, args.port)
                database = args.database or Path(current.get('database') or os.environ.get('SPARK_DATABASE', ROOT/'data/db/drift_monitor.db'))
                if args.action == 'restart': stop(receipt, args.port)
                result = stop(receipt, args.port) if args.action == 'stop' else start(receipt, args.port, database, api_only=args.api_only)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] in ('running', 'offline') else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr); return 1


if __name__ == '__main__': raise SystemExit(main())
