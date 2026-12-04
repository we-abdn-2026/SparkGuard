"""Asynchronous LLM review execution, lifecycle polling and operator assessments."""

from copy import deepcopy
import hashlib
import json
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Callable
import uuid

from src.human_facts import (
    DispositionAction,
    DriftVerdict,
    ProductVerdict,
    RecoveryObservation,
    build_assessment_payload,
)
from src.llm import ResponseParser
from src.llm.evidence_guard import evidence_warnings
from src.llm.prompt_builder import build_review_prompt

if TYPE_CHECKING:
    from src.pipeline import Monitor


def execute_review_snapshot(
    snapshot: dict[str, Any],
    context: str,
    model: str,
    endpoint: str,
    thinking: bool = False,
    deployment: dict | None = None,
    policy: dict | None = None,
    *,
    client_cls: type,
    lock: threading.Lock,
    failure_cls: type[RuntimeError],
) -> dict[str, Any]:
    prompt = build_review_prompt(snapshot, context)
    with lock:
        client = client_cls(model, base_url=endpoint, policy=policy)
        prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        try:
            raw = client.generate(
                prompt,
                max_tokens=2048 if thinking else 1024,
                temperature=0.2,
                thinking=thinking,
            )
            result = ResponseParser.parse_drift_analysis(raw)
        except (ValueError, RuntimeError) as exc:
            raise failure_cls(
                str(exc),
                {
                    "error": str(exc),
                    "snapshot": snapshot,
                    "operator_context": context[:2000],
                    "raw_response": client.last_response,
                    "inference": client.last_metrics,
                    "deployment": deployment,
                    "policy": deepcopy(client.policy),
                    "prompt": prompt,
                    "prompt_sha256": prompt_digest,
                    "created": time.time(),
                },
            ) from exc
        return {
            "analysis": result,
            "raw_response": raw,
            "inference": client.last_metrics,
            "snapshot": snapshot,
            "operator_context": context[:2000],
            "deployment": deployment,
            "policy": deepcopy(client.policy),
            "created": time.time(),
            "provenance": "local_official_model",
            "evidence_warnings": evidence_warnings(snapshot, result),
            "prompt": prompt,
            "prompt_sha256": prompt_digest,
            "review_id": uuid.uuid4().hex,
        }


def submit_review(
    monitor: "Monitor",
    context: str,
    model: str,
    endpoint: str,
    thinking: bool = False,
    incident_id: int | None = None,
    deployment: dict | None = None,
    policy: dict | None = None,
    *,
    submit_fn: Callable[..., Any],
    runner_fn: Callable[..., dict[str, Any]],
) -> None:
    # Consume any completed-but-unpolled review first so its durable evidence is never lost.
    monitor.poll_review()
    if monitor.pending is not None:
        raise RuntimeError("A review is already pending")
    if incident_id is None:
        snapshot = monitor.snapshot()
    else:
        incident = monitor.store.event(monitor.session, incident_id)
        if incident["kind"] != "incident":
            raise ValueError("Model review must reference an incident")
        snapshot = incident["payload"]["snapshot"]
    monitor.review = None
    monitor.review_error = ""
    monitor.review_failure = None
    monitor.assessment = None
    monitor.pending_generation = monitor.baseline_generation
    monitor.pending_incident_id = incident_id
    monitor.pending = submit_fn(
        runner_fn,
        snapshot,
        context,
        model,
        endpoint,
        thinking,
        deepcopy(deployment),
        deepcopy(policy),
    )


def poll_review(monitor: "Monitor", *, failure_cls: type[RuntimeError]) -> None:
    if not monitor.pending or not monitor.pending.done():
        return
    pending, monitor.pending = monitor.pending, None
    try:
        result = pending.result()
        if monitor.pending_generation != monitor.baseline_generation:
            monitor.review_error = "Baseline changed; stale model answer was discarded."
            return
        result["incident_id"] = monitor.pending_incident_id
        monitor.store.append(monitor.session, "model_review", result["created"], result)
        monitor.review = result
    except Exception as exc:
        monitor.review_error = str(exc)
        monitor.review_failure = exc.evidence if isinstance(exc, failure_cls) else {"error": str(exc)}
        monitor.review_failure["incident_id"] = monitor.pending_incident_id
        try:
            monitor.store.append(monitor.session, "model_error", time.time(), monitor.review_failure)
        except (sqlite3.Error, OSError) as storage_error:
            monitor.review_error += f"; 失败记录也无法保存: {storage_error}"


def record_incident_assessment(
    monitor: "Monitor",
    session: str,
    incident_id: int,
    outcome: str,
    note: str,
    *,
    actor: str | None = None,
    product_verdict: ProductVerdict | None = None,
    drift_verdict: DriftVerdict | None = None,
    disposition_action: DispositionAction | None = None,
    recovery_observation: RecoveryObservation | None = None,
) -> int:
    with monitor.store.connect() as db:
        row = db.execute(
            "SELECT kind, payload FROM events WHERE session=? AND id=?",
            (session, incident_id),
        ).fetchone()
    if row is None:
        raise ValueError("Evidence event does not exist in this session")
    if row[0] != "incident":
        raise ValueError("Assessment must reference an incident")
    incident_payload = json.loads(row[1])
    if outcome not in ("confirmed_change", "false_alarm", "insufficient_evidence"):
        raise ValueError("Unknown incident outcome")
    if not note.strip():
        raise ValueError("请填写核验依据，不能只保存状态。")
    payload = build_assessment_payload(
        store=monitor.store,
        incident_id=incident_id,
        incident_payload=incident_payload,
        outcome=outcome,
        note=note,
        actor=actor,
        product_verdict=product_verdict,
        drift_verdict=drift_verdict,
        disposition_action=disposition_action,
        recovery_observation=recovery_observation,
    )
    return monitor.store.append(
        session,
        "incident_assessment",
        time.time(),
        payload,
    )


def record_human_review(monitor: "Monitor", outcome: str, note: str) -> None:
    if monitor.review is None:
        raise RuntimeError("A completed model review is required")
    if outcome not in ("supported", "not_supported", "insufficient_evidence"):
        raise ValueError("Unknown human review outcome")
    monitor.assessment = {
        "review_id": monitor.review["review_id"],
        "frame": monitor.review["snapshot"]["frame"],
        "baseline_generation": monitor.review["snapshot"]["baseline_generation"],
        "outcome": outcome,
        "note": note[:2000],
        "created": time.time(),
        "provenance": "operator_supplied_not_independently_verified",
    }
    monitor.store.append(monitor.session, "human_review", monitor.assessment["created"], monitor.assessment)
