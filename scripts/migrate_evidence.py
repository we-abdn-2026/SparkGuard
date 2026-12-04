"""Explicit offline copy-based migration of historical inline evidence images."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.evidence_migration import migrate_evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Stopped legacy evidence SQLite database path')
    parser.add_argument('--destination', type=Path, required=True, help='Exclusive new destination SQLite database path')
    args = parser.parse_args(argv)
    report = migrate_evidence(args.source, args.destination)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
