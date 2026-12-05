"""Immutable sealed forecast backtest report storage under Lab-private `forecast-reports/`."""

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

REPORT_ID_RE = re.compile(r"^[a-f0-9]{64}$")


def _canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def compute_report_sha256(report_without_self_digest: dict[str, Any]) -> str:
    body = {k: v for k, v in report_without_self_digest.items() if k != "report_sha256"}
    return hashlib.sha256(_canonical_json_bytes(body)).hexdigest()


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class ForecastReportStore:
    """Stores and verifies immutable sealed rolling-origin backtest reports without re-signing."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def _report_dir(self, report_id: str) -> Path:
        if not REPORT_ID_RE.fullmatch(report_id):
            raise ValueError("回测报告编号格式无效")
        return self.root / report_id

    def save_sealed(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.root.exists() and self.root.is_symlink():
            raise ValueError("回测报告目录不允许为符号链接")
        self.root.mkdir(parents=True, exist_ok=True)
        body = {k: v for k, v in payload.items() if k != "report_sha256"}
        report_sha256 = compute_report_sha256(body)
        record = {**body, "report_sha256": report_sha256}

        target_dir = self.root / report_sha256
        target_file = target_dir / "report.json"
        if target_file.is_file():
            return self.load(report_sha256)

        target_dir.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target_dir,
                prefix=".tmp-report-",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target_file)
            tmp_path = None
            _fsync_dir(target_dir)
            _fsync_dir(self.root)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        return record

    def load(self, report_id: str) -> dict[str, Any]:
        target_dir = self._report_dir(report_id)
        if target_dir.is_symlink() or not target_dir.is_dir():
            raise ValueError(f"回测报告不存在：{report_id}")
        target_file = target_dir / "report.json"
        if target_file.is_symlink() or not target_file.is_file():
            raise ValueError(f"回测报告文件缺失：{report_id}")

        def _reject_nan(val: str) -> Any:
            raise ValueError(f"回测报告包含非法数值常量：{val}")

        raw = json.loads(target_file.read_text(encoding="utf-8"), parse_constant=_reject_nan)
        if not isinstance(raw, dict):
            raise ValueError("回测报告格式损坏")
        saved_sha = raw.get("report_sha256")
        if saved_sha != report_id:
            raise ValueError("回测报告目录与封存摘要不一致")
        computed = compute_report_sha256(raw)
        if computed != saved_sha:
            raise ValueError("回测报告字节已被篡改，摘要核验失败")
        return raw
