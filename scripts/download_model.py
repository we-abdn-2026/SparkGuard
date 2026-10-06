"""Download pinned official GGUF weights and verify the published digest."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parent.parent


def verify(path: Path, manifest: dict) -> bool:
    if not path.is_file() or path.stat().st_size != manifest["size"]:
        return False
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return digest == manifest["sha256"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--size", choices=["1.7b", "4b"], default="1.7b")
    args = parser.parse_args()
    manifest_path = ROOT / "models" / ("manifest-4b.json" if args.size == "4b" else "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    target = ROOT / "models" / manifest["file"]
    if verify(target, manifest):
        manifest["verified"] = True
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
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
    if not verify(part, manifest):
        raise RuntimeError("Downloaded weights failed size/SHA-256 verification")
    part.replace(target)
    manifest["verified"] = True
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("Download verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
