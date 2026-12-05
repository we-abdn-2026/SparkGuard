"""Asynchronous LLM review execution, lifecycle polling and operator assessments."""

from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Callable
import uuid

from src.fault_cases import retrieve_similar_fault_cases
from src.human_facts import (
    DispositionAction,
    DriftVerdict,
    ProductVerdict,
    RecoveryObservation,
    build_assessment_payload,
)
from src.llm import rca_tools, review_v2
from src.llm.recipes import get_production_review_recipe

if TYPE_CHECKING:
    from src.pipeline import Monitor


_CBR_CACHE_LOCK = threading.Lock()
_CBR_CONTEXT_CACHE: OrderedDict[int, dict[str, Any]] = OrderedDict()


def _stash_review_aux(
    snapshot: dict[str, Any],
    similar_cases: list[dict[str, Any]],
    rca_pack: dict[str, Any] | None = None,
) -> None:
    with _CBR_CACHE_LOCK:
        _CBR_CONTEXT_CACHE[id(snapshot)] = {
            "similar_cases": deepcopy(similar_cases),
            "rca_tools": deepcopy(rca_pack),
        }
        while len(_CBR_CONTEXT_CACHE) > 32:
            _CBR_CONTEXT_CACHE.popitem(last=False)


def _pop_review_aux(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    with _CBR_CACHE_LOCK:
        entry = _CBR_CONTEXT_CACHE.pop(id(snapshot), None)
        if not entry:
            return [], None
        return entry.get("similar_cases", []), entry.get("rca_tools")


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
    similar_cases, rca_pack = _pop_review_aux(snapshot)
    recipe = get_production_review_recipe()
    recipe_identity = recipe.identity()
    prompt = review_v2.build_review_prompt(snapshot, context, similar_cases=similar_cases)
    with lock:
        client = client_cls(model, base_url=endpoint, policy=policy)
        prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        try:
            raw = client.generate(
                prompt,
                max_tokens=2048 if thinking else 1024,
                temperature=0.2,
                thinking=thinking,
                response_schema=recipe.analysis_schema(),
            )
            result = recipe.parse_analysis(raw)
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
                    "review_recipe": recipe_identity,
                    "similar_cases": similar_cases,
                    "rca_tools": rca_pack,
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
            "evidence_warnings": review_v2.evidence_warnings(
                snapshot, result, similar_cases=similar_cases
            ),
            "prompt": prompt,
            "prompt_sha256": prompt_digest,
            "review_recipe": recipe_identity,
            "similar_cases": similar_cases,
            "rca_tools": rca_pack,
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
    incident_payload: dict[str, Any] | None = None
    incident_created: float | None = None
    if incident_id is None:
        snapshot = monitor.snapshot()
    else:
        incident = monitor.store.event(monitor.session, incident_id)
        if incident["kind"] != "incident":
            raise ValueError("Model review must reference an incident")
        incident_payload = incident["payload"]
        incident_created = incident["created"]
        snapshot = incident_payload["snapshot"]
    similar_cases = retrieve_similar_fault_cases(
        monitor.store,
        snapshot,
        session=monitor.session,
        incident_id=incident_id,
        incident_payload=incident_payload,
    )
    rca_pack = rca_tools.execute_bounded_rca_tools(
        monitor.store,
        snapshot,
        session=monitor.session,
        incident_id=incident_id,
        incident_payload=incident_payload,
        incident_created=incident_created,
    )
    _stash_review_aux(snapshot, similar_cases, rca_pack)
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
    now = time.time()
    with monitor.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            assessment_id = monitor.store.append(
                session,
                "incident_assessment",
                now,
                payload,
                connection=db,
            )
            # Durably mark any previously published fault_cases on this incident inactive
            # so session archiving (`archive_sessions`) can never resurrect a retracted case.
            db.execute(
                "UPDATE fault_cases SET active = 0 WHERE session = ? AND incident_id = ? AND assessment_id != ?",
                (session, incident_id, assessment_id),
            )
            db.commit()
            return assessment_id
        except BaseException:
            db.rollback()
            raise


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
