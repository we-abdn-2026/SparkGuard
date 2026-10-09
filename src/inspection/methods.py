"""Fixed research candidates; no runtime/default model changes or test-time tuning."""

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.spatial.distance import cdist

from src.inspection.padim import PaDiM

METHODS = ('raw_padim', 'aligned_padim', 'aligned_roi_padim', 'raw_patch_memory', 'aligned_patch_memory')


def normal_roi(frames):
    """Conservative rectangle from normal blue-PCB pixels only, with fixed 20px margin.

    This is a PCB-specific research hypothesis, not a universal object segmenter.
    """
    boxes = []
    for frame in frames:
        hsv = cv2.cvtColor(cv2.resize(frame, (224, 224)), cv2.COLOR_BGR2HSV)
        selected = cv2.inRange(hsv, np.array([70, 60, 40]), np.array([140, 255, 255]))
        components, _ = cv2.findContours(selected, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not components:
            raise ValueError('Normal-only blue PCB ROI unavailable')
        component = max(components, key=cv2.contourArea)
        if cv2.contourArea(component) < 224*224*.03:
            raise ValueError('Normal-only blue PCB ROI has insufficient support')
        x, y, w, h = cv2.boundingRect(component)
        boxes.append((max(0, x-20), max(0, y-20), min(224, x+w+20), min(224, y+h+20)))
    mask = np.zeros((224, 224), bool)
    x0, y0 = np.min(np.asarray(boxes)[:, :2], axis=0)
    x1, y1 = np.max(np.asarray(boxes)[:, 2:], axis=0)
    mask[y0:y1, x0:x1] = True
    return mask


class PatchMemory:
    """Orientation-tolerant nearest normal patches, NOT a full PatchCore reproduction.

    Fixed 14x14 pooled grids and seed-0 random bank <=4096; no coreset or reweighting.
    """
    def fit(self, embeddings):
        if len(embeddings) < 10 or not np.isfinite(embeddings).all():
            raise ValueError('At least ten finite normal embeddings required')
        patches = np.concatenate([self.patches(e).reshape(-1, e.shape[-1]) for e in embeddings])
        selected = np.random.default_rng(0).choice(len(patches), min(4096, len(patches)), replace=False)
        self.bank = patches[selected].astype(np.float32)

    @staticmethod
    def patches(embedding):
        # OpenCV resize cannot handle arbitrary >4-channel arrays reliably across versions.
        return np.stack([cv2.resize(embedding[:, :, c], (14, 14), interpolation=cv2.INTER_AREA)
                         for c in range(embedding.shape[-1])], axis=-1)

    def predict(self, embedding):
        if not np.isfinite(embedding).all() or embedding.shape[-1] != self.bank.shape[-1]:
            raise ValueError('Patch memory feature mismatch')
        patches = self.patches(embedding)
        nearest = cdist(patches.reshape(-1, patches.shape[-1]), self.bank, 'euclidean').min(axis=1)
        heat = gaussian_filter(cv2.resize(nearest.reshape(14, 14), (224, 224)), sigma=4)
        return float(heat.max()), heat


def model_for(method):
    if method not in METHODS:
        raise ValueError('Unknown fixed research method')
    return PatchMemory() if 'patch_memory' in method else PaDiM()


def score_map(heat, mask=None):
    if heat.shape != (224, 224) or not np.isfinite(heat).all():
        raise ValueError('Invalid research anomaly map')
    if mask is not None and (mask.shape != heat.shape or not mask.any()):
        raise ValueError('Invalid normal-derived ROI')
    return float(heat[mask].max() if mask is not None else heat.max())
