"""Download pinned official GGUF weights and verify the published digest."""

import argparse
import json
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from src.llm.deployment import verify_weight


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--size", choices=["1.7b", "4b"], default="1.7b")
    args = parser.parse_args()
    manifest_path = ROOT / "models" / ("manifest-4b.json" if args.size == "4b" else "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    target = ROOT / "models" / manifest["file"]
    if verify_weight(target, manifest):
        print("Verified official Spark-X2.5 weights:", manifest["sha256"])
        return 0
    if args.verify_only:
        print("Missing or unverified weights; deployment is incomplete.", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".gguf.part")
    params = {"Revision": manifest["revision"], "FilePath": Path(manifest["file"]).name}
    url = "https://www.modelscope.cn/api/v1/models/" + manifest["repository"] + "/repo"
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        with client.stream("GET", url, params=params) as response:
            response.raise_for_status()
            with part.open("wb") as stream:
                size, last = 0, 0.0
                for chunk in response.iter_bytes(4 * 1024 * 1024):
                    stream.write(chunk)
                    size += len(chunk)
                    if time.monotonic() - last > 3:
                        print(f"{size / manifest['size']:.1%}", flush=True)
                        last = time.monotonic()
    if not verify_weight(part, manifest):
        raise RuntimeError("Downloaded weights failed size/SHA-256 verification")
    part.replace(target)
    print("Download verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
