"""Offline or online gateway snapshots; restoration is always an inactive new copy."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.fleet_backup import backup_fleet, restore_fleet


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='action',required=True)
    backup=sub.add_parser('backup'); backup.add_argument('--fleet-db',type=Path,required=True)
    backup.add_argument('--accounts',type=Path); backup.add_argument('--destination',type=Path,required=True)
    restore=sub.add_parser('restore'); restore.add_argument('--source',type=Path,required=True); restore.add_argument('--destination',type=Path,required=True)
    a=p.parse_args()
    try:
        result=backup_fleet(a.fleet_db,a.accounts,a.destination) if a.action=='backup' else restore_fleet(a.source,a.destination)
        print(json.dumps(result,ensure_ascii=False,indent=2)); return 0
    except (OSError, ValueError, RuntimeError):
        print('运维文件无法核验或目标已存在；原数据未覆盖，请检查目录、文件版本与权限。',file=sys.stderr); return 1


if __name__=='__main__': raise SystemExit(main())
