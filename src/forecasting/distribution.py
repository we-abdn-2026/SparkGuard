"""Distribution shift health metrics: fixed-boundary PSI, 1D Wasserstein and fixed-bandwidth RBF-MMD²."""

from collections import deque
import hashlib
import json
import math
from typing import Any
import numpy as np
from scipy.stats import wasserstein_distance

from src.forecasting.contracts import SHIFT_MIN_SAMPLES, SHIFT_WINDOW_MAX

SHIFT_METRICS: tuple[str, ...] = (
    "sharpness",
    "brightness",
    "contrast",
    "noise_level",
    "confidence",
    "anomaly_score",
)
MMD_MAX_SUBSAMPLE = 128


def _digest_floats(values: list[float]) -> str:
    payload = json.dumps([round(float(v), 8) for v in values], separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _deterministic_subsample(arr: np.ndarray, max_count: int = MMD_MAX_SUBSAMPLE) -> np.ndarray:
    n = int(arr.shape[0])
    if n <= max_count:
        return arr
    idx = np.linspace(0, n - 1, max_count, dtype=int)
    return arr[idx]


class _MetricShiftState:
    """Binds fixed baseline decile edges and RBF bandwidth; never recomputes them from current window."""

    def __init__(
        self,
        *,
        metric: str,
        reference_values: list[float],
        total_reference_count: int,
        min_samples: int = SHIFT_MIN_SAMPLES,
        window_max: int = SHIFT_WINDOW_MAX,
    ) -> None:
        self.metric = metric
        self.min_samples = int(min_samples)
        self.window_max = int(window_max)
        valid_ref = [float(v) for v in reference_values if v is not None and math.isfinite(v)]
        self.total_reference_count = int(total_reference_count)
        self.valid_reference_count = len(valid_ref)
        self.reference_digest = _digest_floats(valid_ref) if valid_ref else None
        self.ref_array = np.asarray(valid_ref, dtype=np.float64)
        self.current_window: deque[float | None] = deque(maxlen=self.window_max)
        self.current_total_count = 0

        self.psi_interior_edges: np.ndarray | None = None
        self.psi_ref_probs: np.ndarray | None = None
        self.psi_unavailable_reason = ""

        self.mmd_bandwidth: float | None = None
        self.mmd_ref_sub: np.ndarray | None = None
        self.mmd_k_xx_mean: float | None = None
        self.mmd_unavailable_reason = ""

        if self.valid_reference_count >= self.min_samples:
            self._freeze_baseline_statistics()

    def _freeze_baseline_statistics(self) -> None:
        if float(np.max(self.ref_array)) == float(np.min(self.ref_array)):
            self.psi_unavailable_reason = "degenerate_constant_baseline"
        else:
            quantiles = np.quantile(self.ref_array, np.linspace(0.0, 1.0, 11))
            interior = np.unique(quantiles[1:-1])
            if interior.size == 0:
                self.psi_unavailable_reason = "degenerate_constant_baseline"
            else:
                counts = np.bincount(
                    np.searchsorted(interior, self.ref_array, side="right"),
                    minlength=interior.size + 1,
                ).astype(np.float64)
                num_bins = float(counts.size)
                self.psi_interior_edges = interior
                self.psi_ref_probs = (counts + 0.5) / (
                    float(self.valid_reference_count) + 0.5 * num_bins
                )

        sub = _deterministic_subsample(self.ref_array, MMD_MAX_SUBSAMPLE)
        diffs = np.abs(sub[:, None] - sub[None, :])
        tri = diffs[np.triu_indices(sub.shape[0], k=1)]
        nonzero = tri[tri > 0.0]
        if nonzero.size == 0:
            self.mmd_unavailable_reason = "degenerate_zero_bandwidth"
        else:
            bw = float(np.median(nonzero))
            gamma = 1.0 / (2.0 * (bw ** 2))
            k_xx = np.exp(-gamma * ((sub[:, None] - sub[None, :]) ** 2))
            self.mmd_bandwidth = bw
            self.mmd_ref_sub = sub
            self.mmd_k_xx_mean = float(np.mean(k_xx))

    def observe(self, value: float | None) -> None:
        self.current_total_count += 1
        if value is not None and math.isfinite(value):
            self.current_window.append(float(value))
        else:
            self.current_window.append(None)

    def snapshot(self, binding: dict[str, Any]) -> dict[str, Any]:
        valid_values = [v for v in self.current_window if v is not None]
        valid_cur = len(valid_values)
        total_in_window = len(self.current_window)
        base = {
            **binding,
            "metric": self.metric,
            "reference_sample_digest": self.reference_digest,
            "current_window_capacity": self.window_max,
            "valid_reference_count": self.valid_reference_count,
            "total_reference_count": self.total_reference_count,
            "valid_current_count": valid_cur,
            "total_current_count": total_in_window,
            "observed_total_frames": self.current_total_count,
            "min_required_samples": self.min_samples,
        }
        if self.valid_reference_count == 0:
            return {
                **base,
                "status": "unavailable",
                "reason": "metric_unavailable_for_source",
                "psi": None,
                "psi_bins": 0,
                "wasserstein": None,
                "mmd2": None,
                "mmd_bandwidth": None,
            }
        if self.valid_reference_count < self.min_samples:
            return {
                **base,
                "status": "insufficient_reference_samples",
                "reason": f"valid_reference_below_{self.min_samples}",
                "psi": None,
                "psi_bins": 0,
                "wasserstein": None,
                "mmd2": None,
                "mmd_bandwidth": None,
            }
        if valid_cur < self.min_samples:
            return {
                **base,
                "status": "insufficient_current_samples",
                "reason": f"valid_current_below_{self.min_samples}",
                "psi": None,
                "psi_bins": int(self.psi_interior_edges.size + 1)
                if self.psi_interior_edges is not None
                else 0,
                "wasserstein": None,
                "mmd2": None,
                "mmd_bandwidth": None
                if self.mmd_bandwidth is None
                else round(self.mmd_bandwidth, 6),
            }

        cur_arr = np.asarray(valid_values, dtype=np.float64)
        w_dist = float(wasserstein_distance(self.ref_array, cur_arr))

        psi_val: float | None = None
        psi_bins = 0
        if self.psi_interior_edges is not None and self.psi_ref_probs is not None:
            cur_counts = np.bincount(
                np.searchsorted(self.psi_interior_edges, cur_arr, side="right"),
                minlength=self.psi_interior_edges.size + 1,
            ).astype(np.float64)
            psi_bins = int(cur_counts.size)
            q_probs = (cur_counts + 0.5) / (float(valid_cur) + 0.5 * float(psi_bins))
            p_probs = self.psi_ref_probs
            psi_val = max(0.0, float(np.sum((q_probs - p_probs) * np.log(q_probs / p_probs))))

        mmd2_val: float | None = None
        if (
            self.mmd_bandwidth is not None
            and self.mmd_ref_sub is not None
            and self.mmd_k_xx_mean is not None
        ):
            cur_sub = _deterministic_subsample(cur_arr, MMD_MAX_SUBSAMPLE)
            gamma = 1.0 / (2.0 * (self.mmd_bandwidth ** 2))
            k_yy = np.exp(-gamma * ((cur_sub[:, None] - cur_sub[None, :]) ** 2))
            k_xy = np.exp(-gamma * ((self.mmd_ref_sub[:, None] - cur_sub[None, :]) ** 2))
            raw_mmd2 = self.mmd_k_xx_mean + float(np.mean(k_yy)) - 2.0 * float(np.mean(k_xy))
            mmd2_val = max(0.0, raw_mmd2)

        degraded_reasons = [
            r for r in (self.psi_unavailable_reason, self.mmd_unavailable_reason) if r
        ]
        return {
            **base,
            "status": "degraded_baseline" if degraded_reasons else "ok",
            "reason": ",".join(degraded_reasons),
            "psi": None if psi_val is None else round(psi_val, 6),
            "psi_bins": psi_bins,
            "wasserstein": round(w_dist, 6),
            "mmd2": None if mmd2_val is None else round(mmd2_val, 6),
            "mmd_bandwidth": None
            if self.mmd_bandwidth is None
            else round(self.mmd_bandwidth, 6),
        }


class DistributionShiftTracker:
    """Tracks PSI, 1D Wasserstein and RBF-MMD² bound to current baseline & detector semantics."""

    def __init__(self) -> None:
        self.binding: dict[str, Any] = {
            "regime_version": None,
            "baseline_generation": 0,
            "producer_identity": None,
            "score_semantics": None,
        }
        self._metrics: dict[str, _MetricShiftState] = {}

    @staticmethod
    def _producer_summary(inspection_source: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
        src = inspection_source or {}
        producer = src.get("producer") or {}
        semantics = (
            producer.get("score_semantics")
            if isinstance(producer, dict) and producer.get("score_semantics")
            else "decision_confidence"
        )
        identity = {
            "kind": src.get("kind", "reference_residual_demo"),
            "provenance": src.get("provenance", "synthetic_fixture"),
            "model_id": src.get("model_id"),
            "stream_id": src.get("stream_id"),
            "result_id": src.get("result_id"),
            "producer_name": producer.get("name") if isinstance(producer, dict) else None,
            "producer_version": producer.get("version") if isinstance(producer, dict) else None,
        }
        return identity, str(semantics)

    def reset_context(
        self,
        *,
        baseline_generation: int,
        regime_version: str | None,
        baseline: dict[str, Any] | None,
        reference_records: list[Any] | None,
        inspection_source: dict[str, Any] | None,
    ) -> None:
        prod_id, semantics = self._producer_summary(inspection_source)
        self.binding = {
            "regime_version": regime_version,
            "baseline_generation": int(baseline_generation),
            "producer_identity": prod_id,
            "score_semantics": semantics,
        }
        self._metrics.clear()
        if not baseline:
            return

        quality_samples = baseline.get("quality_samples") or []
        total_ref = int(baseline.get("sample_count") or len(quality_samples))
        for q_metric in ("sharpness", "brightness", "contrast", "noise_level"):
            vals = [
                float(s[q_metric])
                for s in quality_samples
                if isinstance(s, dict)
                and q_metric in s
                and isinstance(s[q_metric], (int, float))
                and math.isfinite(float(s[q_metric]))
            ]
            self._metrics[q_metric] = _MetricShiftState(
                metric=q_metric,
                reference_values=vals,
                total_reference_count=total_ref,
            )

        recs = reference_records or []
        if semantics == "anomaly_score":
            anom_vals: list[float] = []
            for rec in recs:
                res = (rec.metadata or {}).get("result") if hasattr(rec, "metadata") else None
                raw_score = (
                    res.get("anomaly_score")
                    if isinstance(res, dict) and res.get("anomaly_score") is not None
                    else getattr(rec, "confidence", None)
                )
                if (
                    getattr(rec, "status", None) == "ok"
                    and raw_score is not None
                    and math.isfinite(float(raw_score))
                ):
                    anom_vals.append(float(raw_score))
            self._metrics["anomaly_score"] = _MetricShiftState(
                metric="anomaly_score",
                reference_values=anom_vals,
                total_reference_count=max(total_ref, len(recs)),
            )
            self._metrics["confidence"] = _MetricShiftState(
                metric="confidence",
                reference_values=[],
                total_reference_count=total_ref,
            )
        else:
            conf_vals = [
                float(rec.confidence)
                for rec in recs
                if getattr(rec, "status", None) == "ok"
                and getattr(rec, "confidence", None) is not None
                and math.isfinite(float(rec.confidence))
            ]
            self._metrics["confidence"] = _MetricShiftState(
                metric="confidence",
                reference_values=conf_vals,
                total_reference_count=max(total_ref, len(recs)),
            )
            self._metrics["anomaly_score"] = _MetricShiftState(
                metric="anomaly_score",
                reference_values=[],
                total_reference_count=total_ref,
            )

    def observe_frame(self, latest: dict[str, Any]) -> None:
        if not self._metrics:
            return
        src = latest.get("inspection_source")
        prod_id, semantics = self._producer_summary(src)
        if (
            prod_id != self.binding.get("producer_identity")
            or semantics != self.binding.get("score_semantics")
        ):
            # Never mix confidence and anomaly_score or cross-detector distributions.
            self._metrics.clear()
            return

        iq = ((latest.get("rule_report") or {}).get("metrics") or {}).get("image_quality") or {}
        for q_metric in ("sharpness", "brightness", "contrast", "noise_level"):
            if q_metric in self._metrics:
                raw_v = iq.get(q_metric)
                self._metrics[q_metric].observe(
                    float(raw_v) if isinstance(raw_v, (int, float)) else None
                )

        det = latest.get("detection") or {}
        det_ok = det.get("status") == "ok"
        if semantics == "anomaly_score":
            res_meta = (det.get("metadata") or {}).get("result") or {}
            raw_anom = (
                res_meta.get("anomaly_score")
                if isinstance(res_meta, dict) and res_meta.get("anomaly_score") is not None
                else det.get("confidence")
            )
            if "anomaly_score" in self._metrics:
                self._metrics["anomaly_score"].observe(
                    float(raw_anom)
                    if det_ok and isinstance(raw_anom, (int, float))
                    else None
                )
        else:
            raw_conf = det.get("confidence")
            if "confidence" in self._metrics:
                self._metrics["confidence"].observe(
                    float(raw_conf)
                    if det_ok and isinstance(raw_conf, (int, float))
                    else None
                )

    def snapshot(self) -> dict[str, Any]:
        if not self._metrics:
            return {
                "status": "unavailable",
                "binding": self.binding,
                "metrics": {},
            }
        per_metric = {
            name: state.snapshot(self.binding) for name, state in self._metrics.items()
        }
        any_ok = any(m["status"] == "ok" for m in per_metric.values())
        return {
            "status": "ok" if any_ok else "insufficient_samples",
            "binding": self.binding,
            "metrics": per_metric,
        }
