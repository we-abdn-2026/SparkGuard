"""Frozen projection of persisted v1 frames; never run or re-sign v1 measurements."""


def replay_measurement(payload: dict) -> dict:
    # Historical service.py export projection, including timestamp exclusions.
    return {"sample_id": payload["sample"]["id"], "image_sha256": payload["sample"]["sha256"],
            "rule_report": payload["rule_report"], "warmup": payload["warmup"],
            "window_count": payload["window_count"],
            "detection": {k: v for k, v in payload["detection"].items() if k != "timestamp"}}
