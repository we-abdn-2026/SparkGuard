"""Run selected browser suites on separate synthetic workstations and databases."""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.app_runtime import start, stop
from ui_browser import BROWSERS

SUITES = {
    'workflow': 'test_ui.py',
    'acquisition': 'test_acquisition_ui.py',
    'datasets': 'test_dataset_ui.py',
    'composition': 'test_composition_ui.py',
    'evaluation': 'test_evaluation_ui.py',
    'inspection': 'test_inspection_ui.py',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=BROWSERS, default='chrome')
    parser.add_argument('--suite', choices=SUITES, action='append')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    records = []
    for name in args.suite or SUITES:
        with tempfile.TemporaryDirectory(prefix='spark-browser-suite-') as temporary:
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            receipt = Path(temporary) / 'controller.json'
            began = time.monotonic()
            try:
                app = start(receipt, port, Path(temporary) / 'evidence.db')
                print(f'Running {name} on an isolated synthetic workstation', flush=True)
                result = subprocess.run([
                    sys.executable, str(ROOT / 'scripts' / SUITES[name]),
                    '--url', app['url'], '--channel', args.browser, '--output', str(args.output.resolve() / name),
                ], cwd=ROOT)
                records.append({'suite': name, 'exit_code': result.returncode,
                                'seconds': round(time.monotonic() - began, 2)})
            finally:
                stop(receipt, port)
            (args.output / 'suites.json').write_text(json.dumps({
                'scope': 'Separate synthetic databases; no camera or model inference.',
                'suites': records,
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            if result.returncode:
                return result.returncode
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
