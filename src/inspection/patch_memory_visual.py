"""Standalone `DensePatchMemory` visual runtime asset (`dense-patch-memory-v1`) and immutable adaptation.

Slice 31 promotes `DensePatchMemory` (`<= 4096` normal-standardized 28x28 ResNet18 patches,
`<= 2 MiB` uncompressed NPZ) to a first-class registered runtime detector alongside PaDiM.
Slice 32 enables operator/admin-initiated false-call adaptation that ALWAYS produces a brand-new
immutable `VisionCatalog` asset version with `parent_model_id` lineage and one-click rollback,
never mutating an existing asset in place.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
from typing import TYPE_CHECKING, Any, Literal

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.ndimage import gaussian_filter
from scipy.spatial.distance import cdist

from src.acquisition import write_json
from src.datasets import digest, file_digest
from src.hard_cases import read_incident_current_png
from src.human_facts import IncidentNotFoundError, project_assessment
from src.inspection import vision_model
from src.inspection.alignment import PoseAligner
from src.inspection.methods import DensePatchMemory, load_patch_memory, score_map
from src.inspection.padim import ResNetFeatures
from src.inspection.spatial_evidence import extract_spatial_evidence, render_heatmap_overlay_png

if TYPE_CHECKING:
    from src.api.service import Workstation

PATCH_MEMORY_METHOD = "dense-patch-memory-v1"
PATCH_MEMORY_CORE_FILES = (
    "src/inspection/padim.py",
    "src/inspection/alignment.py",
    "src/inspection/methods.py",
    "src/inspection/patch_memory_visual.py",
)
ALLOWED_ASSET_FILES = frozenset({"weights.pth", "memory_bank.npz", "reference.png", "roi.png"})
REQUIRED_ASSET_FILES = frozenset({"weights.pth", "memory_bank.npz", "reference.png"})
SOFTWARE_PACKAGES = ("numpy", "scipy", "opencv-python-headless", "torch", "torchvision")


def current_patch_memory_software() -> dict[str, str]:
    resolved: dict[str, str] = {}
    for package in SOFTWARE_PACKAGES:
        try:
            resolved[package] = version(package)
        except PackageNotFoundError as exc:
            raise RuntimeError(
                f"缺少视觉运行依赖 {package}，请按诊断页的安装指引准备环境"
            ) from exc
    return resolved


def check_patch_memory_dependencies(recipe: dict[str, Any]) -> None:
    software = recipe.get("software")
    if not isinstance(software, dict) or set(software) != set(SOFTWARE_PACKAGES):
        raise ValueError("稠密记忆库依赖清单不完整")
    for package, expected in software.items():
        try:
            actual = version(package)
        except PackageNotFoundError as exc:
            raise RuntimeError("缺少视觉依赖，请按诊断页的安装指引准备环境") from exc
        if actual != expected:
            raise ValueError(f"稠密记忆库依赖版本不匹配：{package} 需要 {expected}，当前 {actual}")


class AdaptationQualificationError(ValueError):
    """Raised when an incident or visual asset is ineligible for false-call memory adaptation."""


class AdaptationConflictError(RuntimeError):
    """Raised when the preview token, assessment, or image digest is stale."""


def patch_memory_method_digest() -> str:
    return digest(
        {
            "protocol": "dense-patch-memory-v1-core-1",
            "files": {name: file_digest(vision_model.ROOT / name) for name in PATCH_MEMORY_CORE_FILES},
        }
    )


def _checked_asset_file(root: Path, relative: str, maximum: int) -> Path:
    rel = PurePosixPath(relative)
    if rel.is_absolute() or ".." in rel.parts or "\\" in relative or len(rel.parts) != 1:
        raise ValueError("视觉记忆库配方文件路径越界")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("视觉记忆库配方文件缺失、越界或过大")
    return path


class PatchMemoryAdaptationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    parent_model_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    incident_id: int = Field(ge=1, strict=True)
    assessment_id: int = Field(ge=1, strict=True)
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    added_patches: int = Field(ge=1, le=512, strict=True)
    bank_size_before: int = Field(ge=1, le=4096, strict=True)
    bank_size_after: int = Field(ge=1, le=4096, strict=True)
    score_before: float = Field(ge=0.0)
    score_after: float = Field(ge=0.0)
    actor: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=500)


class PatchMemoryRecipe(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal[3]
    method: Literal["dense-patch-memory-v1"]
    method_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    weights_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mode: Literal["raw", "aligned"]
    decision_threshold: float = Field(ge=0.0, strict=True)
    files: dict[str, str]
    software: dict[str, str]
    parent_model_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    adaptation: PatchMemoryAdaptationRecord | None = None

    @model_validator(mode="after")
    def _check_lineage_and_files(self) -> "PatchMemoryRecipe":
        file_keys = set(self.files.keys())
        if not REQUIRED_ASSET_FILES.issubset(file_keys) or not file_keys.issubset(ALLOWED_ASSET_FILES):
            raise ValueError("稠密记忆库配方文件清单无效")
        if set(self.software.keys()) != set(SOFTWARE_PACKAGES) or any(
            not isinstance(v, str) or not v.strip() for v in self.software.values()
        ):
            raise ValueError("稠密记忆库运行依赖清单无效")
        for checksum in self.files.values():
            if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
                raise ValueError("稠密记忆库文件摘要格式无效")
        if (self.parent_model_id is None) != (self.adaptation is None):
            raise ValueError("派生记忆库版本必须同时包含 parent_model_id 与 adaptation 记录")
        if self.adaptation is not None and self.adaptation.parent_model_id != self.parent_model_id:
            raise ValueError("派生记忆库 parent_model_id 与 adaptation 记录不一致")
        return self


def patch_memory_required_files(recipe: dict[str, Any]) -> tuple[str, ...]:
    return ("recipe.json", *sorted(recipe["files"]))


def validated_patch_memory_asset(root: Path | str) -> tuple[Path, dict[str, Any]]:
    resolved_root = Path(root).expanduser().resolve()
    recipe_path = _checked_asset_file(resolved_root, "recipe.json", 128 * 1024)
    recipe = PatchMemoryRecipe.model_validate_json(recipe_path.read_bytes()).model_dump()

    if (
        recipe["method_sha256"] != patch_memory_method_digest()
        or recipe["weights_sha256"] != vision_model.WEIGHTS_SHA256
        or recipe["files"]["weights.pth"] != vision_model.WEIGHTS_SHA256
    ):
        raise ValueError("稠密记忆库方法版本或官方权重身份不匹配，请重新导出配方")

    limits = {
        "weights.pth": 64 * 1024**2,
        "memory_bank.npz": 4 * 1024**2,
        "reference.png": 4 * 1024**2,
        "roi.png": 4 * 1024**2,
    }
    for name, expected_sha in recipe["files"].items():
        path = _checked_asset_file(resolved_root, name, limits[name])
        if file_digest(path) != expected_sha:
            raise ValueError(f"稠密记忆库文件摘要不匹配：{name}")

    load_patch_memory(resolved_root / "memory_bank.npz", dense=True)
    reference = cv2.imread(str(resolved_root / "reference.png"))
    if reference is None or reference.shape != (480, 640, 3):
        raise ValueError("稠密记忆库参考图像必须为 640×480 BGR")
    if "roi.png" in recipe["files"]:
        roi_raw = cv2.imread(str(resolved_root / "roi.png"), cv2.IMREAD_GRAYSCALE)
        if roi_raw is None or roi_raw.shape != (224, 224) or not (roi_raw > 0).any():
            raise ValueError("稠密记忆库 ROI 掩码必须为非空 224×224 单通道图像")
    return resolved_root, recipe


class DensePatchVisionModel:
    """Runtime detector for `dense-patch-memory-v1` with score-preserving spatial evidence."""

    def __init__(self, root: Path | str, features: Any = None):
        resolved_root, self.recipe = validated_patch_memory_asset(root)
        self.root = resolved_root
        if features is None:
            check_patch_memory_dependencies(self.recipe)
        self.model: DensePatchMemory = load_patch_memory(resolved_root / "memory_bank.npz", dense=True)
        if features is None and self.model.bank.shape[1] != 100:
            raise ValueError("ResNet18 稠密记忆库必须包含 100 维空间特征通道")
        reference = cv2.imread(str(resolved_root / "reference.png"))
        if reference is None or reference.shape != (480, 640, 3):
            raise ValueError("视觉参考图像无效")
        self.reference = reference
        self.aligner = PoseAligner(reference) if self.recipe["mode"] == "aligned" else None
        self.roi = (
            (cv2.imread(str(resolved_root / "roi.png"), cv2.IMREAD_GRAYSCALE) > 0)
            if "roi.png" in self.recipe["files"]
            else None
        )
        self.features = features or ResNetFeatures(
            resolved_root / "weights.pth",
            vision_model.WEIGHTS_SHA256,
        )
        self.id = digest(self.recipe)
        self.producer = {
            "name": "DensePatchMemory ResNet18",
            "version": self.id,
            "provenance": "upstream",
            "score_semantics": "anomaly_score",
            "decision_threshold": self.recipe["decision_threshold"],
        }

        channel_indices = getattr(self.features, "channels", None)
        if channel_indices is None:
            channel_indices = getattr(self.features, "channel_indices", None)
        n_ch = int(self.model.bank.shape[1])
        if channel_indices is not None and len(channel_indices) == n_ch:
            idx_arr = np.asarray(channel_indices, dtype=np.int64)
            self._shallow_cols = np.flatnonzero(idx_arr < 64)
            self._deep_cols = np.flatnonzero(idx_arr >= 192)
        else:
            split = max(1, n_ch // 3)
            self._shallow_cols = np.arange(0, split, dtype=np.int64)
            self._deep_cols = np.arange(max(split, n_ch - split), n_ch, dtype=np.int64)

        self._last_spatial_inputs: dict[str, Any] | None = None

    def _standardized_patches(self, embedding: np.ndarray) -> np.ndarray:
        if (
            embedding.ndim != 3
            or not np.isfinite(embedding).all()
            or embedding.shape[-1] != self.model.bank.shape[1]
        ):
            raise ValueError("Dense memory feature mismatch")
        patches = self.model.patches(embedding).reshape(-1, embedding.shape[-1])
        return ((patches - self.model.center) / self.model.scale).astype(np.float32)

    def _subset_score(self, std_patches: np.ndarray, cols: np.ndarray) -> float | None:
        if cols.size < 2:
            return None
        sub_p = std_patches[:, cols]
        sub_b = self.model.bank[:, cols]
        nearest = np.concatenate(
            [cdist(sub_p[i : i + 128], sub_b, "euclidean").min(axis=1) for i in range(0, len(sub_p), 128)]
        )
        scale = math.sqrt(float(self.model.bank.shape[1]) / float(cols.size))
        heat = gaussian_filter(cv2.resize((nearest * scale).reshape(28, 28), (224, 224)), sigma=2)
        return round(float(score_map(heat, self.roi)), 4)

    def predict(self, frame: np.ndarray) -> dict[str, Any]:
        self._last_spatial_inputs = None
        if frame is None or frame.dtype != np.uint8 or frame.shape != (480, 640, 3):
            raise ValueError("视觉检测输入必须为 640×480 uint8 BGR")
        aligned, evidence = (
            self.aligner.align(frame)
            if self.aligner
            else (frame, {"status": "disabled", "inliers": 0, "error": ""})
        )
        if aligned is None:
            return {"status": "error", "error": evidence["error"], "alignment": evidence}

        embedding = self.features([aligned])[0]
        std_patches = self._standardized_patches(embedding)
        _, heat = self.model.predict(embedding)
        score = score_map(heat, self.roi)
        if not np.isfinite(score) or score < 0:
            raise ValueError("视觉异常分数无效")

        shallow_score = self._subset_score(std_patches, self._shallow_cols)
        deep_score = self._subset_score(std_patches, self._deep_cols)
        self._last_spatial_inputs = {
            "aligned": aligned,
            "alignment": evidence,
            "heat": heat,
            "shallow_score": shallow_score,
            "deep_score": deep_score,
        }
        return {
            "status": "ok",
            "detected": True,
            "confidence": None,
            "anomaly_score": score,
            "is_ng": score > self.recipe["decision_threshold"],
            "defect_types": [],
            "error": "",
            "alignment": evidence,
        }

    def pop_last_spatial(self, frame: np.ndarray, prediction: dict[str, Any]) -> dict[str, Any] | None:
        cached = self._last_spatial_inputs
        self._last_spatial_inputs = None
        if cached is None or prediction.get("status") != "ok":
            return None
        threshold = float(self.recipe["decision_threshold"])
        evidence, mask_56 = extract_spatial_evidence(
            cached["heat"],
            threshold=threshold,
            roi_mask=self.roi,
            reference_gray=self.reference,
            alignment=cached["alignment"],
            layer_scores={
                "shallow_score": cached["shallow_score"],
                "deep_score": cached["deep_score"],
            },
            source_kind="local_visual",
            provenance=str(self.producer.get("provenance") or "upstream"),
        )
        heatmap_png = render_heatmap_overlay_png(
            cached["heat"],
            threshold=evidence.get("threshold_used"),
            roi_mask=self.roi,
            alignment=cached["alignment"],
        )
        return {
            "spatial_evidence": evidence,
            "mask_56": mask_56,
            "heatmap_png": heatmap_png,
        }


def export_patch_memory_asset(
    *,
    destination: Path | str,
    memory: DensePatchMemory,
    reference_bgr: np.ndarray,
    weights_path: Path | str,
    mode: Literal["raw", "aligned"],
    decision_threshold: float,
    roi_mask: np.ndarray | None = None,
    software: dict[str, str] | None = None,
    parent_model_id: str | None = None,
    adaptation: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Write and strictly validate a `dense-patch-memory-v1` asset directory."""
    dest = Path(destination).expanduser().resolve()
    if dest.exists():
        raise ValueError("导出目标目录已存在，拒绝覆盖")
    weights = Path(weights_path).expanduser().resolve()
    if not weights.is_file() or file_digest(weights) != vision_model.WEIGHTS_SHA256:
        raise ValueError("官方视觉权重身份不匹配")
    if reference_bgr is None or reference_bgr.dtype != np.uint8 or reference_bgr.shape != (480, 640, 3):
        raise ValueError("参考图像必须为 640×480 uint8 BGR")
    if not isinstance(decision_threshold, (int, float)) or not math.isfinite(decision_threshold) or decision_threshold < 0:
        raise ValueError("判定阈值必须为非负有限浮点数")

    dest.mkdir(parents=True)
    try:
        shutil.copyfile(weights, dest / "weights.pth")
        memory.save(dest / "memory_bank.npz")
        load_patch_memory(dest / "memory_bank.npz", dense=True)
        ok_ref, enc_ref = cv2.imencode(".png", reference_bgr)
        if not ok_ref:
            raise RuntimeError("参考图像编码失败")
        (dest / "reference.png").write_bytes(enc_ref.tobytes())

        files_manifest = {
            "weights.pth": file_digest(dest / "weights.pth"),
            "memory_bank.npz": file_digest(dest / "memory_bank.npz"),
            "reference.png": file_digest(dest / "reference.png"),
        }
        if roi_mask is not None:
            if roi_mask.shape != (224, 224) or not np.asarray(roi_mask, dtype=bool).any():
                raise ValueError("ROI 掩码必须为非空 224×224")
            roi_u8 = np.where(np.asarray(roi_mask, dtype=bool), 255, 0).astype(np.uint8)
            ok_roi, enc_roi = cv2.imencode(".png", roi_u8)
            if not ok_roi:
                raise RuntimeError("ROI 掩码编码失败")
            (dest / "roi.png").write_bytes(enc_roi.tobytes())
            files_manifest["roi.png"] = file_digest(dest / "roi.png")

        resolved_software = (
            dict(software) if software is not None else current_patch_memory_software()
        )
        recipe_payload: dict[str, Any] = {
            "schema_version": 3,
            "method": PATCH_MEMORY_METHOD,
            "method_sha256": patch_memory_method_digest(),
            "weights_sha256": vision_model.WEIGHTS_SHA256,
            "mode": mode,
            "decision_threshold": float(decision_threshold),
            "files": files_manifest,
            "software": resolved_software,
        }
        if parent_model_id is not None or adaptation is not None:
            recipe_payload["parent_model_id"] = parent_model_id
            recipe_payload["adaptation"] = adaptation

        write_json(dest / "recipe.json", recipe_payload)
        return validated_patch_memory_asset(dest)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _greedy_diverse_select(candidates: np.ndarray, distances: np.ndarray, max_k: int) -> np.ndarray:
    """Deterministically select up to `max_k` diverse high-distance normal patches."""
    if len(candidates) <= max_k:
        return candidates.astype(np.float32)
    order = np.argsort(-distances, kind="mergesort")
    chosen = [int(order[0])]
    min_d2 = np.sum((candidates - candidates[chosen[0]]) ** 2, axis=1)
    min_d2[chosen[0]] = -1.0
    while len(chosen) < max_k:
        # Weight diversity and residual distance together for deterministic coverage.
        priority = min_d2 * np.maximum(distances, 1e-4)
        priority[chosen] = -1.0
        nxt = int(np.argmax(priority))
        if priority[nxt] <= 0.0:
            break
        chosen.append(nxt)
        d2 = np.sum((candidates - candidates[nxt]) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2)
    return candidates[chosen].astype(np.float32)


def _merge_bounded_bank(parent_bank: np.ndarray, new_patches: np.ndarray, max_bank: int = 4096) -> np.ndarray:
    total = len(parent_bank) + len(new_patches)
    if total <= max_bank:
        return np.concatenate([parent_bank, new_patches], axis=0).astype(np.float32)
    keep_parent = max(1, max_bank - len(new_patches))
    indices = np.linspace(0, len(parent_bank) - 1, num=keep_parent, dtype=np.int64)
    retained = parent_bank[indices]
    return np.concatenate([retained, new_patches], axis=0).astype(np.float32)


def _compute_adaptation_plan(
    station: "Workstation",
    *,
    model_id: str,
    session: str,
    incident_id: int,
    assessment_id: int,
    image_sha256: str,
    max_new_patches: int = 32,
    features: Any = None,
) -> tuple[dict[str, Any], DensePatchMemory, DensePatchVisionModel]:
    bounded_k = max(1, min(int(max_new_patches), 128))
    with station.lock:
        if station.profile == "lab":
            raise RuntimeError("Lab 工作区不支持修改或派生生产视觉记忆库")
        if station.maintenance_busy:
            raise RuntimeError("存储维护进行中，请等待完成后再操作")
        if station.vision_catalog is None:
            raise RuntimeError("当前工作区未启用视觉模型目录")
        store = station.monitor.store
        catalog = station.vision_catalog

    with catalog.lock:
        parent_asset = deepcopy(catalog.assets.get(model_id))
        if parent_asset is None:
            raise ValueError("指定的父视觉模型尚未登记")
        if parent_asset.get("method") != PATCH_MEMORY_METHOD:
            raise AdaptationQualificationError(
                f"仅 {PATCH_MEMORY_METHOD} 支持免重训局部记忆库适配（当前方法：{parent_asset.get('method')}）"
            )
        parent_root = catalog.asset_path(model_id)

    with store.attachments.lifecycle.shared(), store.connect() as db:
        row = db.execute(
            "SELECT id, kind, payload FROM events WHERE session = ? AND id = ?",
            (session, incident_id),
        ).fetchone()
        if row is None:
            raise IncidentNotFoundError("Evidence event does not exist in this session")
        if row[1] != "incident":
            raise IncidentNotFoundError("Not an incident")
        incident_payload = json.loads(row[2])

        latest_row = db.execute(
            "SELECT e.id, e.payload FROM event_projection p "
            "JOIN events e ON e.id = p.event_id "
            "WHERE p.session = ? AND p.kind = 'incident_assessment' AND p.incident_id = ? "
            "ORDER BY p.event_id DESC LIMIT 1",
            (session, incident_id),
        ).fetchone()
        if latest_row is None:
            raise AdaptationQualificationError("事件尚未提交人工复核结论，禁止将未经核验图像写入记忆库")
        latest_id = int(latest_row[0])
        if latest_id != int(assessment_id):
            raise AdaptationConflictError(
                f"事件人工结论已更新（最新 #{latest_id}），请刷新核对后重新预览"
            )
        projected = project_assessment(json.loads(latest_row[1])) or {}
        if (
            projected.get("assessment_version") != 2
            or projected.get("outcome") != "false_alarm"
            or projected.get("product_verdict") != "ok"
        ):
            raise AdaptationQualificationError(
                "仅人工明确判定为良性误报（outcome=false_alarm 且 product_verdict=ok）的事件可用于正常记忆库适配"
            )

        png_bytes = read_incident_current_png(store, incident_payload.get("images"))

    actual_sha256 = hashlib.sha256(png_bytes).hexdigest()
    if actual_sha256 != image_sha256:
        raise AdaptationConflictError("事件冻结图像摘要与请求不一致，拒绝执行记忆库适配")

    decoded = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if decoded is None or decoded.shape != (480, 640, 3):
        raise ValueError("事件冻结图像无法解码为 640×480 BGR")

    detector = DensePatchVisionModel(parent_root, features=features)
    aligned, align_ev = (
        detector.aligner.align(decoded)
        if detector.aligner
        else (decoded, {"status": "disabled", "inliers": 0, "error": ""})
    )
    if aligned is None:
        raise AdaptationQualificationError(
            f"事件图像对位失败（{align_ev.get('error') or 'alignment_failed'}），拒绝将失配图像写入记忆库"
        )

    embedding = detector.features([aligned])[0]
    std_patches = detector._standardized_patches(embedding)
    _, heat_before = detector.model.predict(embedding)
    score_before = float(score_map(heat_before, detector.roi))
    threshold = float(detector.recipe["decision_threshold"])

    nearest = np.concatenate(
        [
            cdist(std_patches[i : i + 128], detector.model.bank, "euclidean").min(axis=1)
            for i in range(0, len(std_patches), 128)
        ]
    )
    if detector.roi is not None:
        roi_28 = cv2.resize(detector.roi.astype(np.uint8), (28, 28), interpolation=cv2.INTER_NEAREST).reshape(-1) > 0
        valid_idx = np.flatnonzero(roi_28)
    else:
        valid_idx = np.arange(len(std_patches), dtype=np.int64)

    cand_idx = valid_idx[nearest[valid_idx] > max(threshold * 0.70, 1e-4)]
    if cand_idx.size == 0:
        order = valid_idx[np.argsort(-nearest[valid_idx], kind="mergesort")]
        cand_idx = order[: min(8, len(order))]

    selected_patches = _greedy_diverse_select(std_patches[cand_idx], nearest[cand_idx], bounded_k)
    merged_bank = _merge_bounded_bank(detector.model.bank, selected_patches, max_bank=4096)

    adapted_memory = DensePatchMemory()
    adapted_memory.bank = merged_bank
    adapted_memory.center = detector.model.center.copy()
    adapted_memory.scale = detector.model.scale.copy()

    # Verify serialized NPZ stays strictly within DensePatchMemory 2 MiB uncompressed ceiling.
    with tempfile.TemporaryDirectory(prefix="spark-patch-preview-") as tmp:
        probe_npz = Path(tmp) / "memory_bank.npz"
        adapted_memory.save(probe_npz)
        load_patch_memory(probe_npz, dense=True)

    _, heat_after = adapted_memory.predict(embedding)
    score_after = float(score_map(heat_after, detector.roi))

    parent_bank_sha = hashlib.sha256(np.ascontiguousarray(detector.model.bank).tobytes()).hexdigest()
    preview_token = digest(
        {
            "parent_model_id": model_id,
            "parent_bank_sha256": parent_bank_sha,
            "session": session,
            "incident_id": int(incident_id),
            "assessment_id": int(assessment_id),
            "image_sha256": actual_sha256,
            "max_new_patches": bounded_k,
            "added_patches": int(len(selected_patches)),
        }
    )

    preview = {
        "parent_model_id": model_id,
        "parent_name": parent_asset["name"],
        "mode": detector.recipe["mode"],
        "decision_threshold": threshold,
        "session": session,
        "incident_id": int(incident_id),
        "assessment_id": int(assessment_id),
        "image_sha256": actual_sha256,
        "max_new_patches": bounded_k,
        "added_patches": int(len(selected_patches)),
        "bank_size_before": int(len(detector.model.bank)),
        "bank_size_after": int(len(merged_bank)),
        "score_before": round(score_before, 4),
        "is_ng_before": bool(score_before > threshold),
        "score_after": round(score_after, 4),
        "is_ng_after": bool(score_after > threshold),
        "preview_token": preview_token,
        "immutable_guarantee": "将生成全新模型资产目录与 model_id，原父版本保持只读不变并支持一键回滚",
    }
    return preview, adapted_memory, detector


def preview_memory_adaptation(
    station: "Workstation",
    *,
    model_id: str,
    session: str,
    incident_id: int,
    assessment_id: int,
    image_sha256: str,
    max_new_patches: int = 32,
    features: Any = None,
) -> dict[str, Any]:
    preview, _, _ = _compute_adaptation_plan(
        station,
        model_id=model_id,
        session=session,
        incident_id=incident_id,
        assessment_id=assessment_id,
        image_sha256=image_sha256,
        max_new_patches=max_new_patches,
        features=features,
    )
    return preview


def apply_memory_adaptation(
    station: "Workstation",
    *,
    model_id: str,
    name: str,
    session: str,
    incident_id: int,
    assessment_id: int,
    image_sha256: str,
    preview_token: str,
    max_new_patches: int = 32,
    note: str = "",
    actor: str = "local-admin",
    features: Any = None,
) -> dict[str, Any]:
    cleaned_name = name.strip()
    if not 1 <= len(cleaned_name) <= 100:
        raise ValueError("新候选视觉版本名称须为 1..100 字符")

    preview, adapted_memory, detector = _compute_adaptation_plan(
        station,
        model_id=model_id,
        session=session,
        incident_id=incident_id,
        assessment_id=assessment_id,
        image_sha256=image_sha256,
        max_new_patches=max_new_patches,
        features=features,
    )
    if preview["preview_token"] != preview_token:
        raise AdaptationConflictError("预览令牌已失效或事件／模型状态发生变化，请重新执行影响预览")

    adaptation_record = PatchMemoryAdaptationRecord(
        parent_model_id=model_id,
        session=session,
        incident_id=int(incident_id),
        assessment_id=int(assessment_id),
        image_sha256=image_sha256,
        added_patches=preview["added_patches"],
        bank_size_before=preview["bank_size_before"],
        bank_size_after=preview["bank_size_after"],
        score_before=preview["score_before"],
        score_after=preview["score_after"],
        actor=(actor or "local-admin").strip()[:200],
        note=note.strip()[:500],
    ).model_dump()

    station.begin_maintenance()
    try:
        # Re-verify latest assessment & parent asset inside the maintenance barrier
        # so a concurrent assessment update (e.g. changing false_alarm -> ng) cannot slip in!
        with station.lock:
            store = station.monitor.store
            catalog = station.vision_catalog
        with catalog.lock:
            if model_id not in catalog.assets:
                raise AdaptationConflictError("父视觉模型在适配期间被移除，请刷新后重试")
        with store.connect() as db:
            latest_row = db.execute(
                "SELECT e.id, e.payload FROM event_projection p "
                "JOIN events e ON e.id = p.event_id "
                "WHERE p.session = ? AND p.kind = 'incident_assessment' AND p.incident_id = ? "
                "ORDER BY p.event_id DESC LIMIT 1",
                (session, incident_id),
            ).fetchone()
        if latest_row is None or int(latest_row[0]) != int(assessment_id):
            raise AdaptationConflictError("事件人工结论在适配计算期间已变化，拒绝发布新记忆库版本")
        rechecked_proj = project_assessment(json.loads(latest_row[1])) or {}
        if (
            rechecked_proj.get("assessment_version") != 2
            or rechecked_proj.get("outcome") != "false_alarm"
            or rechecked_proj.get("product_verdict") != "ok"
        ):
            raise AdaptationQualificationError("最新人工结论已不再是良性误报（false_alarm + ok），拒绝写入记忆库")

        with tempfile.TemporaryDirectory(prefix="spark-patch-adapt-") as tmp:
            export_dir = Path(tmp) / "adapted-asset"
            export_patch_memory_asset(
                destination=export_dir,
                memory=adapted_memory,
                reference_bgr=detector.reference,
                weights_path=detector.root / "weights.pth",
                mode=detector.recipe["mode"],
                decision_threshold=detector.recipe["decision_threshold"],
                roi_mask=detector.roi,
                software=detector.recipe["software"],
                parent_model_id=model_id,
                adaptation=adaptation_record,
            )
            new_asset = station.vision_catalog.register(export_dir, cleaned_name)

        station.monitor.store.append(
            session,
            "vision_memory_adapted",
            time.time(),
            {
                "incident_id": int(incident_id),
                "assessment_id": int(assessment_id),
                "parent_model_id": model_id,
                "new_model_id": new_asset["id"],
                "new_model_name": new_asset["name"],
                "added_patches": preview["added_patches"],
                "bank_size_before": preview["bank_size_before"],
                "bank_size_after": preview["bank_size_after"],
                "score_before": preview["score_before"],
                "score_after": preview["score_after"],
                "actor": adaptation_record["actor"],
                "note": adaptation_record["note"],
            },
        )
    finally:
        station.end_maintenance()

    return {
        "asset": new_asset,
        "parent_model_id": model_id,
        "rollback_target_model_id": model_id,
        "preview": preview,
    }


def rollback_vision_model(
    station: "Workstation",
    *,
    model_id: str,
    timeout_seconds: float = 2.0,
) -> dict[str, Any]:
    """Explicitly switch runtime back to a derived asset's immutable `parent_model_id`."""
    with station.lock:
        if station.profile == "lab":
            raise RuntimeError("Lab 工作区不支持切换生产视觉运行时")
        if station.vision_catalog is None:
            raise RuntimeError("当前工作区未启用视觉模型目录")
        catalog = station.vision_catalog

    with catalog.lock:
        asset = deepcopy(catalog.assets.get(model_id))
        if asset is None:
            raise ValueError("指定的视觉模型版本尚未登记")
        parent_id = asset.get("parent_model_id")
        if not parent_id:
            raise ValueError("该视觉模型为初始根版本，没有可回滚的父版本")
        if parent_id not in catalog.assets:
            raise ValueError("父视觉模型不在当前可用目录中（若在回收区请先恢复）")
        parent_root = catalog.asset_path(parent_id)

    runtime_state = station.connect_vision(parent_root, timeout_seconds, parent_id)
    return {
        "rolled_back_from": model_id,
        "active_model_id": parent_id,
        "vision_runtime": runtime_state,
    }
