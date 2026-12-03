"""Versioned frozen replay evaluation and like-for-like comparison boundaries."""

import hashlib
from pathlib import Path

from src.datasets import digest
from src import evaluation_v1
from src.evaluation_v1 import summarize
from src.monitoring.measurement_identity import identity_errors, is_legacy_measurement

ROOT = Path(__file__).resolve().parent
EVALUATION_SOURCE_SHA256 = digest({name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                                   for name in ("evaluation.py", "evaluation_v1.py", "dataset_checks.py")})


def evaluate_replay(replay: dict) -> dict:
    # v1 reports retain every field, including their original software identity.
    report = evaluation_v1.evaluate_replay(replay)
    if is_legacy_measurement(replay["config"]):
        return report
    report.pop("report_sha256")
    report["evaluation_source_sha256"] = EVALUATION_SOURCE_SHA256
    report["measurement_version"] = replay["config"].get("measurement_version")
    report["measurement_identity"] = replay["config"].get("measurement_identity")
    report["measurement_identity_errors"] = identity_errors(replay["config"])
    return {**report, "report_sha256": digest(report)}


def compare_replays(left: dict, right: dict) -> dict:
    """Compare only like-for-like input/config; detector/result version may change."""
    if all(is_legacy_measurement(run["config"]) for run in (left, right)):
        return evaluation_v1.compare_replays(left, right)
    reports = [evaluate_replay(run) for run in (left, right)]
    reasons = []
    versions = [run["config"].get("measurement_version", 1) for run in (left, right)]
    if versions[0] != versions[1]:
        reasons.append("测量身份／版本不一致，禁止跨测量版本直接比较")
    for side, run in zip(("左侧", "右侧"), (left, right)):
        if not is_legacy_measurement(run["config"]):
            reasons.extend(f"{side}：{error}" for error in identity_errors(run["config"]))
            if run["replay"]["fingerprint"] != digest(run["config"]):
                reasons.append(f"{side}：测量配置指纹不匹配，证据可能已被篡改")
    if left["session"] == right["session"]:
        reasons.append("请选择两个不同的回放会话")
    keys = sorted(set(left["config"]) | set(right["config"]))
    for key in keys:
        if key not in ("detector", "inspection_source") and left["config"].get(key) != right["config"].get(key):
            reasons.append(f"配置不一致：{key}")
    # Old exports without a source digest cannot establish comparable software.
    if not left["config"].get("measurement_source_sha256") or not right["config"].get("measurement_source_sha256"):
        reasons.append("缺少测量源码摘要，不能确认实现一致")
    if ([(r["sample_id"], r["image_sha256"]) for r in reports[0]["samples"]]
            != [(r["sample_id"], r["image_sha256"]) for r in reports[1]["samples"]]):
        reasons.append("样本或图像摘要不一致")
    details = []
    binary_enabled = all(r["inspection_source"]["kind"] == "external_results" for r in reports)
    if not reasons:
        for a, b in zip(reports[0]["samples"], reports[1]["samples"]):
            if not a["processed"] or not b["processed"]:
                continue
            both_ok = binary_enabled and a["detection_status"] == b["detection_status"] == "ok"
            details.append({
                "sample_id": a["sample_id"], "image_index": a["image_index"], "batch": a["batch"],
                "cohort": a["cohort"], "defect_label": a["defect_label"], "cause_label": a["cause_label"],
                "left_status": a["detection_status"], "right_status": b["detection_status"],
                "left_ng": a["is_ng"], "right_ng": b["is_ng"],
                "left_rule": a["rule_prediction"], "right_rule": b["rule_prediction"],
                "status_changed": a["detection_status"] != b["detection_status"],
                "verdict_changed": a["is_ng"] != b["is_ng"] if both_ok else None,
                "rule_changed": a["rule_prediction"] != b["rule_prediction"],
            })
    paired_ids = {d["sample_id"] for d in details}
    report = {
        "schema_version": 1, "comparable": not reasons, "reasons": reasons,
        "left": reports[0], "right": reports[1], "paired": len(details),
        "left_only": reports[0]["summary"]["processed"] - len(details),
        "right_only": reports[1]["summary"]["processed"] - len(details),
        "both_completed": all(r["completed"] for r in reports),
        "binary_enabled": binary_enabled,
        "both_ok": sum(d["verdict_changed"] is not None for d in details),
        "verdict_changes": sum(d["verdict_changed"] is True for d in details),
        "status_changes": sum(d["status_changed"] for d in details),
        "rule_changes": sum(d["rule_changed"] for d in details), "samples": details,
        "paired_summaries": [summarize([r for r in evaluation["samples"]
                                         if r["sample_id"] in paired_ids],
                                        evaluation["inspection_source"]["kind"] == "external_results")
                             for evaluation in reports] if not reasons else None,
        "scope": "Paired descriptive differences only; no significance, causal benefit or score-calibration claim.",
    }
    return {**report, "report_sha256": digest(report)}
