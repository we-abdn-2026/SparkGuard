"""Short-lock identity capture and lock-free historical evidence queries."""

from copy import deepcopy
from dataclasses import dataclass
import time
from typing import TYPE_CHECKING, Any

from src.datasets import DatasetStore, digest
from src.evaluation import compare_replays, evaluate_replay
from src.fault_cases import inspect_incident_fault_case, retrieve_similar_fault_cases
from src.hard_cases import inspect_incident_hard_case
from src.human_facts import IncidentNotFoundError, project_assessment
from src.inspection.results import ResultStore
from src.monitoring.measurement import replay_measurement
from src.monitoring.measurement_v1 import replay_measurement as legacy_replay_measurement
from src.storage import EvidenceStore

if TYPE_CHECKING:
    from src.api.service import Workstation
    from src.asset_io import SharedAssets


@dataclass(frozen=True)
class HistoryContext:
    store: EvidenceStore
    session: str
    baseline_generation: int
    frame_count: int
    baseline: dict[str, Any] | None
    alert: dict[str, Any]
    datasets: DatasetStore
    results: ResultStore
    shared_assets: "SharedAssets | None" = None


def capture_history(station: "Workstation") -> HistoryContext:
    """Capture query identity under a brief workstation lock without doing I/O."""
    with station.lock:
        monitor = station.monitor
        return HistoryContext(
            store=monitor.store,
            session=monitor.session,
            baseline_generation=monitor.baseline_generation,
            frame_count=monitor.frame_count,
            baseline=deepcopy(monitor.baseline),
            alert=deepcopy(monitor.alerts.snapshot()),
            datasets=station.datasets,
            results=station.results,
            shared_assets=station.shared_assets,
        )


class HistoryQueries:
    """Execute SQLite, dataset, export and evaluation reads outside the workstation lock."""

    def __init__(self, context: HistoryContext):
        self.context = context

    def sessions(self, limit: int = 30, offset: int = 0) -> list[dict[str, Any]]:
        return self.context.store.sessions(limit, offset)

    def inbox(self, limit: int = 20, before: int | None = None) -> dict[str, Any]:
        return self.context.store.pending_incidents(limit, before)

    def baselines(self, session: str | None = None) -> list[dict[str, Any]]:
        return self.context.store.events(session or self.context.session, kind="baseline")

    def lifecycle_events(self, session: str, incident_id: int) -> list[dict[str, Any]]:
        events = [
            *self.context.store.all_events(session, kind="incident_recovered", incident_id=incident_id),
            *self.context.store.all_events(session, kind="incident_closed", incident_id=incident_id),
        ]
        return sorted(events, key=lambda event: event["id"])

    def incident_lifecycle(self, session: str, event: dict[str, Any], lifecycle: list[dict[str, Any]]) -> dict[str, Any]:
        related = [item for item in lifecycle if item["payload"]["incident_id"] == event["id"]]
        if related:
            latest = related[-1]
            return {
                "state": "recovered" if latest["kind"] == "incident_recovered" else "closed",
                "reason": latest["payload"]["reason"],
                "frame": latest["payload"]["frame"],
                "created": latest["created"],
            }
        if event["payload"]["trigger"] == "operator_bookmark":
            return {"state": "bookmark"}
        alert = self.context.alert
        episode = alert.get("episode") or {}
        active = (
            session == self.context.session
            and bool(alert.get("active"))
            and episode.get("incident_id") == event["id"]
        )
        return {"state": "active" if active else "unresolved"}

    def incidents(self, session: str, *, limit: int = 200, before: int | None = None,
                  status: str = "all", search: str = "", page: bool = False,
                  frame: int | None = None, baseline_generation: int | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        result = self.context.store.incident_page(
            session, limit=limit, before=before, status=status, search=search,
            frame=frame, baseline_generation=baseline_generation, include_terminal=True,
        )
        for item in result["items"]:
            if item.get("assessment") is not None:
                item["assessment"] = project_assessment(item["assessment"])
            if "terminal" in item:
                terminal = item.pop("terminal")
                lifecycle = [terminal] if terminal is not None else []
            else:
                lifecycle = self.lifecycle_events(session, item["id"])
            item["lifecycle"] = self.incident_lifecycle(session, {"id": item["id"], "payload": item}, lifecycle)
        return result if page else result["items"]

    def incident_bundle(self, session: str, event_id: int) -> dict[str, Any]:
        store = self.context.store
        try:
            event = store.event(session, event_id)
        except ValueError as exc:
            raise IncidentNotFoundError(str(exc)) from exc
        if event["kind"] != "incident":
            raise IncidentNotFoundError("Not an incident")
        related = {
            kind: store.all_events(session, kind=kind, incident_id=event_id)
            for kind in ("incident_assessment", "model_review", "model_error", "incident_updated")
        }
        assessments = [
            {**item, "payload": project_assessment(item["payload"])}
            for item in related["incident_assessment"]
        ]
        latest_assessment_id = assessments[-1]["id"] if assessments else None
        latest_assessment_payload = (
            related["incident_assessment"][-1]["payload"]
            if related["incident_assessment"]
            else None
        )
        current_sha256, hard_case = inspect_incident_hard_case(
            store=store,
            shared_assets=self.context.shared_assets,
            session=session,
            incident_id=event_id,
            hydrated_incident_payload=event["payload"],
            latest_assessment_id=latest_assessment_id,
        )
        lifecycle = self.lifecycle_events(session, event_id)
        lifecycle_for_incident = [
            item for item in lifecycle if item["payload"]["incident_id"] == event_id
        ]
        fault_case = inspect_incident_fault_case(
            store=store,
            session=session,
            incident_id=event_id,
            hydrated_incident_payload=event["payload"],
            latest_assessment_id=latest_assessment_id,
            latest_assessment_payload=latest_assessment_payload,
            lifecycle_events=lifecycle_for_incident,
        )
        snapshot = event["payload"].get("snapshot")
        similar_cases = (
            retrieve_similar_fault_cases(
                store,
                snapshot,
                session=session,
                incident_id=event_id,
                incident_payload=event["payload"],
            )
            if isinstance(snapshot, dict)
            else []
        )
        return {
            "event": event,
            "assessments": assessments,
            "reviews": related["model_review"],
            "errors": related["model_error"],
            "updates": related["incident_updated"],
            "lifecycle": self.incident_lifecycle(session, event, lifecycle),
            "lifecycle_events": lifecycle_for_incident,
            "current_image_sha256": current_sha256,
            "hard_case": hard_case,
            "fault_case": fault_case,
            "similar_cases": similar_cases,
        }

    def replay_history(self) -> list[dict[str, Any]]:
        history = []
        for session in self.context.store.sessions(limit=100):
            baselines = self.context.store.events(session["session"], kind="baseline", limit=1)
            if baselines and "replay" in baselines[0]["payload"]:
                replay = baselines[0]["payload"]["replay"]
                history.append({
                    **session,
                    "dataset_id": replay["config"]["dataset_id"],
                    "fingerprint": replay["fingerprint"],
                    "inspection_source": replay["config"].get("inspection_source", {
                        "kind": "reference_residual_demo", "provenance": "synthetic_fixture",
                    }),
                })
        return history

    def export_replay(self, session: str | None = None) -> dict[str, Any]:
        target = session or self.context.session
        baselines = self.context.store.events(target, limit=1, kind="baseline")
        if not baselines or "replay" not in baselines[0]["payload"]:
            raise ValueError("此会话没有数据集回放")
        provenance = baselines[0]["payload"]["replay"]
        config = provenance["config"]
        manifest = self.context.datasets.load(config["dataset_id"])
        results = []
        for event in self.context.store.all_events(target, kind="frame"):
            payload = event["payload"]
            measured = (
                legacy_replay_measurement(payload)
                if config.get("measurement_version", 1) == 1
                else replay_measurement(payload)
            )
            results.append({
                **measured,
                "measurement_sha256": digest(measured),
                "sample": payload["sample"],
                "vision_ms": payload["vision_ms"],
            })
        total = len(config["evaluation_ids"])
        return {
            "schema_version": 1,
            "session": target,
            "replay": {
                "dataset_id": config["dataset_id"],
                "name": manifest["name"],
                "position": len(results),
                "total": total,
                "completed": len(results) == total,
                "fingerprint": provenance["fingerprint"],
            },
            **({"provenance": {"orchestration": provenance["orchestration"]}}
               if "orchestration" in provenance else {}),
            "config": config,
            "dataset": manifest,
            "results": results,
            "inspection_results": (
                self.context.results.load(config["inspection_source"]["result_id"])
                if config.get("inspection_source", {}).get("kind") == "external_results"
                else None
            ),
            "results_sha256": digest([item["measurement_sha256"] for item in results]),
            "label_provenance": "imported_user_annotations_not_independently_verified",
            "scope": "Fixed input/order/config; no claim of ground-truth accuracy or deterministic model output.",
        }

    def evaluate_replay(self, session: str) -> dict[str, Any]:
        return evaluate_replay(self.export_replay(session))

    def compare_replays(self, left: str, right: str) -> dict[str, Any]:
        return compare_replays(self.export_replay(left), self.export_replay(right))

    def export_session(self, station_id: str):
        store = self.context.store
        session = self.context.session
        metadata = {
            "baseline": self.context.baseline,
            "exported": time.time(),
            "station_id": station_id,
            "disclaimer": (
                "Synthetic/injected records are not field validation. "
                "Scores are heuristic; software-only simulated line control; no physical actuation."
            ),
        }
        return store.export_session(session, metadata)
