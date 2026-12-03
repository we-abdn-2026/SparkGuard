"""Versioned identities of executed replay algorithms, separate from orchestration.

v1 is an already persisted identity, never recomputed or assigned to new runs.
v2 hashes real execution sources (including this protocol), not a declaration
facade. Dataset pixels/results and effective numeric configuration are bound by
the replay config; visual inference is not run during dataset replay.
"""

import hashlib
from pathlib import Path
import re

from src.datasets import digest

ROOT = Path(__file__).resolve().parents[2]
LEGACY_MEASUREMENT_SOURCE_SHA256 = "5db572483a56e393f5e8116475d1797fb68e8b163f6e1b72588b772651cfe63c"
MEASUREMENT_VERSION = 2
MEASUREMENT_CONTRACT = "dataset-replay-measurement-v2"
EXECUTION_FILES = (
    "src/datasets.py", "src/config.py", "src/inspection/quality_gate.py",
    "src/inspection/results.py",
    "src/monitoring/__init__.py", "src/monitoring/alert_tracker.py",
    "src/monitoring/consistency_tracker.py", "src/monitoring/drift_detector.py",
    "src/monitoring/image_analyzer.py", "src/monitoring/measurement.py",
    "src/monitoring/measurement_identity.py", "src/monitoring/measurement_v1.py",
)
ORCHESTRATION_FILES = ("src/api/service.py", "src/pipeline.py", "src/inspection/runtime.py")


def measurement_files(root: Path = ROOT) -> tuple[str, ...]:
    return tuple(sorted(set(EXECUTION_FILES) | {
        p.relative_to(root).as_posix() for p in (root / "src/monitoring").glob("*.py")
    }))


def source_hashes(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    # Missing sources fail closed, including in an incomplete source distribution.
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}


def measurement_identity(root: Path = ROOT) -> dict:
    files = source_hashes(root, measurement_files(root))
    return {"measurement_version": MEASUREMENT_VERSION, "contract": MEASUREMENT_CONTRACT,
            "source_files": files, "measurement_source_sha256": digest(files)}


def orchestration_provenance(root: Path = ROOT) -> dict:
    files = source_hashes(root, ORCHESTRATION_FILES)
    return {"source_files": files, "source_sha256": digest(files),
            "scope": "orchestration audit only; excluded from measurement comparability"}


def is_legacy_measurement(config: dict) -> bool:
    version = config.get("measurement_version", 1)
    return type(version) is int and version == 1 and "measurement_identity" not in config


def identity_errors(config: dict) -> list[str]:
    """Validate frozen identity integrity without relabeling it as today's code.

    Equality of two valid frozen identities establishes software comparability;
    it is not an authenticity signature. Never re-hash files into an old export.
    """
    version = config.get("measurement_version", 1)
    if type(version) is not int or version != MEASUREMENT_VERSION:
        return ["测量身份版本未知或不完整"]
    identity = config.get("measurement_identity")
    if not isinstance(identity, dict) or set(identity) != {
            "measurement_version", "contract", "source_files", "measurement_source_sha256"}:
        return ["缺少或无效的测量身份 measurement_identity"]
    if (type(identity["measurement_version"]) is not int
            or identity["measurement_version"] != version or identity["contract"] != MEASUREMENT_CONTRACT):
        return ["测量身份版本或算法契约不一致"]
    files = identity["source_files"]
    # Validate the versioned minimum, not today's glob: a future added module
    # must not invalidate two identical historical manifests. New runs hash all
    # monitoring sources; extra entries must belong to that execution namespace.
    if (not isinstance(files, dict) or not set(EXECUTION_FILES) <= set(files)
            or any(name not in EXECUTION_FILES and not re.fullmatch(r"src/monitoring/[A-Za-z_][A-Za-z_0-9]*\.py", name)
                   for name in files)
            or any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                   for value in files.values())):
        return ["测量身份执行源码清单缺失或摘要无效"]
    if identity["measurement_source_sha256"] != digest(files) or config.get(
            "measurement_source_sha256") != identity["measurement_source_sha256"]:
        return ["测量身份源码摘要不匹配，证据可能已被篡改"]
    return []
