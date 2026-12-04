"""Production multi-regime / recipe registry, immutable reference bundles and 4-stage activation."""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Annotated, Any, Literal, Union

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.acquisition import write_json
from src.datasets import digest
from src.dataset_checks import batch_key
from src.evidence_attachments import _fsync_directory, _is_link, verify_png_bytes
from src.frame_evidence import encode_png_bytes
from src.inspection.catalog import checked_visual_asset
from src.inspection.quality_gate import quality_reasons
from src.inspection.results import detection_record
from src.monitoring import DetectionRecord
from src.monitoring.image_analyzer import ImageQualityAnalyzer
from src.monitoring.measurement import (
    baseline_sample,
    detector_for,
    grayscale,
    reference_detection,
    reject_baseline,
)
from src.monitoring.measurement_identity import measurement_identity
from src.sqlite_store import connect

if TYPE_CHECKING:
    from src.api.service import Workstation
    from src.api.transitions import TransitionToken

MAX_REGIMES = 100
MAX_VERSIONS_PER_REGIME = 100
MIN_REFERENCE_IMAGES = 10
MAX_REFERENCE_IMAGES = 100
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
STATS_ATOL = 1e-9
PREFERENCE_KEY_REGIME = "regime_selection"
VALIDATION_SCOPE = "reference_quality_and_binding_integrity_only_not_field_acceptance"
NORMALIZATION_SPEC = "640x480 BGR; INTER_AREA; PNG"


class RegimeNotFoundError(LookupError):
    """Raised when a regime ID or version ID does not exist."""


class RegimeMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    recipe_code: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)


class ExpectedObservationContext(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    baseline_generation: int = Field(ge=0, le=1_000_000, strict=True)
    context_epoch: int = Field(ge=0, le=1_000_000_000, strict=True)


class CurrentBaselineSource(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    kind: Literal["current_baseline"]


class PublishedDatasetSource(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    kind: Literal["published_dataset"]
    dataset_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    visual_model_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def _exclusive_detector_binding(self) -> "PublishedDatasetSource":
        if self.result_id is not None and self.visual_model_id is not None:
            raise ValueError("不能同时绑定外部结果包与本地视觉模型")
        return self


RegimeReferenceSource = Annotated[
    Union[CurrentBaselineSource, PublishedDatasetSource],
    Field(discriminator="kind"),
]


class CreateRegimeCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    regime_id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )
    metadata: RegimeMetadata
    reference_source: RegimeReferenceSource
    expected_context: ExpectedObservationContext | None = None

    @model_validator(mode="after")
    def _require_context_for_current(self) -> "CreateRegimeCommand":
        if self.reference_source.kind == "current_baseline" and self.expected_context is None:
            raise ValueError("使用当前标定参考集保存工况时必须提供 expected_context")
        return self


class CreateRegimeVersionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metadata: RegimeMetadata
    reference_source: RegimeReferenceSource
    expected_context: ExpectedObservationContext | None = None

    @model_validator(mode="after")
    def _require_context_for_current(self) -> "CreateRegimeVersionCommand":
        if self.reference_source.kind == "current_baseline" and self.expected_context is None:
            raise ValueError("使用当前标定参考集保存新版本时必须提供 expected_context")
        return self


class ActivateRegimeCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    version_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_context: ExpectedObservationContext
    note: str = Field(min_length=1, max_length=2000)


@dataclass
class PreparedRegimeActivation:
    regime_id: str
    version_id: str
    manifest: dict[str, Any]
    candidate_detector: Any
    reference_gray: np.ndarray
    decoded_images: list[np.ndarray]
    png_bytes: list[bytes]
    records: list[DetectionRecord]
    candidate_vision: Any | None
    reuse_existing_vision: bool
    inspection_source: dict[str, Any]


def regime_root_for(database_path: Path) -> Path:
    raw = Path(database_path)
    if _is_link(raw):
        raise ValueError(f"数据库路径不能是符号链接：{raw.name}")
    return raw.parent.resolve(strict=False) / f"{raw.name}-regimes"


def _serialize_detection_record(record: DetectionRecord) -> dict[str, Any]:
    return {
        "timestamp": float(record.timestamp),
        "detected": record.detected,
        "confidence": float(record.confidence) if record.confidence is not None else None,
        "is_ng": record.is_ng,
        "status": record.status,
        "metadata": json.loads(json.dumps(record.metadata or {}, ensure_ascii=False, allow_nan=False)),
    }


def _deserialize_detection_record(raw: dict[str, Any]) -> DetectionRecord:
    if not isinstance(raw, dict):
        raise ValueError("工况参考检测记录格式无效")
    status = raw.get("status")
    if status != "ok":
        raise ValueError("工况参考检测记录必须全部为 ok")
    ts = raw.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
        raise ValueError("工况参考检测记录时间戳无效")
    conf = raw.get("confidence")
    if conf is not None and (
        isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf)
    ):
        raise ValueError("工况参考检测记录置信度无效")
    detected = raw.get("detected")
    if detected is not None and not isinstance(detected, bool):
        raise ValueError("工况参考检测记录 detected 字段无效")
    is_ng = raw.get("is_ng")
    if is_ng is not None and not isinstance(is_ng, bool):
        raise ValueError("工况参考检测记录 is_ng 字段无效")
    metadata = raw.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("工况参考检测记录 metadata 字段无效")
    return DetectionRecord(
        timestamp=float(ts),
        detected=detected,
        confidence=float(conf) if conf is not None else None,
        is_ng=is_ng,
        metadata=deepcopy(metadata),
        status="ok",
    )


def _close_dicts(left: dict[str, Any], right: dict[str, Any], *, atol: float = STATS_ATOL) -> bool:
    if set(left.keys()) != set(right.keys()):
        return False
    for key, lval in left.items():
        rval = right[key]
        if lval is None or rval is None:
            if lval is not rval:
                return False
        elif isinstance(lval, bool) or isinstance(rval, bool):
            if lval is not rval:
                return False
        elif isinstance(lval, (int, float)) and isinstance(rval, (int, float)):
            if not (math.isfinite(lval) and math.isfinite(rval)):
                return False
            if abs(float(lval) - float(rval)) > atol:
                return False
        elif isinstance(lval, dict) and isinstance(rval, dict):
            if not _close_dicts(lval, rval, atol=atol):
                return False
        elif lval != rval:
            return False
    return True


def _build_visual_binding(station: "Workstation", model_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if station.vision_catalog is None:
        raise RuntimeError("当前运行档案不托管生产视觉资产目录")
    with station.vision_catalog.lock:
        asset = station.vision_catalog.assets.get(model_id)
        if asset is None:
            raise ValueError("绑定的视觉模型未在受管视觉资产目录登记，请先登记后再保存工况")
        asset_root = station.vision_catalog.asset_path(model_id)
        _, recipe = checked_visual_asset(asset_root, registry=station.vision_catalog.registry)
    if digest(recipe) != model_id:
        raise ValueError("受管视觉资产摘要校验不一致")
    binding = {
        "model_id": model_id,
        "recipe_sha256": model_id,
        "name": asset["name"],
        "method": recipe["method"],
        "method_sha256": recipe["method_sha256"],
        "mode": recipe["mode"],
        "decision_threshold": recipe.get("decision_threshold"),
        "roi_alignment": recipe.get("alignment") if "alignment" in recipe else recipe.get("roi"),
        "dependencies": {
            "python": platform.python_version(),
            "opencv": cv2.__version__,
            "numpy": np.__version__,
        },
    }
    return binding, recipe


def _deterministic_manifest_key(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in manifest.items()
        if k not in ("validated_at", "validated_by")
    }


class RegimeStore:
    """Manage production SQLite v4 regime metadata and `<db.name>-regimes/` bundles."""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.lock = threading.RLock()

    @property
    def root(self) -> Path:
        return regime_root_for(self.database_path)

    def version_dir(self, version_id: str) -> Path:
        if len(version_id) != 64 or any(c not in "0123456789abcdef" for c in version_id):
            raise ValueError("无效的工况版本标识")
        return self.root / version_id

    def recent_selection(self) -> dict[str, Any] | None:
        with connect(self.database_path) as db:
            row = db.execute(
                "SELECT schema_version, payload FROM workstation_preferences WHERE key=?",
                (PREFERENCE_KEY_REGIME,),
            ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(row[1])
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None

    def _visual_binding_status(
        self, station: "Workstation", visual_binding: dict[str, Any] | None
    ) -> dict[str, Any]:
        if visual_binding is None:
            return {"bound": False, "status": "not_required", "model_id": None, "detail": ""}
        model_id = visual_binding.get("model_id")
        if station.vision_catalog is None or not isinstance(model_id, str):
            return {
                "bound": True,
                "status": "unavailable",
                "model_id": model_id,
                "detail": "当前工作区未启用生产视觉资产目录",
            }
        try:
            current_binding, _ = _build_visual_binding(station, model_id)
        except (ValueError, RuntimeError, OSError) as exc:
            return {
                "bound": True,
                "status": "asset_missing",
                "model_id": model_id,
                "detail": str(exc),
            }
        comparable_saved = {k: v for k, v in visual_binding.items() if k != "dependencies"}
        comparable_now = {k: v for k, v in current_binding.items() if k != "dependencies"}
        if comparable_saved != comparable_now:
            return {
                "bound": True,
                "status": "binding_mismatch",
                "model_id": model_id,
                "detail": "受管视觉资产的方法、模式或阈值与工况绑定不一致",
            }
        return {"bound": True, "status": "ready", "model_id": model_id, "detail": ""}

    def _quick_bundle_status(
        self, version_id: str, manifest_sha256: str, bundle_sha256: str, manifest: dict[str, Any]
    ) -> tuple[str, str]:
        vdir = self.version_dir(version_id)
        if _is_link(self.root) or _is_link(vdir):
            return "corrupted", "工况参考包目录包含符号链接"
        manifest_path = vdir / "manifest.json"
        bundle_path = vdir / "bundle.json"
        refs_dir = vdir / "references"
        if not vdir.is_dir() or not manifest_path.is_file() or not bundle_path.is_file() or not refs_dir.is_dir():
            return "assets_missing", "外部参考图像包缺失（单文件 SQLite 快照不包含工况参考图）"
        if _is_link(manifest_path) or _is_link(bundle_path) or _is_link(refs_dir):
            return "corrupted", "工况参考包文件包含符号链接"
        try:
            disk_manifest = json.loads(manifest_path.read_bytes())
            receipt = json.loads(bundle_path.read_bytes())
        except (OSError, ValueError):
            return "corrupted", "工况参考包清单或回执不可读"
        if (
            digest(disk_manifest) != manifest_sha256
            or manifest_sha256 != version_id
            or receipt.get("bundle_sha256") != bundle_sha256
            or receipt.get("manifest_sha256") != manifest_sha256
        ):
            return "corrupted", "工况参考包摘要不匹配"
        for item in manifest.get("reference_images", ()):
            rel = item.get("file", "")
            img_path = vdir / rel
            if _is_link(img_path) or not img_path.is_file():
                return "assets_missing", f"参考图像缺失：{rel}"
            try:
                if img_path.stat().st_size != item.get("bytes"):
                    return "corrupted", f"参考图像长度异常：{rel}"
            except OSError:
                return "corrupted", f"无法访问参考图像：{rel}"
        return "ready", ""

    def verify_bundle(
        self,
        station: "Workstation | None",
        version_id: str,
        manifest_json: str,
        manifest_sha256: str,
        bundle_sha256: str,
        *,
        settings: dict[str, Any],
        check_visual_catalog: bool = True,
        enforce_live_settings: bool = True,
    ) -> tuple[dict[str, Any], list[bytes], list[np.ndarray], list[DetectionRecord], Any, np.ndarray]:
        """Full cryptographic, quality-gate, frozen-statistics and binding verification."""
        if _is_link(self.root):
            raise ValueError("工况目录不能是符号链接")
        vdir = self.version_dir(version_id)
        if _is_link(vdir):
            raise ValueError("工况版本目录不能是符号链接")
        manifest_path = vdir / "manifest.json"
        bundle_path = vdir / "bundle.json"
        refs_dir = vdir / "references"
        if not vdir.is_dir() or not manifest_path.is_file() or not bundle_path.is_file() or not refs_dir.is_dir():
            raise RuntimeError("assets_missing: 该工况版本缺少外部参考图像包，无法激活")
        if _is_link(manifest_path) or _is_link(bundle_path) or _is_link(refs_dir):
            raise ValueError("工况参考包包含符号链接，拒绝加载")

        db_manifest = json.loads(manifest_json)
        disk_manifest = json.loads(manifest_path.read_bytes())
        receipt = json.loads(bundle_path.read_bytes())
        if db_manifest != disk_manifest:
            raise ValueError("数据库登记的工况清单与磁盘文件不一致")
        computed_manifest_sha = digest(db_manifest)
        if computed_manifest_sha != manifest_sha256 or manifest_sha256 != version_id:
            raise ValueError("工况版本清单摘要不匹配")

        ref_entries = db_manifest.get("reference_images")
        raw_records = db_manifest.get("reference_detection_records")
        if (
            not isinstance(ref_entries, list)
            or not isinstance(raw_records, list)
            or not (MIN_REFERENCE_IMAGES <= len(ref_entries) <= MAX_REFERENCE_IMAGES)
            or len(ref_entries) != len(raw_records)
        ):
            raise ValueError("工况参考样本数量越界或与检测记录数量不一致")

        computed_bundle_sha = digest(
            {"manifest_sha256": manifest_sha256, "files": ref_entries}
        )
        if (
            computed_bundle_sha != bundle_sha256
            or receipt.get("bundle_sha256") != bundle_sha256
            or receipt.get("manifest_sha256") != manifest_sha256
        ):
            raise ValueError("工况参考包完整回执摘要不匹配")

        if db_manifest.get("measurement_identity") != measurement_identity():
            raise ValueError("工况测量身份版本与当前冻结测量算法不兼容")
        if db_manifest.get("normalization") != NORMALIZATION_SPEC:
            raise ValueError("工况图像归一化规格不兼容")

        sealed_eff = db_manifest.get("effective_monitoring_settings")
        if (
            not isinstance(sealed_eff, dict)
            or not isinstance(sealed_eff.get("window_size"), int)
            or sealed_eff["window_size"] < 1
            or not isinstance(sealed_eff.get("thresholds"), dict)
        ):
            raise ValueError("工况清单缺少有效的封存监测窗口或阈值配置")

        if enforce_live_settings:
            candidate = detector_for(settings)
            expected_settings = {
                "window_size": settings["monitoring"]["window_size"],
                "thresholds": candidate.thresholds,
            }
            if not _close_dicts(sealed_eff, expected_settings):
                raise ValueError("工况保存时的监测窗口或阈值配置与当前工位不一致")
        else:
            sealed_runtime_settings = {
                **settings,
                "monitoring": {
                    **settings.get("monitoring", {}),
                    "window_size": sealed_eff["window_size"],
                    "thresholds": deepcopy(sealed_eff["thresholds"]),
                },
            }
            candidate = detector_for(sealed_runtime_settings)

        png_list: list[bytes] = []
        decoded_images: list[np.ndarray] = []
        sample_metrics: list[dict[str, float]] = []
        rejected: list[dict[str, Any]] = []
        total_bytes = len(manifest_path.read_bytes()) + len(bundle_path.read_bytes())

        for expected_idx, entry in enumerate(ref_entries):
            expected_rel = f"references/{expected_idx:04d}.png"
            if (
                not isinstance(entry, dict)
                or entry.get("index") != expected_idx
                or entry.get("file") != expected_rel
            ):
                raise ValueError(f"工况参考图像索引异常：{expected_idx}")
            file_path = vdir / expected_rel
            if _is_link(file_path) or not file_path.is_file():
                raise RuntimeError(f"assets_missing: 参考图像缺失（{expected_rel}）")
            raw_bytes = file_path.read_bytes()
            total_bytes += len(raw_bytes)
            if total_bytes > MAX_BUNDLE_BYTES:
                raise ValueError("工况参考包总大小超出 256 MiB 上限")
            if len(raw_bytes) != entry.get("bytes"):
                raise ValueError(f"参考图像 #{expected_idx + 1} 字节数损坏")
            if hashlib.sha256(raw_bytes).hexdigest() != entry.get("sha256"):
                raise ValueError(f"参考图像 #{expected_idx + 1} SHA-256 摘要校验失败")
            verify_png_bytes(raw_bytes)
            frame = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_COLOR)
            if frame is None or frame.shape != (480, 640, 3):
                raise ValueError(f"参考图像 #{expected_idx + 1} 尺寸不符合 640x480 BGR")
            frame_checked, quality, reasons = baseline_sample(candidate, frame, decoded_images)
            if reasons:
                rejected.append({"index": expected_idx + 1, "reasons": reasons, "image_quality": quality})
            decoded_images.append(frame_checked)
            sample_metrics.append(quality)
            png_list.append(raw_bytes)

        reject_baseline(rejected, len(decoded_images))
        records = [_deserialize_detection_record(item) for item in raw_records]
        ref_gray = grayscale(decoded_images[0])

        source_id = db_manifest.get("inspection_source_identity") or {}
        if source_id.get("kind") == "reference_residual_demo":
            for idx, (img, rec) in enumerate(zip(decoded_images, records)):
                recomputed = reference_detection(img, ref_gray, rec.timestamp)
                if (
                    recomputed.status != "ok"
                    or recomputed.is_ng != rec.is_ng
                    or rec.confidence is None
                    or recomputed.confidence is None
                    or abs(recomputed.confidence - rec.confidence) > STATS_ATOL
                ):
                    raise ValueError(f"参考样本 #{idx + 1} 的代理检测记录与冻结算法不一致")

        candidate.set_baseline(decoded_images, records)
        recomputed_stats = {
            "image_quality": candidate.image_analyzer.baseline.to_dict(),
            "consistency": candidate.consistency_tracker.baseline.to_dict(),
            "frame_sha256": png_list[0] and hashlib.sha256(png_list[0]).hexdigest(),
        }
        saved_stats = db_manifest.get("baseline_statistics") or {}
        compared_saved = {
            "image_quality": saved_stats.get("image_quality", {}),
            "consistency": saved_stats.get("consistency", {}),
            "frame_sha256": saved_stats.get("frame_sha256"),
        }
        if not _close_dicts(compared_saved, recomputed_stats):
            raise ValueError("工况保存的基线统计与冻结算法重新构造结果不一致")
        saved_samples = saved_stats.get("quality_samples")
        if not isinstance(saved_samples, list) or len(saved_samples) != len(sample_metrics):
            raise ValueError("工况逐样本质量统计数量不匹配")
        if any(not _close_dicts(a, b) for a, b in zip(saved_samples, sample_metrics)):
            raise ValueError("工况逐样本质量统计与重算结果不一致")

        visual_binding = db_manifest.get("visual_binding")
        if source_id.get("kind") == "local_visual":
            if not isinstance(visual_binding, dict):
                raise ValueError("本地视觉工况缺少完整视觉配方绑定")
            if check_visual_catalog and station is not None:
                status = self._visual_binding_status(station, visual_binding)
                if status["status"] != "ready":
                    raise RuntimeError(f"视觉配方绑定不可用：{status['detail']}")
        elif visual_binding is not None:
            raise ValueError("非本地视觉工况不应包含本地视觉模型绑定")

        return db_manifest, png_list, decoded_images, records, candidate, ref_gray

    def _collect_reference_source(
        self,
        station: "Workstation",
        reference_source: CurrentBaselineSource | PublishedDatasetSource,
        expected_context: ExpectedObservationContext | None,
    ) -> tuple[
        list[bytes],
        list[DetectionRecord],
        dict[str, Any],
        dict[str, Any] | None,
        dict[str, Any],
        list[dict[str, Any]],
        dict[str, Any],
    ]:
        if reference_source.kind == "current_baseline":
            assert expected_context is not None
            with station.lock:
                if station.profile == "lab":
                    raise RuntimeError("Lab 不支持创建或修改生产工况")
                if station.running or station.replay is not None:
                    raise RuntimeError("请先暂停实时监测且切回非回放模式后再保存工况")
                m = station.monitor
                if (
                    m.session,
                    m.baseline_generation,
                    m.context_epoch,
                ) != (
                    expected_context.session,
                    expected_context.baseline_generation,
                    expected_context.context_epoch,
                ):
                    raise RuntimeError("工作站观测上下文已变化，请刷新基线状态后重新保存")
                if m.baseline is None or m.calibrated_reference is None:
                    raise RuntimeError(
                        "当前基线缺少完整标定参考图像集（历史基线事件仅有统计摘要），无法晋升为可切换工况"
                    )
                cal = m.calibrated_reference
                if cal.get("generation") != m.baseline_generation:
                    raise RuntimeError("当前标定参考集与活动基线代次不匹配")
                png_bytes = [bytes(item) for item in cal["png_bytes"]]
                records = deepcopy(cal["records"])
                inspection_source = deepcopy(cal["inspection_source"])
                source_mode = str(cal["source"])
                settings = deepcopy(m.settings)
                session = m.session
                generation = m.baseline_generation

            visual_binding = None
            if inspection_source.get("kind") == "local_visual":
                model_id = inspection_source.get("model_id")
                if not isinstance(model_id, str):
                    raise ValueError("当前实时视觉源缺少受管模型标识，请从受管视觉目录加载后再保存工况")
                visual_binding, _ = _build_visual_binding(station, model_id)
            elif inspection_source.get("kind") not in (
                "reference_residual_demo",
                "external_live_stream",
            ):
                raise ValueError("当前检测源不支持直接保存为生产实时工况")

            source_provenance = {
                "source_kind": "current_baseline",
                "capture_source": source_mode,
                "synthetic": source_mode == "synthetic",
                "session": session,
                "baseline_generation": generation,
            }
            root_lineages = [
                {
                    "kind": "calibrated_baseline",
                    "source_id": f"{session}:B{generation}",
                    "sample_id": f"{idx:04d}",
                    "batch_key": f"calibration:{session}:B{generation}",
                }
                for idx in range(len(png_bytes))
            ]
            return (
                png_bytes,
                records,
                inspection_source,
                visual_binding,
                source_provenance,
                root_lineages,
                settings,
            )

        # Published dataset baseline partition
        with station.lock:
            if station.profile == "lab":
                raise RuntimeError("Lab 不支持创建或修改生产工况")
            settings = deepcopy(station.monitor.settings)
            if expected_context is not None and (
                station.monitor.session,
                station.monitor.baseline_generation,
                station.monitor.context_epoch,
            ) != (
                expected_context.session,
                expected_context.baseline_generation,
                expected_context.context_epoch,
            ):
                raise RuntimeError("工作站观测上下文已变化，请刷新后重试")

        manifest = station.datasets.load(reference_source.dataset_id)
        references = [s for s in manifest["samples"] if s["split"] == "baseline"]
        if not (MIN_REFERENCE_IMAGES <= len(references) <= MAX_REFERENCE_IMAGES):
            raise ValueError("数据集 baseline 分区样本数必须为 10–100")

        png_bytes = []
        decoded_frames = []
        root_lineages = []
        for sample in references:
            frame = station.datasets.image(reference_source.dataset_id, sample)
            raw_path = station.datasets.directory(reference_source.dataset_id) / sample["asset"]
            raw = raw_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != sample["sha256"]:
                raise RuntimeError("数据集参考图像摘要在读取期间变化")
            verify_png_bytes(raw)
            png_bytes.append(raw)
            decoded_frames.append(frame)
            root_lineages.append(
                deepcopy(sample["lineage"])
                if isinstance(sample.get("lineage"), dict) and sample.get("lineage")
                else {
                    "kind": "dataset",
                    "source_id": reference_source.dataset_id,
                    "sample_id": sample["id"],
                    "batch_key": batch_key(sample),
                }
            )

        visual_binding = None
        if reference_source.result_id is not None:
            package = station.results.load(reference_source.result_id)
            if package["dataset_id"] != reference_source.dataset_id:
                raise ValueError("外部检测结果包与所选数据集不匹配")
            records = [
                detection_record(package, sample, idx)
                for idx, sample in enumerate(references)
            ]
            if any(r.status != "ok" for r in records):
                raise ValueError("外部参考检测结果存在缺失／失败／超时，不能建立工况")
            inspection_source = {
                "kind": "external_live_stream",
                "contract": "inspection-live-stream-v1",
                "provenance": package["producer"]["provenance"],
                "producer": package["producer"],
                "reference_result_id": reference_source.result_id,
            }
        elif reference_source.visual_model_id is not None:
            from src.api.transitions import prepare_vision

            visual_binding, _ = _build_visual_binding(station, reference_source.visual_model_id)
            asset_root = station.vision_catalog.asset_path(reference_source.visual_model_id)
            runtime = prepare_vision(asset_root, 5.0)
            try:
                records = [runtime.infer(frame) for frame in decoded_frames]
                if any(r.status != "ok" for r in records):
                    raise RuntimeError("视觉模型参考集推理存在失败／超时，无法建立工况")
                inspection_source = {
                    "kind": "local_visual",
                    "provenance": runtime.producer["provenance"],
                    "producer": runtime.producer,
                    "model_id": runtime.id,
                }
            finally:
                runtime.close()
        else:
            ref_gray = grayscale(decoded_frames[0])
            records = [
                reference_detection(frame, ref_gray, float(idx + 1))
                for idx, frame in enumerate(decoded_frames)
            ]
            inspection_source = {
                "kind": "reference_residual_demo",
                "provenance": "synthetic_fixture",
            }

        origins = sorted({s["origin"] for s in references})
        source_provenance = {
            "source_kind": "published_dataset",
            "dataset_id": reference_source.dataset_id,
            "dataset_name": manifest["name"],
            "origins": origins,
            "synthetic": "synthetic" in origins,
            "result_id": reference_source.result_id,
        }
        return (
            png_bytes,
            records,
            inspection_source,
            visual_binding,
            source_provenance,
            root_lineages,
            settings,
        )

    def _build_and_stage_version(
        self,
        *,
        station: "Workstation",
        regime_id: str,
        metadata: RegimeMetadata,
        reference_source: CurrentBaselineSource | PublishedDatasetSource,
        expected_context: ExpectedObservationContext | None,
        actor: str,
        existing_versions: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any], str, str, bool]:
        (
            png_bytes,
            records,
            inspection_source,
            visual_binding,
            source_provenance,
            root_lineages,
            settings,
        ) = self._collect_reference_source(station, reference_source, expected_context)

        if not (MIN_REFERENCE_IMAGES <= len(png_bytes) <= MAX_REFERENCE_IMAGES):
            raise ValueError("参考样本数量必须为 10–100")
        if len(records) != len(png_bytes) or any(r.status != "ok" for r in records):
            raise ValueError("参考检测记录不完整或包含非 ok 状态")

        candidate = detector_for(settings)
        decoded_images: list[np.ndarray] = []
        sample_metrics: list[dict[str, float]] = []
        rejected: list[dict[str, Any]] = []
        ref_entries: list[dict[str, Any]] = []
        total_raw_bytes = 0

        for idx, raw in enumerate(png_bytes):
            verify_png_bytes(raw)
            total_raw_bytes += len(raw)
            if total_raw_bytes > MAX_BUNDLE_BYTES:
                raise ValueError("单参考包总大小不能超过 256 MiB")
            frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if frame is None or frame.shape != (480, 640, 3):
                raise ValueError(f"参考图像 #{idx + 1} 不符合 640x480 BGR 规范")
            checked_frame, quality, reasons = baseline_sample(candidate, frame, decoded_images)
            if reasons:
                rejected.append({"index": idx + 1, "reasons": reasons, "image_quality": quality})
            decoded_images.append(checked_frame)
            sample_metrics.append(quality)
            ref_entries.append(
                {
                    "index": idx,
                    "file": f"references/{idx:04d}.png",
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                }
            )

        reject_baseline(rejected, len(decoded_images))
        candidate.set_baseline(decoded_images, records)

        quality_gate_evidence = {
            "status": "passed",
            "valid_samples": len(decoded_images),
            "rejected_samples": 0,
            "policy": "all_samples",
            "brightness_range_exclusive": [10, 245],
            "minimum_contrast": 1,
        }
        baseline_statistics = {
            "image_quality": candidate.image_analyzer.baseline.to_dict(),
            "consistency": candidate.consistency_tracker.baseline.to_dict(),
            "quality_samples": sample_metrics,
            "frame_sha256": ref_entries[0]["sha256"],
        }
        serialized_records = [_serialize_detection_record(r) for r in records]

        base_manifest = {
            "schema_version": 1,
            "regime_id": regime_id,
            "recipe_code": metadata.recipe_code.strip(),
            "name": metadata.name.strip(),
            "description": metadata.description.strip()[:2000],
            "reference_images": ref_entries,
            "reference_detection_records": serialized_records,
            "baseline_statistics": baseline_statistics,
            "quality_gate_evidence": quality_gate_evidence,
            "measurement_identity": measurement_identity(),
            "effective_monitoring_settings": {
                "window_size": settings["monitoring"]["window_size"],
                "thresholds": candidate.thresholds,
            },
            "inspection_source_identity": inspection_source,
            "visual_binding": visual_binding,
            "normalization": NORMALIZATION_SPEC,
            "source_provenance": source_provenance,
            "root_lineages": root_lineages,
            "validated_at": round(time.time(), 6),
            "validated_by": actor[:200],
            "validation_scope": VALIDATION_SCOPE,
        }
        target_key = _deterministic_manifest_key(base_manifest)

        # Idempotency check against existing versions of this regime:
        for existing in existing_versions:
            if _deterministic_manifest_key(existing["manifest"]) == target_key:
                vid = existing["version_id"]
                self.verify_bundle(
                    station,
                    vid,
                    json.dumps(existing["manifest"], ensure_ascii=False, allow_nan=False),
                    existing["manifest_sha256"],
                    existing["bundle_sha256"],
                    settings=settings,
                )
                return (
                    vid,
                    existing["manifest"],
                    existing["manifest_sha256"],
                    existing["bundle_sha256"],
                    False,
                )

        manifest_sha256 = digest(base_manifest)
        version_id = manifest_sha256
        bundle_sha256 = digest(
            {"manifest_sha256": manifest_sha256, "files": ref_entries}
        )
        receipt = {
            "schema_version": 1,
            "version_id": version_id,
            "regime_id": regime_id,
            "manifest_sha256": manifest_sha256,
            "bundle_sha256": bundle_sha256,
            "files": ref_entries,
        }

        root = self.root
        if _is_link(root):
            raise ValueError("工况存储目录不能是符号链接")
        root.mkdir(parents=True, exist_ok=True)
        destination = self.version_dir(version_id)
        if _is_link(destination):
            raise ValueError("目标工况版本目录不能是符号链接")

        if not destination.exists():
            with tempfile.TemporaryDirectory(prefix=".regime-", dir=root) as tmp_dir:
                staging = Path(tmp_dir)
                refs_dir = staging / "references"
                refs_dir.mkdir(parents=True, exist_ok=True)
                for idx, raw in enumerate(png_bytes):
                    img_file = refs_dir / f"{idx:04d}.png"
                    with img_file.open("wb") as handle:
                        handle.write(raw)
                        handle.flush()
                        os.fsync(handle.fileno())
                _fsync_directory(refs_dir)
                write_json(staging / "manifest.json", base_manifest)
                write_json(staging / "bundle.json", receipt)
                staging_size = sum(p.stat().st_size for p in staging.rglob("*") if p.is_file())
                if staging_size > MAX_BUNDLE_BYTES:
                    raise ValueError("工况参考包总大小超出 256 MiB 上限")
                staging.rename(destination)
            _fsync_directory(root)

        manifest_json_str = json.dumps(base_manifest, ensure_ascii=False, allow_nan=False)
        self.verify_bundle(
            station,
            version_id,
            manifest_json_str,
            manifest_sha256,
            bundle_sha256,
            settings=settings,
        )
        return version_id, base_manifest, manifest_sha256, bundle_sha256, True

    def _version_summary(
        self,
        station: "Workstation",
        version_id: str,
        created: float,
        manifest_json: str,
        manifest_sha256: str,
        bundle_sha256: str,
    ) -> dict[str, Any]:
        manifest = json.loads(manifest_json)
        asset_status, asset_detail = self._quick_bundle_status(
            version_id, manifest_sha256, bundle_sha256, manifest
        )
        visual_status = self._visual_binding_status(station, manifest.get("visual_binding"))
        live_settings = station.monitor.settings
        expected_eff = {
            "window_size": live_settings["monitoring"]["window_size"],
            "thresholds": station.monitor.detector.thresholds,
        }
        settings_ok = _close_dicts(
            manifest.get("effective_monitoring_settings", {}), expected_eff
        )
        if asset_status == "ready" and not settings_ok:
            asset_detail = "工况保存时的监测窗口或阈值配置与当前工位不一致"
        return {
            "version_id": version_id,
            "regime_id": manifest["regime_id"],
            "created": created,
            "recipe_code": manifest["recipe_code"],
            "name": manifest["name"],
            "description": manifest["description"],
            "reference_count": len(manifest["reference_images"]),
            "manifest_sha256": manifest_sha256,
            "bundle_sha256": bundle_sha256,
            "inspection_source": manifest["inspection_source_identity"],
            "visual_binding": manifest.get("visual_binding"),
            "visual_binding_status": visual_status,
            "baseline_image_quality": manifest["baseline_statistics"]["image_quality"],
            "baseline_consistency": manifest["baseline_statistics"]["consistency"],
            "source_provenance": manifest["source_provenance"],
            "validated_at": manifest.get("validated_at"),
            "validated_by": manifest.get("validated_by"),
            "validation_scope": manifest.get("validation_scope", VALIDATION_SCOPE),
            "asset_status": asset_status,
            "asset_detail": asset_detail,
            "activatable": asset_status == "ready"
            and settings_ok
            and visual_status["status"] in ("not_required", "ready"),
        }

    def create_regime(
        self, station: "Workstation", command: CreateRegimeCommand, actor: str
    ) -> dict[str, Any]:
        with self.lock:
            with connect(self.database_path) as db:
                regime_row = db.execute(
                    "SELECT id, created, created_by FROM regimes WHERE id=?",
                    (command.regime_id,),
                ).fetchone()
                total_regimes = db.execute("SELECT COUNT(*) FROM regimes").fetchone()[0]
                existing_versions = [
                    {
                        "version_id": r[0],
                        "created": r[1],
                        "manifest": json.loads(r[2]),
                        "manifest_sha256": r[3],
                        "bundle_sha256": r[4],
                    }
                    for r in db.execute(
                        "SELECT version_id, created, manifest_json, manifest_sha256, bundle_sha256 "
                        "FROM regime_versions WHERE regime_id=? ORDER BY created ASC, rowid ASC",
                        (command.regime_id,),
                    ).fetchall()
                ]

            if regime_row is None and total_regimes >= MAX_REGIMES:
                raise ValueError(f"每工位最多登记 {MAX_REGIMES} 个工况")

            version_id, manifest, manifest_sha, bundle_sha, newly_built = (
                self._build_and_stage_version(
                    station=station,
                    regime_id=command.regime_id,
                    metadata=command.metadata,
                    reference_source=command.reference_source,
                    expected_context=command.expected_context,
                    actor=actor,
                    existing_versions=existing_versions,
                )
            )

            if regime_row is not None:
                if existing_versions and existing_versions[0]["version_id"] == version_id and len(existing_versions) == 1:
                    return self.get_regime(station, command.regime_id) | {"created": False}
                if newly_built:
                    shutil.rmtree(self.version_dir(version_id), ignore_errors=True)
                raise RuntimeError("工况 ID 已存在且内容与既有登记不一致，请使用新 UUID 或调用新增版本接口")

            now = time.time()
            manifest_json_str = json.dumps(manifest, ensure_ascii=False, allow_nan=False)
            try:
                with connect(self.database_path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    current_count = db.execute("SELECT COUNT(*) FROM regimes").fetchone()[0]
                    if current_count >= MAX_REGIMES:
                        raise ValueError(f"每工位最多登记 {MAX_REGIMES} 个工况")
                    db.execute(
                        "INSERT INTO regimes(id, created, created_by) VALUES (?, ?, ?)",
                        (command.regime_id, now, actor[:200]),
                    )
                    db.execute(
                        "INSERT INTO regime_versions("
                        "version_id, regime_id, created, manifest_json, manifest_sha256, bundle_sha256"
                        ") VALUES (?, ?, ?, ?, ?, ?)",
                        (version_id, command.regime_id, now, manifest_json_str, manifest_sha, bundle_sha),
                    )
            except BaseException:
                if newly_built:
                    shutil.rmtree(self.version_dir(version_id), ignore_errors=True)
                raise

            return self.get_regime(station, command.regime_id) | {"created": True}

    def create_version(
        self,
        station: "Workstation",
        regime_id: str,
        command: CreateRegimeVersionCommand,
        actor: str,
    ) -> dict[str, Any]:
        with self.lock:
            with connect(self.database_path) as db:
                regime_row = db.execute(
                    "SELECT id, created, created_by FROM regimes WHERE id=?",
                    (regime_id,),
                ).fetchone()
                if regime_row is None:
                    raise RegimeNotFoundError("工况不存在")
                existing_versions = [
                    {
                        "version_id": r[0],
                        "created": r[1],
                        "manifest": json.loads(r[2]),
                        "manifest_sha256": r[3],
                        "bundle_sha256": r[4],
                    }
                    for r in db.execute(
                        "SELECT version_id, created, manifest_json, manifest_sha256, bundle_sha256 "
                        "FROM regime_versions WHERE regime_id=? ORDER BY created DESC, rowid DESC",
                        (regime_id,),
                    ).fetchall()
                ]

            version_id, manifest, manifest_sha, bundle_sha, newly_built = (
                self._build_and_stage_version(
                    station=station,
                    regime_id=regime_id,
                    metadata=command.metadata,
                    reference_source=command.reference_source,
                    expected_context=command.expected_context,
                    actor=actor,
                    existing_versions=existing_versions,
                )
            )
            if not newly_built:
                summary = self._version_summary(
                    station,
                    version_id,
                    next(v["created"] for v in existing_versions if v["version_id"] == version_id),
                    json.dumps(manifest, ensure_ascii=False, allow_nan=False),
                    manifest_sha,
                    bundle_sha,
                )
                return {"regime_id": regime_id, "version": summary, "created": False}

            if len(existing_versions) >= MAX_VERSIONS_PER_REGIME:
                shutil.rmtree(self.version_dir(version_id), ignore_errors=True)
                raise ValueError(f"每个工况最多保留 {MAX_VERSIONS_PER_REGIME} 个不可变版本")

            now = time.time()
            manifest_json_str = json.dumps(manifest, ensure_ascii=False, allow_nan=False)
            try:
                with connect(self.database_path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    vcount = db.execute(
                        "SELECT COUNT(*) FROM regime_versions WHERE regime_id=?",
                        (regime_id,),
                    ).fetchone()[0]
                    if vcount >= MAX_VERSIONS_PER_REGIME:
                        raise ValueError(f"每个工况最多保留 {MAX_VERSIONS_PER_REGIME} 个不可变版本")
                    db.execute(
                        "INSERT INTO regime_versions("
                        "version_id, regime_id, created, manifest_json, manifest_sha256, bundle_sha256"
                        ") VALUES (?, ?, ?, ?, ?, ?)",
                        (version_id, regime_id, now, manifest_json_str, manifest_sha, bundle_sha),
                    )
            except BaseException:
                shutil.rmtree(self.version_dir(version_id), ignore_errors=True)
                raise

            summary = self._version_summary(
                station, version_id, now, manifest_json_str, manifest_sha, bundle_sha
            )
            return {"regime_id": regime_id, "version": summary, "created": True}

    def list_regimes(
        self, station: "Workstation", *, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        with station.lock:
            m = station.monitor
            active = deepcopy(m.active_regime)
            current_context = station.observation_context()

        with connect(self.database_path) as db:
            total = db.execute("SELECT COUNT(*) FROM regimes").fetchone()[0]
            regime_rows = db.execute(
                "SELECT id, created, created_by FROM regimes ORDER BY created DESC, id LIMIT ? OFFSET ?",
                (max(1, min(limit, 100)), max(0, offset)),
            ).fetchall()
            items = []
            for reg_id, reg_created, reg_by in regime_rows:
                vcount = db.execute(
                    "SELECT COUNT(*) FROM regime_versions WHERE regime_id=?",
                    (reg_id,),
                ).fetchone()[0]
                latest_v = db.execute(
                    "SELECT version_id, created, manifest_json, manifest_sha256, bundle_sha256 "
                    "FROM regime_versions WHERE regime_id=? ORDER BY created DESC, rowid DESC LIMIT 1",
                    (reg_id,),
                ).fetchone()
                latest_summary = (
                    self._version_summary(
                        station, latest_v[0], latest_v[1], latest_v[2], latest_v[3], latest_v[4]
                    )
                    if latest_v is not None
                    else None
                )
                items.append(
                    {
                        "regime_id": reg_id,
                        "created": reg_created,
                        "created_by": reg_by,
                        "version_count": vcount,
                        "latest_version": latest_summary,
                    }
                )

        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "active_regime": active,
            "recent_selection": self.recent_selection(),
            "current_context": current_context,
        }

    def get_regime(
        self, station: "Workstation", regime_id: str, *, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        with station.lock:
            active = deepcopy(station.monitor.active_regime)
            current_context = station.observation_context()

        with connect(self.database_path) as db:
            reg = db.execute(
                "SELECT id, created, created_by FROM regimes WHERE id=?",
                (regime_id,),
            ).fetchone()
            if reg is None:
                raise RegimeNotFoundError("工况不存在")
            vtotal = db.execute(
                "SELECT COUNT(*) FROM regime_versions WHERE regime_id=?",
                (regime_id,),
            ).fetchone()[0]
            vrows = db.execute(
                "SELECT version_id, created, manifest_json, manifest_sha256, bundle_sha256 "
                "FROM regime_versions WHERE regime_id=? "
                "ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?",
                (regime_id, max(1, min(limit, 100)), max(0, offset)),
            ).fetchall()

        versions = [
            self._version_summary(station, r[0], r[1], r[2], r[3], r[4]) for r in vrows
        ]
        return {
            "regime_id": reg[0],
            "created": reg[1],
            "created_by": reg[2],
            "version_count": vtotal,
            "versions": versions,
            "active_regime": active,
            "recent_selection": self.recent_selection(),
            "current_context": current_context,
        }

    def prepare_activation(
        self,
        station: "Workstation",
        token: "TransitionToken",
        regime_id: str,
        version_id: str,
        settings: dict[str, Any],
        current_vision_id: str | None,
        current_inspection_source: dict[str, Any],
    ) -> PreparedRegimeActivation:
        with connect(self.database_path) as db:
            reg = db.execute("SELECT id FROM regimes WHERE id=?", (regime_id,)).fetchone()
            if reg is None:
                raise RegimeNotFoundError("工况不存在")
            vrow = db.execute(
                "SELECT version_id, manifest_json, manifest_sha256, bundle_sha256 "
                "FROM regime_versions WHERE regime_id=? AND version_id=?",
                (regime_id, version_id),
            ).fetchone()
            if vrow is None:
                raise RegimeNotFoundError("指定工况版本不存在")

        manifest, png_bytes, decoded_images, records, candidate_detector, ref_gray = (
            self.verify_bundle(
                station,
                version_id,
                vrow[1],
                vrow[2],
                vrow[3],
                settings=settings,
                check_visual_catalog=True,
            )
        )

        target_source = deepcopy(manifest["inspection_source_identity"])
        source_kind = target_source.get("kind")
        candidate_vision = None
        reuse_existing_vision = False

        if source_kind == "local_visual":
            model_id = manifest["visual_binding"]["model_id"]
            if current_vision_id == model_id:
                reuse_existing_vision = True
                inspection_source = deepcopy(current_inspection_source)
            else:
                from src.api.transitions import prepare_vision

                asset_root = station.vision_catalog.asset_path(model_id)
                candidate_vision = prepare_vision(asset_root, 5.0)
                if candidate_vision.id != model_id:
                    candidate_vision.close()
                    raise ValueError("受管视觉资产身份已变化，拒绝激活工况")
                inspection_source = {
                    "kind": "local_visual",
                    "provenance": candidate_vision.producer["provenance"],
                    "producer": candidate_vision.producer,
                    "model_id": candidate_vision.id,
                }
        elif source_kind == "reference_residual_demo":
            inspection_source = {
                "kind": "reference_residual_demo",
                "provenance": "synthetic_fixture",
            }
        elif source_kind == "external_live_stream":
            if (
                current_inspection_source.get("kind") != "external_live_stream"
                or current_inspection_source.get("producer") != target_source.get("producer")
            ):
                raise RuntimeError(
                    "该工况绑定实时检测流，请先连接匹配 producer 身份的实时流后再激活"
                )
            inspection_source = deepcopy(current_inspection_source)
        else:
            raise RuntimeError("该工况绑定的检测源不支持在实时产线上下文激活")

        return PreparedRegimeActivation(
            regime_id=regime_id,
            version_id=version_id,
            manifest=manifest,
            candidate_detector=candidate_detector,
            reference_gray=ref_gray,
            decoded_images=decoded_images,
            png_bytes=png_bytes,
            records=records,
            candidate_vision=candidate_vision,
            reuse_existing_vision=reuse_existing_vision,
            inspection_source=inspection_source,
        )

    def activate_regime(
        self,
        station: "Workstation",
        regime_id: str,
        command: ActivateRegimeCommand,
        actor: str,
    ) -> dict[str, Any]:
        from src.api.transitions import _verify_token, release_transition, reserve_transition

        # Stage 1: Short-lock reservation + context check
        token = reserve_transition(
            station,
            "regime",
            expected_context=(
                command.expected_context.session,
                command.expected_context.baseline_generation,
                command.expected_context.context_epoch,
            ),
        )
        prepared: PreparedRegimeActivation | None = None
        committed = False
        previous_vision = None
        try:
            with station.lock:
                settings = deepcopy(station.monitor.settings)
                current_vision_id = (
                    station.monitor.vision.id if station.monitor.vision is not None else None
                )
                current_inspection_source = deepcopy(station.monitor.inspection_source)

            # Stage 2: Lock-free bundle verification & optional registered vision runtime load
            prepared = self.prepare_activation(
                station,
                token,
                regime_id,
                command.version_id,
                settings,
                current_vision_id,
                current_inspection_source,
            )

            # Stage 3: Short-lock token verification & single atomic SQLite transaction
            with station.lock:
                _verify_token(station, token, "工作站观测上下文在准备期间已变化，请重新激活工况")
                m = station.monitor
                store = m.store
                now = time.time()
                next_generation = m.baseline_generation + 1
                previous_regime = deepcopy(m.active_regime)
                cleaned_note = command.note.strip()[:2000]

                new_baseline = {
                    "sample_count": len(prepared.decoded_images),
                    "source": m.source,
                    "injected": False,
                    "image_quality": prepared.candidate_detector.image_analyzer.baseline.to_dict(),
                    "consistency": prepared.candidate_detector.consistency_tracker.baseline.to_dict(),
                    "frame_sha256": prepared.manifest["baseline_statistics"]["frame_sha256"],
                    "created": now,
                    "generation": next_generation,
                    "quality_samples": deepcopy(
                        prepared.manifest["baseline_statistics"]["quality_samples"]
                    ),
                    "operator_note": cleaned_note,
                    "inspection_source": deepcopy(prepared.inspection_source),
                    "quality_gate": deepcopy(prepared.manifest["quality_gate_evidence"]),
                    "regime": {
                        "regime_id": regime_id,
                        "version_id": command.version_id,
                        "recipe_code": prepared.manifest["recipe_code"],
                        "name": prepared.manifest["name"],
                    },
                }
                activation_event = {
                    "regime_id": regime_id,
                    "version_id": command.version_id,
                    "recipe_code": prepared.manifest["recipe_code"],
                    "name": prepared.manifest["name"],
                    "previous_regime": previous_regime,
                    "baseline_generation": next_generation,
                    "actor": actor[:200],
                    "note": cleaned_note,
                }
                preference_payload = json.dumps(
                    {
                        "regime_id": regime_id,
                        "version_id": command.version_id,
                        "recipe_code": prepared.manifest["recipe_code"],
                        "name": prepared.manifest["name"],
                        "selected_at": now,
                        "selected_by": actor[:200],
                    },
                    ensure_ascii=False,
                    allow_nan=False,
                )
                closure = m.alert_closure("regime_changed")

                commit_line_control = None
                with store.connect() as db:
                    store.append_many(
                        m.session,
                        closure
                        + [
                            ("baseline", now, new_baseline),
                            ("regime_activated", now, activation_event),
                        ],
                        connection=db,
                    )
                    db.execute(
                        "INSERT INTO workstation_preferences(key, schema_version, payload) "
                        "VALUES (?, 1, ?) ON CONFLICT(key) DO UPDATE SET "
                        "schema_version=excluded.schema_version, payload=excluded.payload",
                        (PREFERENCE_KEY_REGIME, preference_payload),
                    )
                    if station.line_control is not None:
                        commit_line_control = station.line_control.apply_regime_reset_in_tx(
                            db,
                            session=m.session,
                            regime_id=regime_id,
                            version_id=command.version_id,
                            actor=actor[:200],
                        )

                # Post-commit infallible in-memory state replacement & full context reset
                if not prepared.reuse_existing_vision:
                    previous_vision = m.vision
                    m.vision = prepared.candidate_vision
                m.inspection_source = deepcopy(prepared.inspection_source)
                m._clear_baseline()
                m.detector = prepared.candidate_detector
                m.reference_gray = prepared.reference_gray.copy()
                m.baseline_frame = prepared.decoded_images[0]
                m.last_frame = prepared.decoded_images[-1]
                m.baseline = new_baseline
                m.reference_records = list(prepared.records)
                m.active_regime = {
                    "regime_id": regime_id,
                    "version_id": command.version_id,
                    "recipe_code": prepared.manifest["recipe_code"],
                    "name": prepared.manifest["name"],
                    "activated_at": now,
                    "activated_by": actor[:200],
                }
                m.calibrated_reference = {
                    "generation": m.baseline_generation,
                    "png_bytes": list(prepared.png_bytes),
                    "records": list(prepared.records),
                    "source": m.source,
                    "inspection_source": deepcopy(m.inspection_source),
                    "baseline": deepcopy(new_baseline),
                }
                m.baseline_attempt = {
                    "created": now,
                    "requested_samples": len(prepared.decoded_images),
                    "valid_samples": len(prepared.decoded_images),
                    "rejected_samples": [],
                    "status": "passed",
                    "error": "",
                    "retained_generation": None,
                    "generation": m.baseline_generation,
                }
                if commit_line_control is not None:
                    commit_line_control()
                station.running = False
                station.scenario = "none"
                station.on_context_changed()
                station._state_epoch += 1
                committed = True
                active_out = deepcopy(m.active_regime)
                context_out = station.observation_context()

            # Stage 4: Lock-free cleanup of old vision process if replaced
            if previous_vision is not None:
                try:
                    previous_vision.close()
                except Exception as exc:
                    raise RuntimeError(
                        f"新工况已生效（B{context_out['baseline_generation']}），但旧视觉资源清理失败：{exc}"
                    ) from exc

            return {
                "ok": True,
                "active_regime": active_out,
                "context": context_out,
            }
        finally:
            try:
                if prepared is not None and not committed and prepared.candidate_vision is not None:
                    prepared.candidate_vision.close()
            finally:
                release_transition(station, token)

    def suggest_regimes(self, station: "Workstation") -> dict[str, Any]:
        """Deterministic feature-distance ranking against current committed frame; zero side effects."""
        with station.lock:
            m = station.monitor
            latest = deepcopy(m.latest)
            inspection_source = deepcopy(m.inspection_source)
            active_regime = deepcopy(m.active_regime)

        if latest is None:
            return {
                "status": "insufficient_data",
                "reason": "当前观测上下文尚无已提交帧测量，采样后可查看候选工况距离",
                "suggestions": [],
                "evaluated_count": 0,
                "active_regime": active_regime,
            }

        iq = (
            latest.get("rule_report", {})
            .get("metrics", {})
            .get("image_quality", {})
        )
        metric_keys = ("sharpness", "brightness", "contrast", "noise_level")
        if any(
            not isinstance(iq.get(k), (int, float)) or not math.isfinite(iq[k])
            for k in metric_keys
        ):
            return {
                "status": "insufficient_data",
                "reason": "当前帧图像质量指标不完整，无法计算工况特征距离",
                "suggestions": [],
                "evaluated_count": 0,
                "active_regime": active_regime,
            }

        with connect(self.database_path) as db:
            rows = db.execute(
                "SELECT r.id, v.version_id, v.created, v.manifest_json, v.manifest_sha256, v.bundle_sha256 "
                "FROM regimes r JOIN regime_versions v ON v.version_id = ("
                "  SELECT v2.version_id FROM regime_versions v2 "
                "  WHERE v2.regime_id = r.id ORDER BY v2.created DESC, v2.rowid DESC LIMIT 1"
                ")"
            ).fetchall()

        candidates: list[dict[str, Any]] = []
        cur_kind = inspection_source.get("kind")
        cur_model = inspection_source.get("model_id")
        det = latest.get("detection") or {}
        cur_conf = (
            float(det["confidence"])
            if det.get("status") == "ok" and isinstance(det.get("confidence"), (int, float))
            else None
        )

        for reg_id, version_id, _, manifest_json, manifest_sha, bundle_sha in rows:
            manifest = json.loads(manifest_json)
            if manifest.get("normalization") != NORMALIZATION_SPEC:
                continue
            src_id = manifest.get("inspection_source_identity") or {}
            if src_id.get("kind") != cur_kind:
                continue
            if cur_kind == "local_visual":
                vb = manifest.get("visual_binding") or {}
                if vb.get("model_id") != cur_model:
                    continue
                if self._visual_binding_status(station, vb)["status"] != "ready":
                    continue
            elif cur_kind == "external_live_stream":
                if src_id.get("producer") != inspection_source.get("producer"):
                    continue

            asset_status, _ = self._quick_bundle_status(
                version_id, manifest_sha, bundle_sha, manifest
            )
            if asset_status != "ready":
                continue

            q_samples = manifest.get("baseline_statistics", {}).get("quality_samples") or []
            if len(q_samples) < MIN_REFERENCE_IMAGES:
                continue

            sq_terms: list[float] = []
            used_metrics: list[str] = list(metric_keys)
            for key in metric_keys:
                vals = np.asarray([float(s[key]) for s in q_samples], dtype=np.float64)
                mean_val = float(np.mean(vals))
                std_val = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
                scale = max(std_val, abs(mean_val) * 0.05, 1.0)
                sq_terms.append(((float(iq[key]) - mean_val) / scale) ** 2)

            cons = manifest.get("baseline_statistics", {}).get("consistency") or {}
            ref_conf_mean = cons.get("confidence_mean")
            ref_conf_std = cons.get("confidence_std")
            if (
                cur_conf is not None
                and isinstance(ref_conf_mean, (int, float))
                and isinstance(ref_conf_std, (int, float))
            ):
                conf_scale = max(float(ref_conf_std), 0.02)
                sq_terms.append(((cur_conf - float(ref_conf_mean)) / conf_scale) ** 2)
                used_metrics.append("confidence")

            distance = round(math.sqrt(sum(sq_terms) / len(sq_terms)), 4)
            candidates.append(
                {
                    "regime_id": reg_id,
                    "version_id": version_id,
                    "recipe_code": manifest["recipe_code"],
                    "name": manifest["name"],
                    "distance": distance,
                    "metrics_used": used_metrics,
                    "reference_count": len(q_samples),
                    "is_active": bool(
                        active_regime and active_regime.get("version_id") == version_id
                    ),
                }
            )

        if not candidates:
            return {
                "status": "insufficient_data",
                "reason": "暂无与当前检测源、视觉模型绑定兼容且参考包完整的候选工况",
                "suggestions": [],
                "evaluated_count": 0,
                "active_regime": active_regime,
            }

        candidates.sort(key=lambda item: (item["distance"], item["version_id"]))
        return {
            "status": "ok",
            "reason": "",
            "evaluated_count": len(candidates),
            "suggestions": candidates[:3],
            "scope": "确定性标准化特征距离候选（非概率、非识别置信度；不会自动切换工况）",
            "active_regime": active_regime,
        }


def verify_restored_regimes(database_path: Path) -> None:
    """Verify full closure between SQLite `regime_versions` and `<db.name>-regimes/` on workspace restore."""
    from src.config import load_settings

    settings = load_settings()
    store = RegimeStore(database_path)
    root = store.root
    if _is_link(root):
        raise ValueError("恢复的工况目录不能是符号链接")

    with connect(database_path, readonly=True) as db:
        rows = db.execute(
            "SELECT version_id, manifest_json, manifest_sha256, bundle_sha256 FROM regime_versions"
        ).fetchall()

    expected_versions = {r[0] for r in rows}
    if not expected_versions:
        if root.exists():
            if any(root.iterdir()):
                raise ValueError("恢复工作空间包含未登记的工况参考目录")
        return

    if not root.is_dir():
        raise ValueError("工作空间备份缺少已登记工况的外部参考包目录")

    actual_entries = {p.name for p in root.iterdir()}
    if actual_entries != expected_versions:
        raise ValueError("工作空间工况参考包目录与数据库登记版本集合不一致")

    for version_id, manifest_json, manifest_sha, bundle_sha in rows:
        store.verify_bundle(
            None,
            version_id,
            manifest_json,
            manifest_sha,
            bundle_sha,
            settings=settings,
            check_visual_catalog=False,
            enforce_live_settings=False,
        )
