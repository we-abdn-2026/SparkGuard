"""CLI entry point with reliable subprocess exit codes."""

import argparse
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args()
    if args.test:
        command = [sys.executable, "-X", "utf8", "-m", "pytest", "tests", "-q"]
    elif args.demo:
        command = [sys.executable, "-X", "utf8", "scripts/benchmark.py"]
    else:
        port = args.port
        while port < 65535:
            with socket.socket() as listener:
                try:
                    listener.bind(("127.0.0.1", port))
                    break
                except OSError:
                    port += 1
        if port >= 65535:
            raise RuntimeError("No available local port")
        print(f"Spark Guard: http://127.0.0.1:{port}", flush=True)
        command = [sys.executable, "-m", "streamlit", "run", "src/ui/app.py",
                   f"--server.port={port}", "--server.address=127.0.0.1", "--server.headless=true"]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
