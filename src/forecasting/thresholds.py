"""Risk-aware Time-to-Threshold (TTD) from calibrated forecast bands.

Strictly read-only with respect to control: never imports `LineControl` or triggers commands.
"""

import math
from typing import Any


def resolve_metric_threshold(
    *,
    metric: str,
    baseline: dict[str, Any] | None,
    thresholds: dict[str, Any] | None,
    inspection_source: dict[str, Any] | None,
    baseline_generation: int,
) -> dict[str, Any]:
    if not baseline or not thresholds:
        return {
            "available": False,
            "metric": metric,
            "threshold": None,
            "upper_threshold": None,
            "lower_threshold": None,
            "direction": "unavailable",
            "threshold_source": "baseline_missing",
            "baseline_generation": baseline_generation,
        }

    iq_base = baseline.get("image_quality") or {}
    cons_base = baseline.get("consistency") or {}
    iq_thr = thresholds.get("image_quality") or {}
    cons_thr = thresholds.get("consistency") or {}
    producer = (inspection_source or {}).get("producer") or {}
    semantics = producer.get("score_semantics", "decision_confidence")

    if metric == "sharpness" and "sharpness" in iq_base:
        b_val = float(iq_base["sharpness"])
        drop = float(iq_thr.get("sharpness_drop", 0.3))
        low_thr = b_val - drop * max(b_val, 1.0)
        return {
            "available": True,
            "metric": metric,
            "threshold": round(low_thr, 6),
            "upper_threshold": None,
            "lower_threshold": round(low_thr, 6),
            "direction": "lower",
            "threshold_source": "frozen_rule:image_quality.sharpness_drop",
            "baseline_generation": baseline_generation,
        }

    if metric == "brightness" and "brightness" in iq_base:
        b_val = float(iq_base["brightness"])
        chg = float(iq_thr.get("brightness_change", 0.2))
        span = chg * max(b_val, 1.0)
        low_thr = max(10.0, b_val - span)
        high_thr = min(245.0, b_val + span)
        return {
            "available": True,
            "metric": metric,
            "threshold": round(low_thr, 6),
            "upper_threshold": round(high_thr, 6),
            "lower_threshold": round(low_thr, 6),
            "direction": "two_sided",
            "threshold_source": "frozen_rule:image_quality.brightness_change+quality_gate",
            "baseline_generation": baseline_generation,
        }

    if metric == "contrast" and "contrast" in iq_base:
        b_val = float(iq_base["contrast"])
        chg = float(iq_thr.get("contrast_change", 0.3))
        span = chg * max(b_val, 1.0)
        low_thr = max(1.0, b_val - span)
        high_thr = b_val + span
        return {
            "available": True,
            "metric": metric,
            "threshold": round(low_thr, 6),
            "upper_threshold": round(high_thr, 6),
            "lower_threshold": round(low_thr, 6),
            "direction": "two_sided",
            "threshold_source": "frozen_rule:image_quality.contrast_change+quality_gate",
            "baseline_generation": baseline_generation,
        }

    if metric == "noise_level" and "noise_level" in iq_base:
        b_val = float(iq_base["noise_level"])
        inc = float(iq_thr.get("noise_increase", 2.0))
        high_thr = b_val + inc * max(b_val, 1.0)
        return {
            "available": True,
            "metric": metric,
            "threshold": round(high_thr, 6),
            "upper_threshold": round(high_thr, 6),
            "lower_threshold": None,
            "direction": "upper",
            "threshold_source": "frozen_rule:image_quality.noise_increase",
            "baseline_generation": baseline_generation,
        }

    if metric == "confidence":
        if semantics == "anomaly_score":
            return {
                "available": False,
                "metric": metric,
                "threshold": None,
                "upper_threshold": None,
                "lower_threshold": None,
                "direction": "unavailable",
                "threshold_source": "anomaly_score_not_confidence",
                "baseline_generation": baseline_generation,
            }
        b_conf = cons_base.get("confidence_mean")
        if b_conf is None or not math.isfinite(float(b_conf)):
            return {
                "available": False,
                "metric": metric,
                "threshold": None,
                "upper_threshold": None,
                "lower_threshold": None,
                "direction": "unavailable",
                "threshold_source": "baseline_confidence_unavailable",
                "baseline_generation": baseline_generation,
            }
        drop = float(cons_thr.get("confidence_drop", 0.2))
        low_thr = float(b_conf) - drop * max(float(b_conf), 0.01)
        return {
            "available": True,
            "metric": metric,
            "threshold": round(low_thr, 6),
            "upper_threshold": None,
            "lower_threshold": round(low_thr, 6),
            "direction": "lower",
            "threshold_source": "frozen_rule:consistency.confidence_drop",
            "baseline_generation": baseline_generation,
        }

    if metric == "anomaly_score":
        if semantics != "anomaly_score":
            return {
                "available": False,
                "metric": metric,
                "threshold": None,
                "upper_threshold": None,
                "lower_threshold": None,
                "direction": "unavailable",
                "threshold_source": "score_semantics_not_anomaly_score",
                "baseline_generation": baseline_generation,
            }
        dec_thr = producer.get("decision_threshold")
        if dec_thr is None or not math.isfinite(float(dec_thr)):
            return {
                "available": False,
                "metric": metric,
                "threshold": None,
                "upper_threshold": None,
                "lower_threshold": None,
                "direction": "unavailable",
                "threshold_source": "producer_decision_threshold_missing",
                "baseline_generation": baseline_generation,
            }
        high_thr = float(dec_thr)
        return {
            "available": True,
            "metric": metric,
            "threshold": round(high_thr, 6),
            "upper_threshold": round(high_thr, 6),
            "lower_threshold": None,
            "direction": "upper",
            "threshold_source": "producer:decision_threshold",
            "baseline_generation": baseline_generation,
        }

    if metric == "ng_rate" and "ng_rate" in cons_base:
        b_ng = float(cons_base["ng_rate"])
        inc = float(cons_thr.get("ng_rate_increase", 0.5))
        high_thr = min(1.0, b_ng + max(0.1, inc * max(b_ng, 0.05)))
        return {
            "available": True,
            "metric": metric,
            "threshold": round(high_thr, 6),
            "upper_threshold": round(high_thr, 6),
            "lower_threshold": None,
            "direction": "upper",
            "threshold_source": "frozen_rule:consistency.ng_rate_increase",
            "baseline_generation": baseline_generation,
        }

    return {
        "available": False,
        "metric": metric,
        "threshold": None,
        "upper_threshold": None,
        "lower_threshold": None,
        "direction": "unavailable",
        "threshold_source": "unsupported_metric",
        "baseline_generation": baseline_generation,
    }


def _first_crossing_seconds(
    nodes: list[tuple[float, float]],
    threshold: float,
    direction: str,
) -> float | None:
    for idx in range(len(nodes) - 1):
        t0, v0 = nodes[idx]
        t1, v1 = nodes[idx + 1]
        if direction == "upper":
            if v0 >= threshold:
                return round(t0, 3)
            if v1 >= threshold and v1 > v0:
                frac = (threshold - v0) / (v1 - v0)
                return round(t0 + frac * (t1 - t0), 3)
        else:
            if v0 <= threshold:
                return round(t0, 3)
            if v1 <= threshold and v0 > v1:
                frac = (v0 - threshold) / (v0 - v1)
                return round(t0 + frac * (t1 - t0), 3)
    return None


def compute_time_to_threshold(
    *,
    threshold_meta: dict[str, Any],
    current_value: float | None,
    quantiles: list[dict[str, Any]],
    kalman_slope: dict[str, float] | None,
    holt_slope_per_second: float | None,
    max_horizon_seconds: float,
) -> dict[str, Any]:
    base_fields = {
        "metric": threshold_meta["metric"],
        "threshold": threshold_meta["threshold"],
        "upper_threshold": threshold_meta.get("upper_threshold"),
        "lower_threshold": threshold_meta.get("lower_threshold"),
        "direction": threshold_meta["direction"],
        "threshold_source": threshold_meta["threshold_source"],
        "baseline_generation": threshold_meta["baseline_generation"],
        "forecast_horizon_seconds": float(max_horizon_seconds),
        "method": "linear_band_first_crossing_v1",
    }
    if not threshold_meta.get("available"):
        return {
            **base_fields,
            "status": "unavailable",
            "T_low_seconds": None,
            "T_mid_seconds": None,
            "T_high_seconds": None,
            "censored": True,
        }

    if current_value is None or not math.isfinite(current_value):
        return {
            **base_fields,
            "status": "insufficient_data",
            "T_low_seconds": None,
            "T_mid_seconds": None,
            "T_high_seconds": None,
            "censored": True,
        }

    y0 = float(current_value)
    direction = threshold_meta["direction"]
    upper_thr = threshold_meta.get("upper_threshold")
    lower_thr = threshold_meta.get("lower_threshold")

    if (upper_thr is not None and y0 >= float(upper_thr)) or (
        lower_thr is not None and y0 <= float(lower_thr)
    ):
        crossed_thr = (
            float(upper_thr)
            if (upper_thr is not None and y0 >= float(upper_thr))
            else float(lower_thr)
        )
        crossed_dir = (
            "upper" if (upper_thr is not None and y0 >= float(upper_thr)) else "lower"
        )
        return {
            **base_fields,
            "threshold": round(crossed_thr, 6),
            "direction": crossed_dir,
            "status": "already_crossed",
            "T_low_seconds": 0.0,
            "T_mid_seconds": 0.0,
            "T_high_seconds": 0.0,
            "censored": False,
        }

    calibrated = [
        q
        for q in quantiles
        if q.get("status") == "ok"
        and q.get("p10") is not None
        and q.get("p50") is not None
        and q.get("p90") is not None
    ]
    if not calibrated or kalman_slope is None or holt_slope_per_second is None:
        return {
            **base_fields,
            "status": "insufficient_data",
            "T_low_seconds": None,
            "T_mid_seconds": None,
            "T_high_seconds": None,
            "censored": True,
        }

    up_supported = kalman_slope["ci90_low"] > 0.0 and holt_slope_per_second > 0.0
    down_supported = kalman_slope["ci90_high"] < 0.0 and holt_slope_per_second < 0.0

    active_dir: str | None = None
    active_thr: float | None = None
    if direction == "upper" and up_supported and upper_thr is not None:
        active_dir = "upper"
        active_thr = float(upper_thr)
    elif direction == "lower" and down_supported and lower_thr is not None:
        active_dir = "lower"
        active_thr = float(lower_thr)
    elif direction == "two_sided":
        if up_supported and upper_thr is not None:
            active_dir = "upper"
            active_thr = float(upper_thr)
        elif down_supported and lower_thr is not None:
            active_dir = "lower"
            active_thr = float(lower_thr)

    calibrated_horizon_sec = float(calibrated[-1]["lead_seconds"])
    if active_dir is None or active_thr is None:
        return {
            **base_fields,
            "forecast_horizon_seconds": calibrated_horizon_sec,
            "status": "no_crossing",
            "T_low_seconds": None,
            "T_mid_seconds": None,
            "T_high_seconds": None,
            "censored": True,
        }

    p10_nodes = [(0.0, y0), *((float(q["lead_seconds"]), float(q["p10"])) for q in calibrated)]
    p50_nodes = [(0.0, y0), *((float(q["lead_seconds"]), float(q["p50"])) for q in calibrated)]
    p90_nodes = [(0.0, y0), *((float(q["lead_seconds"]), float(q["p90"])) for q in calibrated)]

    if active_dir == "upper":
        t_low = _first_crossing_seconds(p90_nodes, active_thr, "upper")
        t_mid = _first_crossing_seconds(p50_nodes, active_thr, "upper")
        t_high = _first_crossing_seconds(p10_nodes, active_thr, "upper")
    else:
        t_low = _first_crossing_seconds(p10_nodes, active_thr, "lower")
        t_mid = _first_crossing_seconds(p50_nodes, active_thr, "lower")
        t_high = _first_crossing_seconds(p90_nodes, active_thr, "lower")

    any_crossed = any(t is not None for t in (t_low, t_mid, t_high))
    censored = any(t is None for t in (t_low, t_mid, t_high))

    return {
        **base_fields,
        "threshold": round(active_thr, 6),
        "direction": active_dir,
        "forecast_horizon_seconds": calibrated_horizon_sec,
        "status": "crossing" if any_crossed else "no_crossing",
        "T_low_seconds": t_low,
        "T_mid_seconds": t_mid,
        "T_high_seconds": t_high,
        "censored": censored,
    }
