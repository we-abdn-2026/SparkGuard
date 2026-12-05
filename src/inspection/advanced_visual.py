"""Wave 7 geometric ROI crop and stratified shrinkage/quantile PaDiM candidate (`stratified-shrinkage-padim-v1`).

Slices 33 & 34 introduce an additive `schema_version = 4` visual detector candidate without
modifying frozen v1 (`padim-resnet18-v1`), v2 (`frozen-padim-v1`), or v3 (`dense-patch-memory-v1`):
1. Configurable rectangle or polygon geometric ROI cropping at native 640x480 sensor resolution
   before resizing to 224x224 (preventing sub-millimeter detail loss from full-frame downsampling),
   with exact coordinate re-projection back to 640x480 frame space for `spatial_evidence` & `heatmap`.
2. Deterministic stratified ResNet18 channel selection across `layer1` (24), `layer2` (36), and
   `layer3` (40) = 100 channels so shallow high-frequency scratches/solder defects are not starved.
3. Diagonal covariance shrinkage (`shrinkage_alpha` or automatic trace-scaled shrinkage) for
   small-sample numerical stability, optional local illumination/feature normalization, and robust
   `p995` / `topk_mean` score aggregation.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from typing import Any, Literal

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.ndimage import gaussian_filter

from src.acquisition import write_json
from src.datasets import digest, file_digest
from src.inspection import vision_model
from src.inspection.alignment import PoseAligner
from src.inspection.padim import PaDiM, ResNetFeatures
from src.inspection.spatial_evidence import (
    _precompute_padim_subspace_precisions,
    extract_spatial_evidence,
    render_heatmap_overlay_png,
)

ADVANCED_VISUAL_METHOD = "stratified-shrinkage-padim-v1"
ADVANCED_VISUAL_MODES = ("raw", "aligned", "roi_crop", "aligned_roi_crop")
ADVANCED_VISUAL_CORE_FILES = (
    "src/inspection/padim.py",
    "src/inspection/alignment.py",
    "src/inspection/methods.py",
    "src/inspection/advanced_visual.py",
)
ALLOWED_ASSET_FILES = frozenset({"weights.pth", "statistics.npz", "reference.png", "roi.png"})
REQUIRED_ASSET_FILES = frozenset({"weights.pth", "statistics.npz", "reference.png"})
SOFTWARE_PACKAGES = ("numpy", "scipy", "opencv-python-headless", "torch", "torchvision")

STRATIFIED_SEED = 202607
STRATIFIED_COUNTS = (24, 36, 40)  # layer1 (64), layer2 (128), layer3 (256) -> 100 total
FRAME_WIDTH = 640
FRAME_HEIGHT = 480
MODEL_INPUT_SIZE = 224


def stratified_channel_indices(seed: int = STRATIFIED_SEED) -> np.ndarray:
    """Select 100 deterministic channels stratified across ResNet18 layer1/layer2/layer3."""
    rng = np.random.default_rng(seed)
    c1 = np.sort(rng.choice(np.arange(0, 64, dtype=np.int64), STRATIFIED_COUNTS[0], replace=False))
    c2 = np.sort(rng.choice(np.arange(64, 192, dtype=np.int64), STRATIFIED_COUNTS[1], replace=False))
    c3 = np.sort(rng.choice(np.arange(192, 448, dtype=np.int64), STRATIFIED_COUNTS[2], replace=False))
    return np.concatenate([c1, c2, c3]).astype(np.int64)


def current_advanced_visual_software() -> dict[str, str]:
    resolved: dict[str, str] = {}
    for package in SOFTWARE_PACKAGES:
        try:
            resolved[package] = version(package)
        except PackageNotFoundError as exc:
            raise RuntimeError(
                f"缺少视觉运行依赖 {package}，请按诊断页的安装指引准备环境"
            ) from exc
    return resolved


def check_advanced_visual_dependencies(recipe: dict[str, Any]) -> None:
    software = recipe.get("software")
    if not isinstance(software, dict) or set(software) != set(SOFTWARE_PACKAGES):
        raise ValueError("分层视觉配方依赖清单不完整")
    for package, expected in software.items():
        try:
            actual = version(package)
        except PackageNotFoundError as exc:
            raise RuntimeError("缺少视觉依赖，请按诊断页的安装指引准备环境") from exc
        if actual != expected:
            raise ValueError(f"分层视觉配方依赖版本不匹配：{package} 需要 {expected}，当前 {actual}")


def advanced_visual_method_digest() -> str:
    return digest(
        {
            "protocol": "stratified-shrinkage-padim-v1-core-1",
            "stratified_counts": list(STRATIFIED_COUNTS),
            "stratified_seed": STRATIFIED_SEED,
            "files": {name: file_digest(vision_model.ROOT / name) for name in ADVANCED_VISUAL_CORE_FILES},
        }
    )


def _checked_asset_file(root: Path, relative: str, maximum: int) -> Path:
    rel = PurePosixPath(relative)
    if rel.is_absolute() or ".." in rel.parts or "\\" in relative or len(rel.parts) != 1:
        raise ValueError("分层视觉配方文件路径越界")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("分层视觉配方文件缺失、越界或过大")
    return path


class GeometricRoiSpec(BaseModel):
    """Configurable rectangle or polygon ROI in 640x480 frame/aligned coordinates."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    kind: Literal["rect", "polygon"]
    rect: tuple[int, int, int, int] | None = None
    polygon: list[tuple[int, int]] | None = Field(default=None, min_length=3, max_length=32)

    @model_validator(mode="after")
    def _validate_geometry(self) -> "GeometricRoiSpec":
        if self.kind == "rect":
            if self.rect is None or self.polygon is not None:
                raise ValueError("矩形几何 ROI 必须仅提供 rect=[x, y, width, height]")
            if any(isinstance(v, bool) for v in self.rect):
                raise ValueError("矩形几何 ROI 坐标必须为整数")
            x, y, w, h = (int(v) for v in self.rect)
            if (
                x < 0
                or y < 0
                or w < 32
                or h < 32
                or x + w > FRAME_WIDTH
                or y + h > FRAME_HEIGHT
            ):
                raise ValueError("矩形几何 ROI 超出 640×480 边界或小于最小尺寸 32×32")
        else:
            if self.polygon is None or self.rect is not None:
                raise ValueError("多边形几何 ROI 必须仅提供 polygon 顶点列表")
            pts_list: list[tuple[int, int]] = []
            for pt in self.polygon:
                if len(pt) != 2 or isinstance(pt[0], bool) or isinstance(pt[1], bool):
                    raise ValueError("多边形几何 ROI 顶点格式无效")
                px, py = int(pt[0]), int(pt[1])
                if not (0 <= px <= FRAME_WIDTH and 0 <= py <= FRAME_HEIGHT):
                    raise ValueError("多边形几何 ROI 顶点超出 640×480 边界")
                pts_list.append((px, py))
            xs = [p[0] for p in pts_list]
            ys = [p[1] for p in pts_list]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            if (x1 - x0) < 32 or (y1 - y0) < 32:
                raise ValueError("多边形几何 ROI 外接包络小于最小尺寸 32×32")
            canvas = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), dtype=np.uint8)
            cv2.fillPoly(canvas, [np.asarray(pts_list, dtype=np.int32)], 1)
            if int(np.count_nonzero(canvas)) < 512:
                raise ValueError("多边形几何 ROI 有效像素面积过小（需至少 512 像素）")
        return self

    def bounding_box(self) -> tuple[int, int, int, int]:
        """Return `(x, y, w, h)` clamped within `640x480` with `w >= 32, h >= 32`."""
        if self.kind == "rect" and self.rect is not None:
            return tuple(int(v) for v in self.rect)  # type: ignore[return-value]
        assert self.polygon is not None
        xs = [int(p[0]) for p in self.polygon]
        ys = [int(p[1]) for p in self.polygon]
        x0 = max(0, min(xs))
        y0 = max(0, min(ys))
        x1 = min(FRAME_WIDTH, max(xs))
        y1 = min(FRAME_HEIGHT, max(ys))
        return (x0, y0, x1 - x0, y1 - y0)

    def crop_mask_224(self) -> np.ndarray:
        """Return `(224, 224)` bool mask inside the cropped bounding box."""
        if self.kind == "rect":
            return np.ones((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=bool)
        assert self.polygon is not None
        x0, y0, w, h = self.bounding_box()
        crop_canvas = np.zeros((h, w), dtype=np.uint8)
        shifted = np.asarray([(int(px) - x0, int(py) - y0) for px, py in self.polygon], dtype=np.int32)
        cv2.fillPoly(crop_canvas, [shifted], 255)
        resized = cv2.resize(
            crop_canvas,
            (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE),
            interpolation=cv2.INTER_NEAREST,
        )
        return resized > 0

    def frame_mask_640x480(self) -> np.ndarray:
        """Return `(480, 640)` bool mask in aligned/raw 640x480 frame coordinates."""
        canvas = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), dtype=np.uint8)
        if self.kind == "rect":
            x, y, w, h = self.bounding_box()
            canvas[y : y + h, x : x + w] = 255
        else:
            assert self.polygon is not None
            pts = np.asarray(self.polygon, dtype=np.int32)
            cv2.fillPoly(canvas, [pts], 255)
        return canvas > 0


def extract_roi_crop_224(
    image_bgr: np.ndarray,
    geometric_roi: GeometricRoiSpec | None,
    *,
    neutral_bgr: np.ndarray | None = None,
) -> np.ndarray:
    """Crop native-resolution geometric ROI (if configured) and resize to `(224, 224, 3)` BGR."""
    if geometric_roi is None:
        return cv2.resize(image_bgr, (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), interpolation=cv2.INTER_AREA)

    x, y, w, h = geometric_roi.bounding_box()
    crop = image_bgr[y : y + h, x : x + w]
    interp = cv2.INTER_AREA if (w >= MODEL_INPUT_SIZE and h >= MODEL_INPUT_SIZE) else cv2.INTER_LINEAR
    resized = cv2.resize(crop, (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), interpolation=interp)

    if geometric_roi.kind == "polygon":
        mask_224 = geometric_roi.crop_mask_224()
        if neutral_bgr is not None and neutral_bgr.shape == (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE, 3):
            resized = np.where(mask_224[:, :, None], resized, neutral_bgr)
        else:
            mean_color = np.round(resized[mask_224].mean(axis=0)).astype(np.uint8) if np.any(mask_224) else np.zeros(3, dtype=np.uint8)
            resized = np.where(mask_224[:, :, None], resized, mean_color[None, None, :])
    return resized


def apply_local_illumination_norm(
    crop_224: np.ndarray,
    mode: Literal["none", "roi_luma", "clahe_luma"],
    *,
    reference_crop_224: np.ndarray | None = None,
    active_mask_224: np.ndarray | None = None,
) -> np.ndarray:
    """Normalize local brightness/contrast on `(224, 224, 3)` BGR crop without altering hue."""
    if mode == "none":
        return crop_224

    lab = cv2.cvtColor(crop_224, cv2.COLOR_BGR2LAB)
    l_chan = lab[:, :, 0]

    if mode == "clahe_luma":
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
        lab[:, :, 0] = clahe.apply(l_chan)
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    # mode == "roi_luma": affine L-channel alignment toward frozen reference ROI statistics
    if reference_crop_224 is None or reference_crop_224.shape != crop_224.shape:
        return crop_224
    ref_lab = cv2.cvtColor(reference_crop_224, cv2.COLOR_BGR2LAB)
    ref_l = ref_lab[:, :, 0].astype(np.float32)
    cur_l = l_chan.astype(np.float32)
    mask = (
        active_mask_224
        if (active_mask_224 is not None and active_mask_224.shape == cur_l.shape and np.any(active_mask_224))
        else np.ones_like(cur_l, dtype=bool)
    )
    cur_mean = float(cur_l[mask].mean())
    ref_mean = float(ref_l[mask].mean())
    cur_std = float(cur_l[mask].std())
    ref_std = float(ref_l[mask].std())
    gain = float(np.clip(ref_std / max(cur_std, 4.0), 0.5, 2.0))
    aligned_l = np.clip((cur_l - cur_mean) * gain + ref_mean, 0.0, 255.0).astype(np.uint8)
    lab[:, :, 0] = aligned_l
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def normalize_feature_embedding(
    embedding: np.ndarray,
    mode: Literal["none", "l2"],
) -> np.ndarray:
    """Apply optional per-location L2 feature normalization across channel axis."""
    arr = np.asarray(embedding, dtype=np.float32)
    if mode == "none":
        return arr
    norms = np.maximum(np.linalg.norm(arr, axis=-1, keepdims=True), 1e-6)
    return (arr / norms).astype(np.float32)


def aggregate_anomaly_scores(
    anomaly_map: np.ndarray,
    *,
    active_mask: np.ndarray | None = None,
    aggregation: Literal["max", "p995", "topk_mean"] = "p995",
    topk_fraction: float = 0.01,
) -> float:
    """Aggregate `(224, 224)` anomaly map into scalar anomaly score with outlier robustness."""
    values = (
        anomaly_map[active_mask]
        if (active_mask is not None and np.any(active_mask))
        else anomaly_map.ravel()
    )
    if values.size == 0:
        raise ValueError("有效视觉评估区域为空")
    if aggregation == "max":
        return float(np.max(values))
    if aggregation == "p995":
        return float(np.percentile(values, 99.5))
    k = max(1, min(int(round(values.size * float(topk_fraction))), values.size))
    top_vals = np.partition(values, values.size - k)[values.size - k :]
    return float(np.mean(top_vals))


def project_crop_map_to_frame(
    anomaly_map_224: np.ndarray,
    *,
    geometric_roi: GeometricRoiSpec | None,
    active_mask_224: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Project `(224, 224)` model anomaly map & active mask into `(480, 640)` aligned/raw canvas."""
    if geometric_roi is None:
        return anomaly_map_224, active_mask_224

    x, y, w, h = geometric_roi.bounding_box()
    canvas_map = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), dtype=np.float32)
    canvas_roi = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), dtype=bool)

    crop_map = cv2.resize(
        np.maximum(anomaly_map_224.astype(np.float32, copy=False), 0.0),
        (w, h),
        interpolation=cv2.INTER_LINEAR,
    )
    if active_mask_224 is not None:
        crop_roi = (
            cv2.resize(
                active_mask_224.astype(np.uint8),
                (w, h),
                interpolation=cv2.INTER_NEAREST,
            )
            > 0
        )
    else:
        crop_roi = np.ones((h, w), dtype=bool)

    if geometric_roi.kind == "polygon":
        poly_frame = geometric_roi.frame_mask_640x480()
        crop_roi = crop_roi & poly_frame[y : y + h, x : x + w]

    canvas_map[y : y + h, x : x + w] = np.where(crop_roi, crop_map, 0.0)
    canvas_roi[y : y + h, x : x + w] = crop_roi
    return canvas_map, canvas_roi


class StratifiedResNetFeatures(ResNetFeatures):
    """ResNet18 spatial feature extractor using 100 stratified channels across layer1/2/3."""

    def __init__(self, weights: Path, expected_sha256: str):
        super().__init__(weights, expected_sha256)
        self.channels = stratified_channel_indices(STRATIFIED_SEED)


class ShrinkagePaDiM(PaDiM):
    """Spatial Gaussian model with convex diagonal/trace covariance shrinkage for small samples."""

    def fit_shrunk(
        self,
        embeddings: np.ndarray,
        *,
        shrinkage: Literal["auto", "fixed"] = "auto",
        shrinkage_alpha: float = 0.15,
    ) -> None:
        arr = np.asarray(embeddings, dtype=np.float32)
        if arr.ndim != 4 or len(arr) < 8 or not np.isfinite(arr).all():
            raise ValueError("分层收缩 PaDiM 需要至少 8 张正常图像的有限空间特征")
        n_samples, h, w, d = arr.shape
        self.mean = arr.mean(axis=0)
        centered = (arr - self.mean).astype(np.float64)
        sample_cov = np.einsum("nhwd,nhwe->hwde", centered, centered, optimize=True) / max(n_samples - 1, 1)
        eye = np.eye(d, dtype=np.float64)

        if shrinkage == "auto":
            # Oracle Approximating Shrinkage (OAS) per spatial cell toward scaled identity (tr(S)/d)*I
            tr_s = np.trace(sample_cov, axis1=-2, axis2=-1)  # (H, W)
            tr_s2 = np.einsum("hwde,hwed->hw", sample_cov, sample_cov, optimize=True)
            mu = np.maximum(tr_s / max(d, 1), 0.01)
            if d == 1:
                alpha = np.full((h, w), 0.10, dtype=np.float64)
            else:
                num = (1.0 - 2.0 / d) * tr_s2 + tr_s * tr_s
                den = (n_samples + 1.0 - 2.0 / d) * (tr_s2 - (tr_s * tr_s) / d)
                raw_alpha = np.where(np.abs(den) > 1e-12, num / np.where(np.abs(den) > 1e-12, den, 1.0), 1.0)
                alpha = np.clip(raw_alpha, 0.02, 0.95)
            target = mu[:, :, None, None] * eye[None, None, :, :]
            shrunk = (1.0 - alpha[:, :, None, None]) * sample_cov + alpha[:, :, None, None] * target
        else:
            alpha_f = float(np.clip(shrinkage_alpha, 0.01, 1.0))
            diag_vals = np.maximum(np.diagonal(sample_cov, axis1=-2, axis2=-1), 0.01)
            diag_target = np.zeros_like(sample_cov)
            idx = np.arange(d)
            diag_target[:, :, idx, idx] = diag_vals
            shrunk = (1.0 - alpha_f) * sample_cov + alpha_f * diag_target

        shrunk += 1e-4 * eye[None, None, :, :]
        shrunk = 0.5 * (shrunk + shrunk.swapaxes(-1, -2))
        self.precision = np.linalg.inv(shrunk).astype(np.float32)
        self.precision = (0.5 * (self.precision + self.precision.swapaxes(-1, -2))).astype(np.float32)


class SplitIsolationRecord(BaseModel):
    """Cryptographic proof that normal fit frames and threshold calibration frames are disjoint."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    train_count: int = Field(ge=8, le=10000, strict=True)
    calibration_count: int = Field(ge=2, le=10000, strict=True)
    train_digests_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    calibration_digests_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def _disjoint_sets(self) -> "SplitIsolationRecord":
        if self.train_digests_sha256 == self.calibration_digests_sha256:
            raise ValueError("训练集与标定集摘要集合不能相同")
        return self


class StratifiedVisualRecipe(BaseModel):
    """Immutable recipe schema (`schema_version = 4`) for `stratified-shrinkage-padim-v1`."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal[4]
    method: Literal["stratified-shrinkage-padim-v1"]
    method_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    weights_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mode: Literal["raw", "aligned", "roi_crop", "aligned_roi_crop"]
    geometric_roi: GeometricRoiSpec | None = None
    illumination_norm: Literal["none", "roi_luma", "clahe_luma"] = "none"
    feature_norm: Literal["none", "l2"] = "none"
    shrinkage_mode: Literal["auto", "fixed"] = "auto"
    shrinkage_alpha: float = Field(default=0.15, ge=0.01, le=1.0, strict=True)
    aggregation: Literal["max", "p995", "topk_mean"] = "p995"
    topk_fraction: float = Field(default=0.01, ge=0.001, le=0.20, strict=True)
    decision_threshold: float = Field(ge=0.0, strict=True)
    split_isolation: SplitIsolationRecord
    files: dict[str, str]
    software: dict[str, str]

    @model_validator(mode="after")
    def _validate_recipe(self) -> "StratifiedVisualRecipe":
        file_keys = set(self.files.keys())
        if not REQUIRED_ASSET_FILES.issubset(file_keys) or not file_keys.issubset(ALLOWED_ASSET_FILES):
            raise ValueError("分层视觉配方文件清单无效")
        if set(self.software.keys()) != set(SOFTWARE_PACKAGES) or any(
            not isinstance(v, str) or not v.strip() for v in self.software.values()
        ):
            raise ValueError("分层视觉配方运行依赖清单无效")
        for checksum in self.files.values():
            if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
                raise ValueError("分层视觉配方文件摘要格式无效")
        needs_roi = self.mode in ("roi_crop", "aligned_roi_crop")
        if needs_roi and self.geometric_roi is None:
            raise ValueError("roi_crop / aligned_roi_crop 模式必须配置 geometric_roi")
        if not needs_roi and self.geometric_roi is not None:
            raise ValueError("raw / aligned 模式不得携带 geometric_roi，请改用 roi_crop 或 aligned_roi_crop")
        return self


def advanced_visual_required_files(recipe: dict[str, Any]) -> tuple[str, ...]:
    return ("recipe.json", *sorted(recipe["files"]))


def validated_advanced_visual_asset(root: Path | str) -> tuple[Path, dict[str, Any]]:
    resolved_root = Path(root).expanduser().resolve()
    recipe_path = _checked_asset_file(resolved_root, "recipe.json", 128 * 1024)
    recipe = StratifiedVisualRecipe.model_validate_json(recipe_path.read_bytes()).model_dump()

    if (
        recipe["method_sha256"] != advanced_visual_method_digest()
        or recipe["weights_sha256"] != vision_model.WEIGHTS_SHA256
        or recipe["files"]["weights.pth"] != vision_model.WEIGHTS_SHA256
    ):
        raise ValueError("分层视觉配方方法版本或官方权重身份不匹配，请重新导出配方")

    limits = {
        "weights.pth": 64 * 1024**2,
        "statistics.npz": 140 * 1024**2,
        "reference.png": 4 * 1024**2,
        "roi.png": 4 * 1024**2,
    }
    for name, expected_sha in recipe["files"].items():
        path = _checked_asset_file(resolved_root, name, limits[name])
        if file_digest(path) != expected_sha:
            raise ValueError(f"分层视觉配方文件摘要不匹配：{name}")

    ShrinkagePaDiM.load(resolved_root / "statistics.npz")
    reference = cv2.imread(str(resolved_root / "reference.png"))
    if reference is None or reference.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3):
        raise ValueError("分层视觉参考图像必须为 640×480 BGR")

    geom_spec = (
        GeometricRoiSpec.model_validate(recipe["geometric_roi"])
        if recipe.get("geometric_roi") is not None
        else None
    )
    active_mask = geom_spec.crop_mask_224() if geom_spec is not None else np.ones((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=bool)

    if "roi.png" in recipe["files"]:
        roi_raw = cv2.imread(str(resolved_root / "roi.png"), cv2.IMREAD_GRAYSCALE)
        if roi_raw is None or roi_raw.shape != (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE) or not (roi_raw > 0).any():
            raise ValueError("分层视觉 ROI 掩码必须为非空 224×224 单通道图像")
        if not np.any(active_mask & (roi_raw > 0)):
            raise ValueError("几何裁剪区域与 224×224 ROI 掩码交集为空")

    return resolved_root, recipe


class StratifiedShrinkageVisionModel:
    """Production runtime detector for `stratified-shrinkage-padim-v1` (`schema_version = 4`)."""

    def __init__(self, root: Path | str, features: Any = None):
        resolved_root, self.recipe = validated_advanced_visual_asset(root)
        self.root = resolved_root
        if features is None:
            check_advanced_visual_dependencies(self.recipe)

        self.model: ShrinkagePaDiM = ShrinkagePaDiM.load(resolved_root / "statistics.npz")
        if features is None and self.model.mean.shape[-1] != 100:
            raise ValueError("分层收缩 PaDiM 模型统计必须包含 100 维空间特征通道")

        reference = cv2.imread(str(resolved_root / "reference.png"))
        if reference is None or reference.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3):
            raise ValueError("视觉参考图像无效")
        self.reference = reference
        self.reference_gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY)

        self.uses_alignment = self.recipe["mode"] in ("aligned", "aligned_roi_crop")
        self.aligner = PoseAligner(reference) if self.uses_alignment else None
        self.geometric_roi = (
            GeometricRoiSpec.model_validate(self.recipe["geometric_roi"])
            if self.recipe.get("geometric_roi") is not None
            else None
        )

        geom_mask_224 = (
            self.geometric_roi.crop_mask_224()
            if self.geometric_roi is not None
            else np.ones((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=bool)
        )
        file_roi_224 = (
            (cv2.imread(str(resolved_root / "roi.png"), cv2.IMREAD_GRAYSCALE) > 0)
            if "roi.png" in self.recipe["files"]
            else None
        )
        if file_roi_224 is not None:
            self.active_mask_224: np.ndarray | None = geom_mask_224 & file_roi_224
        elif self.geometric_roi is not None and self.geometric_roi.kind == "polygon":
            self.active_mask_224 = geom_mask_224
        else:
            self.active_mask_224 = None

        self.reference_crop_224 = extract_roi_crop_224(reference, self.geometric_roi)
        self.features = features or StratifiedResNetFeatures(
            resolved_root / "weights.pth",
            vision_model.WEIGHTS_SHA256,
        )
        self.id = digest(self.recipe)
        self.producer = {
            "name": "StratifiedShrinkagePaDiM ResNet18",
            "version": self.id,
            "provenance": "upstream",
            "score_semantics": "anomaly_score",
            "decision_threshold": self.recipe["decision_threshold"],
        }

        channels = getattr(self.features, "channels", None)
        if channels is None:
            channels = getattr(self.features, "channel_indices", None)
        self._subspace_blocks = (
            _precompute_padim_subspace_precisions(self.model, np.asarray(channels, dtype=np.int64))
            if channels is not None and len(channels) == int(self.model.mean.shape[-1])
            else None
        )
        self._last_spatial_inputs: dict[str, Any] | None = None

    def _compute_layer_scores(self, embedding: np.ndarray) -> dict[str, float | None]:
        if self._subspace_blocks is None:
            return {"shallow_score": None, "deep_score": None}
        (s_idx, s_mean, s_prec), (d_idx, d_mean, d_prec) = self._subspace_blocks
        diff_s = embedding[:, :, s_idx] - s_mean
        dist_s = np.sqrt(
            np.maximum(0.0, np.einsum("hwd,hwde,hwe->hw", diff_s, s_prec, diff_s, optimize=True))
        )
        map_s = gaussian_filter(
            cv2.resize(dist_s, (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), interpolation=cv2.INTER_LINEAR),
            sigma=4,
        )
        diff_d = embedding[:, :, d_idx] - d_mean
        dist_d = np.sqrt(
            np.maximum(0.0, np.einsum("hwd,hwde,hwe->hw", diff_d, d_prec, diff_d, optimize=True))
        )
        map_d = gaussian_filter(
            cv2.resize(dist_d, (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), interpolation=cv2.INTER_LINEAR),
            sigma=4,
        )
        s_score = aggregate_anomaly_scores(
            map_s,
            active_mask=self.active_mask_224,
            aggregation=self.recipe["aggregation"],
            topk_fraction=self.recipe["topk_fraction"],
        )
        d_score = aggregate_anomaly_scores(
            map_d,
            active_mask=self.active_mask_224,
            aggregation=self.recipe["aggregation"],
            topk_fraction=self.recipe["topk_fraction"],
        )
        return {"shallow_score": s_score, "deep_score": d_score}

    def predict(self, frame: np.ndarray) -> dict[str, Any]:
        self._last_spatial_inputs = None
        if (
            not isinstance(frame, np.ndarray)
            or frame.dtype != np.uint8
            or frame.ndim != 3
            or frame.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3)
        ):
            raise ValueError("分层视觉模型输入必须为 640×480 uint8 BGR 图像")

        if self.aligner is not None:
            aligned_img, align_ev = self.aligner.align(frame)
            if aligned_img is None:
                return {
                    "status": "error",
                    "error": str(align_ev.get("error") or "视觉配准不足，拒绝使用未对齐图像"),
                    "alignment": align_ev,
                }
            working_frame = aligned_img
            alignment_for_spatial: dict[str, Any] | None = align_ev
        else:
            working_frame = frame
            align_ev = {"status": "disabled", "inliers": 0, "error": ""}
            alignment_for_spatial = None
        crop_224 = extract_roi_crop_224(
            working_frame,
            self.geometric_roi,
            neutral_bgr=self.reference_crop_224,
        )
        norm_crop_224 = apply_local_illumination_norm(
            crop_224,
            self.recipe["illumination_norm"],
            reference_crop_224=self.reference_crop_224,
            active_mask_224=self.active_mask_224,
        )
        raw_embedding = self.features([norm_crop_224])[0]
        embedding = normalize_feature_embedding(raw_embedding, self.recipe["feature_norm"])
        _, anomaly_map_224 = self.model.predict(embedding)
        score = aggregate_anomaly_scores(
            anomaly_map_224,
            active_mask=self.active_mask_224,
            aggregation=self.recipe["aggregation"],
            topk_fraction=self.recipe["topk_fraction"],
        )
        if not math.isfinite(score) or score < 0.0:
            raise ValueError("分层视觉模型输出非有限或负异常分数")

        self._last_spatial_inputs = {
            "anomaly_map_224": anomaly_map_224,
            "alignment": alignment_for_spatial,
            "embedding": embedding,
        }
        threshold = float(self.recipe["decision_threshold"])
        return {
            "status": "ok",
            "detected": True,
            "confidence": None,
            "anomaly_score": score,
            "is_ng": score > threshold,
            "defect_types": [],
            "error": "",
            "alignment": align_ev,
        }

    def pop_last_spatial(
        self,
        frame: np.ndarray | None = None,
        prediction: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Consume cached spatial outputs for `SpatialModelTap` with exact 640x480 re-projection."""
        cached = self._last_spatial_inputs
        self._last_spatial_inputs = None
        if cached is None:
            return None

        anomaly_map_224 = cached["anomaly_map_224"]
        alignment = cached["alignment"]
        embedding = cached["embedding"]
        threshold = float(self.recipe["decision_threshold"])

        projected_map, projected_roi = project_crop_map_to_frame(
            anomaly_map_224,
            geometric_roi=self.geometric_roi,
            active_mask_224=self.active_mask_224,
        )
        layer_scores = self._compute_layer_scores(embedding)
        evidence, mask_56 = extract_spatial_evidence(
            projected_map,
            threshold=threshold,
            roi_mask=projected_roi,
            reference_gray=self.reference_gray,
            alignment=alignment,
            layer_scores=layer_scores,
            source_kind="local_visual",
            provenance=str(self.producer.get("provenance") or "upstream"),
        )
        heatmap_png = render_heatmap_overlay_png(
            projected_map,
            threshold=threshold,
            roi_mask=projected_roi,
            alignment=alignment,
        )
        return {
            "spatial_evidence": evidence,
            "mask_56": mask_56,
            "heatmap_png": heatmap_png,
        }


def fit_and_export_stratified_visual_asset(
    normal_frames: list[np.ndarray],
    calibration_frames: list[np.ndarray],
    weights_path: Path | str,
    destination: Path | str,
    *,
    reference_frame: np.ndarray | None = None,
    mode: Literal["raw", "aligned", "roi_crop", "aligned_roi_crop"] = "raw",
    geometric_roi: GeometricRoiSpec | dict[str, Any] | None = None,
    roi_mask_224: np.ndarray | None = None,
    illumination_norm: Literal["none", "roi_luma", "clahe_luma"] = "none",
    feature_norm: Literal["none", "l2"] = "none",
    shrinkage_mode: Literal["auto", "fixed"] = "auto",
    shrinkage_alpha: float = 0.15,
    aggregation: Literal["max", "p995", "topk_mean"] = "p995",
    topk_fraction: float = 0.01,
    calibration_quantile: float = 0.99,
    train_sample_ids: list[str] | None = None,
    calibration_sample_ids: list[str] | None = None,
    features: Any = None,
    software_override: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Fit normal-only `ShrinkagePaDiM` with strict calibration split isolation and export asset."""
    out_dir = Path(destination).expanduser().resolve()
    if out_dir.exists():
        raise FileExistsError(f"目标视觉资产目录已存在，拒绝覆盖既有封存资产：{out_dir}")
    if len(normal_frames) < 8:
        raise ValueError("拟合分层收缩 PaDiM 至少需要 8 张正常训练图像")
    if len(calibration_frames) < 2:
        raise ValueError("阈值标定至少需要 2 张独立正常校准图像（禁止复用训练集）")
    if train_sample_ids is not None and len(train_sample_ids) != len(normal_frames):
        raise ValueError("train_sample_ids 长度必须与 normal_frames 一致")
    if calibration_sample_ids is not None and len(calibration_sample_ids) != len(calibration_frames):
        raise ValueError("calibration_sample_ids 长度必须与 calibration_frames 一致")
    if train_sample_ids is not None and calibration_sample_ids is not None:
        if set(train_sample_ids) & set(calibration_sample_ids):
            raise ValueError("训练集与阈值标定集的根样本身份重叠，违反独立标定隔离原则")

    import hashlib as _hashlib

    def _frame_sha256(arr: Any, idx: int, split_name: str) -> str:
        if (
            not isinstance(arr, np.ndarray)
            or arr.dtype != np.uint8
            or arr.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3)
        ):
            raise ValueError(f"{split_name}第 {idx} 张图像不是 640×480 uint8 BGR")
        return _hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()

    train_digests = [_frame_sha256(f, i, "训练集") for i, f in enumerate(normal_frames)]
    calib_digests = [_frame_sha256(f, i, "标定集") for i, f in enumerate(calibration_frames)]
    if set(train_digests) & set(calib_digests):
        raise ValueError("训练集与阈值标定集存在相同图像像素，禁止复用训练样本标定阈值")

    weights_file = Path(weights_path).expanduser().resolve()
    if file_digest(weights_file) != vision_model.WEIGHTS_SHA256:
        raise ValueError("官方 ResNet18 权重摘要不匹配")

    ref_img = reference_frame if reference_frame is not None else normal_frames[0]
    if ref_img is None or ref_img.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3):
        raise ValueError("参考图像必须为 640×480 BGR")

    geom_spec = (
        GeometricRoiSpec.model_validate(geometric_roi)
        if geometric_roi is not None
        else None
    )
    uses_alignment = mode in ("aligned", "aligned_roi_crop")
    aligner = PoseAligner(ref_img) if uses_alignment else None
    ref_crop_224 = extract_roi_crop_224(ref_img, geom_spec)

    geom_mask = (
        geom_spec.crop_mask_224()
        if geom_spec is not None
        else np.ones((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=bool)
    )
    if roi_mask_224 is not None:
        if roi_mask_224.shape != (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE) or not np.any(roi_mask_224 > 0):
            raise ValueError("224×224 ROI 掩码尺寸或有效像素无效")
        active_mask_224: np.ndarray | None = geom_mask & (roi_mask_224 > 0)
        if not np.any(active_mask_224):
            raise ValueError("几何裁剪区域与 224×224 ROI 掩码交集为空")
    elif geom_spec is not None and geom_spec.kind == "polygon":
        active_mask_224 = geom_mask
    else:
        active_mask_224 = None

    extractor = features or StratifiedResNetFeatures(weights_file, vision_model.WEIGHTS_SHA256)

    def _prepare_crops(frames: list[np.ndarray]) -> list[np.ndarray]:
        prepared: list[np.ndarray] = []
        for idx, frame in enumerate(frames):
            if frame is None or frame.shape != (FRAME_HEIGHT, FRAME_WIDTH, 3):
                raise ValueError(f"第 {idx} 张图像不是 640×480 BGR")
            if aligner is not None:
                aligned_img, align_ev = aligner.align(frame)
                if aligned_img is None:
                    raise ValueError(f"第 {idx} 张图像配准失败（{align_ev.get('error')}），拒绝用未配准图像拟合或标定")
                work = aligned_img
            else:
                work = frame
            crop = extract_roi_crop_224(work, geom_spec, neutral_bgr=ref_crop_224)
            normed = apply_local_illumination_norm(
                crop,
                illumination_norm,
                reference_crop_224=ref_crop_224,
                active_mask_224=active_mask_224,
            )
            prepared.append(normed)
        return prepared

    train_crops = _prepare_crops(normal_frames)
    train_emb = np.stack(
        [normalize_feature_embedding(emb, feature_norm) for emb in extractor(train_crops)],
        axis=0,
    )
    padim = ShrinkagePaDiM()
    padim.fit_shrunk(train_emb, shrinkage=shrinkage_mode, shrinkage_alpha=shrinkage_alpha)

    calib_crops = _prepare_crops(calibration_frames)
    calib_emb = [normalize_feature_embedding(emb, feature_norm) for emb in extractor(calib_crops)]
    calib_scores = [
        aggregate_anomaly_scores(
            padim.predict(emb)[1],
            active_mask=active_mask_224,
            aggregation=aggregation,
            topk_fraction=topk_fraction,
        )
        for emb in calib_emb
    ]
    q = float(np.clip(calibration_quantile, 0.50, 0.999))
    threshold = max(float(np.quantile(calib_scores, q)), 0.0)

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{out_dir.name}.staging-", dir=str(out_dir.parent))
    )
    try:
        weights_dst = staging_dir / "weights.pth"
        weights_dst.write_bytes(weights_file.read_bytes())
        stats_dst = staging_dir / "statistics.npz"
        padim.save(stats_dst)
        ref_dst = staging_dir / "reference.png"
        if not cv2.imwrite(str(ref_dst), ref_img):
            raise RuntimeError("保存参考图像失败")

        files_manifest = {
            "weights.pth": file_digest(weights_dst),
            "statistics.npz": file_digest(stats_dst),
            "reference.png": file_digest(ref_dst),
        }
        if roi_mask_224 is not None:
            roi_dst = staging_dir / "roi.png"
            roi_u8 = (roi_mask_224 > 0).astype(np.uint8) * 255
            if not cv2.imwrite(str(roi_dst), roi_u8):
                raise RuntimeError("保存 ROI 掩码失败")
            files_manifest["roi.png"] = file_digest(roi_dst)

        software = (
            software_override
            if software_override is not None
            else current_advanced_visual_software()
        )
        split_record = SplitIsolationRecord(
            train_count=len(normal_frames),
            calibration_count=len(calibration_frames),
            train_digests_sha256=digest(sorted(train_digests)),
            calibration_digests_sha256=digest(sorted(calib_digests)),
        )
        recipe_payload = StratifiedVisualRecipe(
            schema_version=4,
            method=ADVANCED_VISUAL_METHOD,
            method_sha256=advanced_visual_method_digest(),
            weights_sha256=vision_model.WEIGHTS_SHA256,
            mode=mode,
            geometric_roi=geom_spec,
            illumination_norm=illumination_norm,
            feature_norm=feature_norm,
            shrinkage_mode=shrinkage_mode,
            shrinkage_alpha=shrinkage_alpha,
            aggregation=aggregation,
            topk_fraction=topk_fraction,
            decision_threshold=round(threshold, 6),
            split_isolation=split_record,
            files=files_manifest,
            software=software,
        ).model_dump()
        write_json(staging_dir / "recipe.json", recipe_payload)
        _, validated = validated_advanced_visual_asset(staging_dir)
        if out_dir.exists():
            raise FileExistsError(f"目标视觉资产目录已存在，拒绝覆盖既有封存资产：{out_dir}")
        os.replace(staging_dir, out_dir)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
    return validated
