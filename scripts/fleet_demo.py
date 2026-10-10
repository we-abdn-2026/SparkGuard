"""Prepare and manage an isolated native two-station fleet demonstration."""
import argparse
import getpass
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.fleet_demo import operate, prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'start', 'status', 'stop', 'restart'])
    parser.add_argument('--directory', type=Path, default=ROOT / 'runtime/fleet-demo')
    parser.add_argument('--password-file', type=Path)
    parser.add_argument('--ports', type=int, nargs=3, default=(8506, 8507, 8505), metavar=('EDGE_A', 'EDGE_B', 'GATEWAY'))
    args = parser.parse_args()
    try:
        if args.action == 'prepare':
            password = args.password_file.read_text().rstrip('\r\n') if args.password_file else getpass.getpass('演示管理员密码（至少 12 字符）：')
            result = prepare(args.directory, password, args.ports)
        else:
            if args.password_file: parser.error('--password-file 只用于首次 prepare')
            result = operate(args.directory, args.action)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f'演示操作失败：{exc}', file=sys.stderr); return 1


if __name__ == '__main__': raise SystemExit(main())
