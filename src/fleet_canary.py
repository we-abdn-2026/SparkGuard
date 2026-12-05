"""Controlled multi-stage canary deployment orchestration for Fleet (Slice 37).

Stages model switches (`switch`) and visual recipe distributions (`distribute-vision`)
as `Stage 0 (single canary station) -> live health & override-rate gate -> Stage 1..K batches`.
Any edge task failure, `unknown` feedback, offline state, capture/vision/line fault, or
override-rate breach automatically halts remaining batches (`halted_attention`).
Gateway restarts pause active rollouts (`paused_interrupted`) and NEVER auto-resend mutations.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable, Coroutine, Literal
import uuid

import httpx
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.fleet_diagnostics import summarize_station_telemetry
from src.fleet_jobs import FleetJobs, JobRequest
from src.fleet_registry import FleetRegistry
from src.llm.spark_client import OFFICIAL_WEIGHT_DIGESTS
from src.protocol import PROTOCOL_VERSION

ACTIVE_ROLLOUT_STATES = ("canary_running", "canary_ready", "batch_running", "batch_ready")


class CanaryRolloutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: Literal["switch", "distribute-vision"]
    target: str = Field(min_length=1, max_length=100)
    canary_station_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    remaining_stations: list[str] = Field(min_length=1, max_length=31)
    batch_size: int = Field(default=2, ge=1, le=16, strict=True)
    rollback_target: str | None = Field(default=None, max_length=100)
    max_override_rate: float = Field(default=0.35, ge=0.05, le=1.0)
    min_evaluated_incidents: int = Field(default=0, ge=0, le=50, strict=True)
    note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _validate_stations(self) -> "CanaryRolloutRequest":
        seen = {self.canary_station_id}
        for sid in self.remaining_stations:
            if sid in seen:
                raise ValueError("金丝雀工位与后续批次工位不能重复")
            seen.add(sid)
        if self.rollback_target is not None:
            cleaned = self.rollback_target.strip()
            self.rollback_target = cleaned or None
            if self.rollback_target == self.target:
                raise ValueError("回滚目标版本不能与本次发布目标版本相同")
        return self


class CanaryDecisionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    note: str = Field(default="", max_length=300)
    rollback_target: str | None = Field(default=None, max_length=100)


class CanaryStateConflict(RuntimeError):
    """Raised when a concurrent mutation changed a rollout's revision or status."""


class FleetCanaryStore:
    """Durable SQLite persistence for Fleet canary rollouts inside `FleetRegistry`."""

    def __init__(self, registry: FleetRegistry):
        self.registry = registry
        with registry.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS fleet_canary_rollouts ("
                "id TEXT PRIMARY KEY, created REAL NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS fleet_canary_status ON fleet_canary_rollouts(status, created)"
            )
            rows = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE status IN "
                "('canary_running','canary_ready','batch_running','batch_ready')"
            ).fetchall()
            now = time.time()
            for (raw,) in rows:
                record = json.loads(raw)
                if record.get("status") in ACTIVE_ROLLOUT_STATES:
                    record["status"] = "paused_interrupted"
                    record["revision"] = int(record.get("revision") or 1) + 1
                    record["updated"] = now
                    record["message"] = "集中入口重启，分批发布已暂停；请核对各工位任务终态后手动终止或回滚，不自动重发"
                    self._write(db, record)

    @staticmethod
    def _write(db: Any, record: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO fleet_canary_rollouts VALUES (?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, record=excluded.record",
            (
                record["id"],
                record["created"],
                record["status"],
                json.dumps(record, ensure_ascii=False),
            ),
        )

    def get(self, rollout_id: str) -> dict[str, Any]:
        with self.registry.connect() as db:
            row = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE id=?",
                (rollout_id,),
            ).fetchone()
        if not row:
            raise ValueError("金丝雀发布编排不存在")
        return json.loads(row[0])

    def active_stations(self) -> set[str]:
        busy: set[str] = set()
        with self.registry.connect() as db:
            rows = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE status IN "
                "('canary_running','canary_ready','batch_running','batch_ready')"
            ).fetchall()
        for (raw,) in rows:
            rec = json.loads(raw)
            for stage in rec.get("stages", []):
                busy.update(stage.get("stations", []))
        return busy

    def save(self, record: dict[str, Any]) -> dict[str, Any]:
        with self.registry.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._write(db, record)
        return record

    def save_if_revision(
        self,
        record: dict[str, Any],
        *,
        expected_revision: int,
        expected_status: str | None = None,
    ) -> dict[str, Any]:
        """Atomically persist `record` only if no concurrent `abort`/`rollback`/`advance` occurred."""
        with self.registry.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE id=?",
                (record["id"],),
            ).fetchone()
            if not row:
                raise ValueError("金丝雀发布编排不存在")
            current = json.loads(row[0])
            cur_rev = int(current.get("revision") or 1)
            if cur_rev != expected_revision or (
                expected_status is not None and current.get("status") != expected_status
            ):
                raise CanaryStateConflict(
                    f"金丝雀编排状态已并发变更（当前状态：{current.get('status')}），未覆盖最新终态"
                )
            record["revision"] = cur_rev + 1
            self._write(db, record)
        return record

    def create_with_initial_jobs(
        self,
        *,
        all_stations: list[str],
        canary_station_id: str,
        action: str,
        target: str,
        actor: str,
        build_record: Callable[[dict[str, int], list[dict[str, Any]]], dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Atomically validate station availability, create Stage 0 job(s), and persist rollout."""
        with self.registry.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active_rows = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE status IN "
                "('canary_running','canary_ready','batch_running','batch_ready')"
            ).fetchall()
            busy_canary: set[str] = set()
            for (raw,) in active_rows:
                for st in json.loads(raw).get("stages", []):
                    busy_canary.update(st.get("stations", []))
            overlap = [sid for sid in all_stations if sid in busy_canary]
            if overlap:
                raise ValueError(f"以下工位已在活动金丝雀编排中：{', '.join(overlap)}")

            busy_jobs = {
                r[0]
                for r in db.execute(
                    "SELECT station_id FROM fleet_jobs WHERE status IN ('queued','sending','running','unknown')"
                ).fetchall()
            }
            planned_revisions: dict[str, int] = {}
            canary_edge: dict[str, Any] | None = None
            for sid in all_stations:
                row = db.execute("SELECT * FROM inventory WHERE id=?", (sid,)).fetchone()
                if not row or not row["enabled"]:
                    raise ValueError(f"目标工位不存在或已停用：{sid}")
                if sid in busy_jobs:
                    raise ValueError(f"目标工位仍有进行中或结果待核对的维护任务：{sid}")
                planned_revisions[sid] = int(row["revision"])
                if sid == canary_station_id:
                    canary_edge = dict(row)

            assert canary_edge is not None
            job_rec = {
                "id": uuid.uuid4().hex,
                "station_id": canary_edge["id"],
                "station_revision": int(canary_edge["revision"]),
                "action": action,
                "target": target,
                "actor": actor,
                "created": time.time(),
                "status": "queued",
                "message": "等待发送",
                "edge_task_id": None,
                "finished": None,
            }
            FleetJobs.write(db, job_rec)
            rollout_rec = build_record(planned_revisions, [job_rec])
            self._write(db, rollout_rec)
        return rollout_rec, [job_rec]

    def transition_with_jobs(
        self,
        rollout_id: str,
        *,
        expected_revision: int,
        expected_status: str,
        station_ids: list[str],
        action: str,
        target: str | None,
        actor: str,
        expected_station_revisions: dict[str, int] | None = None,
        apply_fn: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Atomically verify rollout revision, insert `fleet_jobs` rows, and update rollout in one transaction."""
        deduped = list(dict.fromkeys(station_ids))
        if len(deduped) != len(station_ids):
            raise ValueError("同一请求不可重复选择工位")
        with self.registry.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT record FROM fleet_canary_rollouts WHERE id=?",
                (rollout_id,),
            ).fetchone()
            if not row:
                raise ValueError("金丝雀发布编排不存在")
            current = json.loads(row[0])
            cur_rev = int(current.get("revision") or 1)
            if cur_rev != expected_revision or current.get("status") != expected_status:
                raise CanaryStateConflict(
                    f"金丝雀编排状态已并发变更（当前状态：{current.get('status')}），未创建新维护任务"
                )

            busy = {
                r[0]
                for r in db.execute(
                    "SELECT station_id FROM fleet_jobs WHERE status IN ('queued','sending','running','unknown')"
                ).fetchall()
            }
            created_jobs: list[dict[str, Any]] = []
            for sid in deduped:
                inv = db.execute("SELECT * FROM inventory WHERE id=?", (sid,)).fetchone()
                if not inv or not inv["enabled"]:
                    raise ValueError(f"目标工位不存在或已停用：{sid}")
                if sid in busy:
                    raise ValueError(f"目标工位仍有进行中或结果待核对的维护任务：{sid}")
                if (
                    expected_station_revisions is not None
                    and sid in expected_station_revisions
                    and int(inv["revision"]) != int(expected_station_revisions[sid])
                ):
                    raise ValueError(f"待推进工位 {sid} 登记信息已变更，拒绝自动向新地址转移旧编排批次")
                jrec = {
                    "id": uuid.uuid4().hex,
                    "station_id": inv["id"],
                    "station_revision": int(inv["revision"]),
                    "action": action,
                    "target": target,
                    "actor": actor,
                    "created": time.time(),
                    "status": "queued",
                    "message": "等待发送",
                    "edge_task_id": None,
                    "finished": None,
                }
                FleetJobs.write(db, jrec)
                created_jobs.append(jrec)

            updated = apply_fn(current, created_jobs)
            updated["revision"] = cur_rev + 1
            self._write(db, updated)
        return updated, created_jobs

    def listing(self, before: int | None = None, limit: int = 20) -> dict[str, Any]:
        with self.registry.connect() as db:
            raw = db.execute(
                "SELECT record, rowid FROM fleet_canary_rollouts WHERE rowid < ? ORDER BY rowid DESC LIMIT ?",
                (before or 2**63 - 1, limit + 1),
            ).fetchall()
        items = [json.loads(r[0]) for r in raw[:limit]]
        next_cursor = raw[limit - 1][1] if len(raw) > limit else None
        return {"items": items, "next_cursor": next_cursor}


def _validate_target_identity(action: str, target: str, catalog: Any) -> None:
    if action == "distribute-vision":
        try:
            catalog.asset_path(target)
        except ValueError as exc:
            raise HTTPException(422, f"视觉配方未登记或不可用：{exc}") from exc
    elif target not in OFFICIAL_WEIGHT_DIGESTS:
        raise HTTPException(422, "仅支持官方 Spark 模型候选")


def install_canary(
    app: Any,
    registry: FleetRegistry,
    access: Any,
    *,
    jobs: FleetJobs,
    catalog: Any,
    spawn_job: Callable[[str], None],
    reconcile_job_fn: Callable[[dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]],
) -> FleetCanaryStore:
    """Mount admin-only `/api/fleet/canary*` endpoints onto the Fleet gateway."""
    store = FleetCanaryStore(registry)
    app.state.fleet_canary = store

    def _headers(edge: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": "Bearer " + edge["key"], "X-Spark-Station-Id": edge["id"]}

    async def _probe_station_health(
        edge: dict[str, Any],
        *,
        override_since_utc: float | None = None,
    ) -> dict[str, Any]:
        if not edge or not edge.get("enabled"):
            return summarize_station_telemetry(
                edge or {"id": "unknown", "name": "unknown", "enabled": False},
                state=None,
                forecasting=None,
                error="工位已停用或不存在",
            )
        try:
            resp = await app.state.client.get(
                edge["endpoint"] + "/api/state?history_token=canary-eval",
                headers=_headers(edge),
                timeout=4,
            )
            if (
                resp.headers.get("x-spark-station-id") != edge["id"]
                or resp.headers.get("x-spark-protocol") != PROTOCOL_VERSION
            ):
                raise ValueError("工位身份或协议不兼容")
            resp.raise_for_status()
            state = resp.json()
            if not isinstance(state, dict) or state.get("station", {}).get("id") != edge["id"]:
                raise ValueError("工位状态身份不一致")
            forecasting: dict[str, Any] | None = None
            query_suffix = (
                f"?override_since_utc={override_since_utc:.6f}"
                if override_since_utc is not None and override_since_utc > 0
                else ""
            )
            try:
                f_resp = await app.state.client.get(
                    edge["endpoint"] + "/api/forecasting" + query_suffix,
                    headers=_headers(edge),
                    timeout=4,
                )
                if (
                    f_resp.status_code == 200
                    and f_resp.headers.get("x-spark-station-id") == edge["id"]
                    and f_resp.headers.get("x-spark-protocol") == PROTOCOL_VERSION
                ):
                    forecasting = f_resp.json()
            except (httpx.HTTPError, ValueError, TypeError):
                forecasting = None
            return summarize_station_telemetry(
                edge,
                state=state,
                forecasting=forecasting,
                observed_at=time.time(),
            )
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return summarize_station_telemetry(
                edge,
                state=None,
                forecasting=None,
                error="金丝雀观测期边缘连接失败或身份不匹配",
            )

    def _stage_since_utc(record: dict[str, Any], sid: str) -> float | None:
        for stg in record.get("stages") or []:
            if sid in (stg.get("stations") or []):
                val = stg.get("dispatched_at") or record.get("created")
                if isinstance(val, (int, float)) and val > 0:
                    return float(val)
        return None

    def _inspect_station_gate(
        sid: str,
        telemetry: dict[str, Any],
        *,
        record: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        """Return `(halt_reasons, wait_reasons)` for one deployed station."""
        halts: list[str] = []
        waits: list[str] = []
        if telemetry["status"] != "online":
            halts.append(f"工位 {sid} 离线或身份无法核验：{telemetry.get('error') or telemetry['status']}")
            return halts, waits
        rt = telemetry["runtime"]
        det = telemetry["detection"]
        if rt["capture_error"]:
            halts.append(f"工位 {sid} 存在采集错误：{rt['capture_error']}")
        if rt["vision_error"]:
            halts.append(f"工位 {sid} 存在视觉运行错误：{rt['vision_error']}")
        if rt.get("latest_detection_status") not in (None, "", "ok"):
            halts.append(
                f"工位 {sid} 当前帧检测状态异常（{rt['latest_detection_status']}"
                f"{'：' + rt['latest_detection_error'] if rt.get('latest_detection_error') else ''}），不可视为健康通过"
            )
        if rt["line_state"] in ("stopped", "unknown", "pending"):
            halts.append(f"工位 {sid} 模拟产线控制处于非正常放行态（{rt['line_state']}）")
        if record["action"] == "switch" and (
            rt["model_name"] != record["target"] or not rt["model_connected"]
        ):
            halts.append(
                f"工位 {sid} 当前语言模型未稳定连接至目标 {record['target']}（当前：{rt['model_name'] or '未配置'}）"
            )
        if record["action"] == "distribute-vision":
            if (
                det.get("vision_model_id") != record["target"]
                or det.get("inspection_kind") != "local_visual"
                or rt.get("vision_status") not in ("ready", "processing")
            ):
                waits.append(
                    f"工位 {sid} 尚未显式加载并就绪目标视觉配方 {record['target'][:12]}…"
                    f"（当前状态：{rt.get('vision_status') or 'disabled'}，当前模型：{det.get('vision_model_id') or '未加载'}；"
                    "登记不自动启用，请在金丝雀工位显式加载并完成试跑观测后再推进）"
                )
            elif not telemetry.get("has_baseline") or not telemetry.get("has_latest_observation"):
                waits.append(
                    f"工位 {sid} 加载目标视觉配方后尚未重建正常基线并完成试跑帧观测，暂不能判定试跑安全"
                )
        requested_since = _stage_since_utc(record, sid)
        window_start = det.get("override_window_start_utc")
        window_verified = (
            requested_since is None
            or (
                isinstance(window_start, (int, float))
                and abs(float(window_start) - float(requested_since)) <= 0.05
            )
        )
        if not det.get("override_telemetry_available"):
            waits.append(f"工位 {sid} 推翻率与预测健康统计暂不可读（/api/forecasting 未返回有效统计），门禁保持待核对")
        elif not window_verified:
            waits.append(
                f"工位 {sid} 返回的推翻率统计未限定至本阶段起始时间窗（window_start_utc={window_start}），门禁保持待核对"
            )
        else:
            effective_rate = det.get("max_cohort_override_rate")
            if effective_rate is None and det["evaluated_incidents"] >= 1:
                effective_rate = det["override_rate"]
            if (
                effective_rate is not None
                and effective_rate > float(record["max_override_rate"])
            ):
                halts.append(
                    f"工位 {sid} 本阶段人工误报推翻率 {effective_rate:.0%} 超过门禁上限 {record['max_override_rate']:.0%}"
                )
            conflict_cnt = int(det.get("all_conflict_incidents") if det.get("all_conflict_incidents") is not None else (det.get("conflict_incidents") or 0))
            if conflict_cnt > 0:
                halts.append(
                    f"工位 {sid} 本阶段存在 {conflict_cnt} 条证据冲突记录，触发熔断人工核查"
                )
            unavail_cnt = int(det.get("all_upstream_unavailable_incidents") if det.get("all_upstream_unavailable_incidents") is not None else (det.get("upstream_unavailable_incidents") or 0))
            if unavail_cnt > 0:
                halts.append(
                    f"工位 {sid} 本阶段存在 {unavail_cnt} 条上游检测缺失／失败告警，不得视为安全通过"
                )
            unrev_cnt = int(det.get("all_unreviewed_incidents") if det.get("all_unreviewed_incidents") is not None else (det.get("unreviewed_incidents") or 0))
            if unrev_cnt > 0:
                waits.append(
                    f"工位 {sid} 本阶段仍有 {unrev_cnt} 条新增告警未完成人工复核，暂不能判定推翻率安全"
                )
            insuff_cnt = int(det.get("all_insufficient_incidents") if det.get("all_insufficient_incidents") is not None else (det.get("insufficient_incidents") or 0))
            if insuff_cnt > 0:
                waits.append(
                    f"工位 {sid} 本阶段存在 {insuff_cnt} 条证据不足结论，不得补成安全观测，请补充有效复核证据"
                )
            min_eval = int(record.get("min_evaluated_incidents") or 0)
            if det["evaluated_incidents"] < min_eval:
                waits.append(
                    f"工位 {sid} 本阶段已完成复核配对数 {det['evaluated_incidents']}/{min_eval}，未达最小观测样本门禁"
                )
        return halts, waits

    async def _verify_deployed_stages(
        record: dict[str, Any],
        upto_stage_idx: int,
    ) -> tuple[list[str], list[str], list[dict[str, Any]]]:
        """Verify registry revisions + live health/override gates for all stages `0..upto_stage_idx`."""
        halts: list[str] = []
        waits: list[str] = []
        station_checks: list[dict[str, Any]] = []
        planned_revs = record.get("station_revisions") or {}
        for check_stage in record["stages"][: upto_stage_idx + 1]:
            since_utc = check_stage.get("dispatched_at") or record.get("created")
            for sid in check_stage["stations"]:
                edge = registry.get(sid)
                planned_rev = planned_revs.get(sid)
                if edge is None:
                    halts.append(f"工位 {sid} 已从集中注册表移除，登记变更不转移旧编排证据")
                    continue
                if planned_rev is not None and int(edge.get("revision") or 0) != int(planned_rev):
                    halts.append(
                        f"工位 {sid} 登记配置已变更（计划版本 v{planned_rev} -> 当前 v{edge.get('revision')}），登记变更不转移旧任务证据"
                    )
                    continue
                telemetry = await _probe_station_health(edge, override_since_utc=since_utc)
                station_checks.append(telemetry)
                s_halts, s_waits = _inspect_station_gate(sid, telemetry, record=record)
                halts.extend(s_halts)
                waits.extend(s_waits)
        return halts, waits, station_checks

    @app.get("/api/fleet/canary")
    def list_canary_rollouts(
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict[str, Any]:
        return store.listing(before=before, limit=limit)

    @app.post("/api/fleet/canary")
    async def create_canary_rollout(command: CanaryRolloutRequest, request: Request) -> dict[str, Any]:
        _validate_target_identity(command.action, command.target, catalog)
        if command.rollback_target is not None:
            _validate_target_identity(command.action, command.rollback_target, catalog)

        all_stations = [command.canary_station_id, *command.remaining_stations]
        actor = access.actor(request)["username"]

        def _build_initial_record(
            planned_revisions: dict[str, int],
            canary_jobs: list[dict[str, Any]],
        ) -> dict[str, Any]:
            now = time.time()
            stages: list[dict[str, Any]] = [
                {
                    "index": 0,
                    "kind": "canary",
                    "stations": [command.canary_station_id],
                    "job_ids": [j["id"] for j in canary_jobs],
                    "status": "dispatched",
                    "dispatched_at": now,
                    "verified_at": None,
                    "evaluation": None,
                }
            ]
            rem = list(command.remaining_stations)
            for batch_idx, offset in enumerate(range(0, len(rem), command.batch_size), start=1):
                chunk = rem[offset : offset + command.batch_size]
                stages.append(
                    {
                        "index": batch_idx,
                        "kind": "batch",
                        "stations": chunk,
                        "job_ids": [],
                        "status": "pending",
                        "dispatched_at": None,
                        "verified_at": None,
                        "evaluation": None,
                    }
                )
            return {
                "id": uuid.uuid4().hex,
                "revision": 1,
                "created": now,
                "updated": now,
                "finished": None,
                "actor": actor,
                "action": command.action,
                "target": command.target,
                "rollback_target": command.rollback_target,
                "max_override_rate": command.max_override_rate,
                "min_evaluated_incidents": command.min_evaluated_incidents,
                "batch_size": command.batch_size,
                "note": command.note,
                "station_revisions": planned_revisions,
                "status": "canary_running",
                "current_stage": 0,
                "message": f"已向金丝雀工位 {command.canary_station_id} 下发任务；后续 {len(stages) - 1} 批保持待命",
                "stages": stages,
                "rollback": None,
            }

        try:
            record, canary_jobs = store.create_with_initial_jobs(
                all_stations=all_stations,
                canary_station_id=command.canary_station_id,
                action=command.action,
                target=command.target,
                actor=actor,
                build_record=_build_initial_record,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

        for job in canary_jobs:
            spawn_job(job["id"])
        return record

    @app.post("/api/fleet/canary/{rollout_id}/evaluate")
    async def evaluate_canary_stage(rollout_id: str) -> dict[str, Any]:
        try:
            record = store.get(rollout_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

        if record["status"] not in ACTIVE_ROLLOUT_STATES:
            raise HTTPException(409, f"当前编排状态为 {record['status']}，不可继续执行阶段观测门禁")

        expected_rev = int(record.get("revision") or 1)
        expected_status = str(record["status"])

        stage_idx = int(record["current_stage"])
        stage = record["stages"][stage_idx]
        job_summaries: list[dict[str, Any]] = []
        for jid in stage["job_ids"]:
            jrec = jobs.get(jid)
            if jrec["status"] == "running" and jrec.get("edge_task_id"):
                jrec = await reconcile_job_fn(jrec)
            job_summaries.append(
                {
                    "id": jrec["id"],
                    "station_id": jrec["station_id"],
                    "status": jrec["status"],
                    "message": jrec.get("message", ""),
                }
            )

        now = time.time()
        if any(j["status"] in ("queued", "sending", "running") for j in job_summaries):
            stage["evaluation"] = {
                "checked_at": now,
                "passed": False,
                "gate": "waiting_for_jobs",
                "reasons": ["当前批次仍有边缘任务在途，等待任务终态后再核验健康度"],
                "jobs": job_summaries,
                "stations": [],
            }
            record["updated"] = now
            try:
                return store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
            except CanaryStateConflict as exc:
                raise HTTPException(409, str(exc)) from exc

        halt_reasons: list[str] = []
        wait_reasons: list[str] = []
        for j in job_summaries:
            if j["status"] != "succeeded":
                halt_reasons.append(
                    f"工位 {j['station_id']} 任务未成功（状态：{j['status']}，原因：{j['message'] or '无'}）"
                )

        # Probe ALL already-dispatched stages (0 .. stage_idx) with registry revision checks!
        dep_halts, dep_waits, station_checks = await _verify_deployed_stages(record, stage_idx)
        halt_reasons.extend(dep_halts)
        wait_reasons.extend(dep_waits)

        if halt_reasons:
            stage["status"] = "failed_gate"
            stage["evaluation"] = {
                "checked_at": now,
                "passed": False,
                "gate": "halted_attention",
                "reasons": halt_reasons,
                "jobs": job_summaries,
                "stations": station_checks,
            }
            for later in record["stages"][stage_idx + 1 :]:
                if later["status"] == "pending":
                    later["status"] = "blocked"
            record["status"] = "halted_attention"
            record["updated"] = now
            record["finished"] = now
            record["message"] = "阶段门禁触发熔断：" + "；".join(halt_reasons)[:300]
            try:
                return store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
            except CanaryStateConflict as exc:
                raise HTTPException(409, str(exc)) from exc

        if wait_reasons:
            stage["status"] = "dispatched"
            stage["evaluation"] = {
                "checked_at": now,
                "passed": False,
                "gate": "waiting_for_telemetry",
                "reasons": wait_reasons,
                "jobs": job_summaries,
                "stations": station_checks,
            }
            record["status"] = "canary_running" if stage_idx == 0 else "batch_running"
            record["updated"] = now
            record["message"] = "阶段门禁待补充核对：" + "；".join(wait_reasons)[:300]
            try:
                return store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
            except CanaryStateConflict as exc:
                raise HTTPException(409, str(exc)) from exc

        stage["status"] = "verified"
        stage["verified_at"] = now
        stage["evaluation"] = {
            "checked_at": now,
            "passed": True,
            "gate": "verified",
            "reasons": [],
            "jobs": job_summaries,
            "stations": station_checks,
        }
        record["updated"] = now
        if stage_idx >= len(record["stages"]) - 1:
            record["status"] = "succeeded"
            record["finished"] = now
            record["message"] = f"全部 {len(record['stages'])} 个发布阶段均已通过健康门禁并完成"
        else:
            record["status"] = "canary_ready" if stage_idx == 0 else "batch_ready"
            next_stage = record["stages"][stage_idx + 1]
            record["message"] = (
                f"第 {stage_idx + 1}/{len(record['stages'])} 阶段已通过门禁；"
                f"可显式推进下一批（{len(next_stage['stations'])} 台工位）"
            )
        try:
            return store.save_if_revision(
                record,
                expected_revision=expected_rev,
                expected_status=expected_status,
            )
        except CanaryStateConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/fleet/canary/{rollout_id}/advance")
    async def advance_canary_stage(
        rollout_id: str,
        command: CanaryDecisionCommand,
        request: Request,
    ) -> dict[str, Any]:
        try:
            record = store.get(rollout_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

        if record["status"] not in ("canary_ready", "batch_ready"):
            raise HTTPException(409, "必须先完成当前阶段观测并通过健康门禁，才可推进下一批次")

        expected_rev = int(record.get("revision") or 1)
        expected_status = str(record["status"])
        cur_idx = int(record["current_stage"])
        if record["stages"][cur_idx]["status"] != "verified" or cur_idx + 1 >= len(record["stages"]):
            raise HTTPException(409, "没有可推进的待发批次")

        next_stage = record["stages"][cur_idx + 1]
        planned_revs = record.get("station_revisions") or {}

        # Re-verify all already-deployed stages (including station_revisions!) right before advancing!
        pre_advance_halts, pre_advance_waits, _ = await _verify_deployed_stages(record, cur_idx)

        if pre_advance_halts:
            now_halt = time.time()
            record["stages"][cur_idx]["status"] = "failed_gate"
            for later in record["stages"][cur_idx + 1 :]:
                if later["status"] == "pending":
                    later["status"] = "blocked"
            record["status"] = "halted_attention"
            record["updated"] = now_halt
            record["finished"] = now_halt
            record["message"] = "推进前重验已发布工位触发熔断：" + "；".join(pre_advance_halts)[:300]
            try:
                store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
            except CanaryStateConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            raise HTTPException(409, record["message"])

        if pre_advance_waits:
            now_wait = time.time()
            record["stages"][cur_idx]["status"] = "dispatched"
            record["status"] = "canary_running" if cur_idx == 0 else "batch_running"
            record["updated"] = now_wait
            record["message"] = "推进前重验发现推翻率或待复核证据未就绪：" + "；".join(pre_advance_waits)[:300]
            try:
                store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
            except CanaryStateConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            raise HTTPException(409, record["message"])

        actor = access.actor(request)["username"]

        def _apply_advance(
            current_rec: dict[str, Any],
            batch_jobs: list[dict[str, Any]],
        ) -> dict[str, Any]:
            now_adv = time.time()
            target_stage = current_rec["stages"][cur_idx + 1]
            target_stage["job_ids"] = [j["id"] for j in batch_jobs]
            target_stage["status"] = "dispatched"
            target_stage["dispatched_at"] = now_adv
            current_rec["current_stage"] = cur_idx + 1
            current_rec["status"] = "batch_running"
            current_rec["updated"] = now_adv
            current_rec["message"] = (
                f"已由 {actor} 推进第 {cur_idx + 2}/{len(current_rec['stages'])} 批"
                f"（工位：{', '.join(target_stage['stations'])}）"
            )
            return current_rec

        try:
            record, batch_jobs = store.transition_with_jobs(
                rollout_id,
                expected_revision=expected_rev,
                expected_status=expected_status,
                station_ids=next_stage["stations"],
                action=record["action"],
                target=record["target"],
                actor=actor,
                expected_station_revisions={k: int(v) for k, v in planned_revs.items()},
                apply_fn=_apply_advance,
            )
        except (CanaryStateConflict, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

        for job in batch_jobs:
            spawn_job(job["id"])
        return record

    @app.post("/api/fleet/canary/{rollout_id}/abort")
    def abort_canary_rollout(
        rollout_id: str,
        command: CanaryDecisionCommand,
        request: Request,
    ) -> dict[str, Any]:
        try:
            record = store.get(rollout_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

        if record["status"] in ("succeeded", "aborted", "rolled_back"):
            raise HTTPException(409, f"编排已处于终态 {record['status']}")

        expected_rev = int(record.get("revision") or 1)
        expected_status = str(record["status"])
        actor = access.actor(request)["username"]
        now = time.time()
        for stage in record["stages"]:
            if stage["status"] in ("pending", "blocked"):
                stage["status"] = "skipped"
        record["status"] = "aborted"
        record["updated"] = now
        record["finished"] = now
        note_suffix = f"（{command.note.strip()}）" if command.note.strip() else ""
        record["message"] = f"已由 {actor} 终止后续批次下发{note_suffix}"
        try:
            return store.save_if_revision(
                record,
                expected_revision=expected_rev,
                expected_status=expected_status,
            )
        except CanaryStateConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/fleet/canary/{rollout_id}/rollback")
    async def rollback_canary_rollout(
        rollout_id: str,
        command: CanaryDecisionCommand,
        request: Request,
    ) -> dict[str, Any]:
        try:
            record = store.get(rollout_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

        if record["status"] not in (
            "halted_attention",
            "aborted",
            "paused_interrupted",
            "canary_ready",
            "batch_ready",
            "succeeded",
        ):
            raise HTTPException(409, f"当前状态 {record['status']} 不允许直接发起回滚，请先等待或终止在途任务")

        resolved_target = (command.rollback_target or "").strip() or record.get("rollback_target")
        if resolved_target == record["target"]:
            raise HTTPException(422, "回滚目标不能与原发布目标相同")

        if record["action"] == "distribute-vision":
            if not resolved_target:
                raise HTTPException(422, "视觉配方回滚必须指定父版本或回滚目标配方 ID")
            _validate_target_identity("distribute-vision", resolved_target, catalog)
            rb_action: Literal["switch", "rollback", "distribute-vision"] = "distribute-vision"
            rb_target: str | None = resolved_target
        else:
            if resolved_target:
                _validate_target_identity("switch", resolved_target, catalog)
                rb_action = "switch"
                rb_target = resolved_target
            else:
                rb_action = "rollback"
                rb_target = None

        expected_rev = int(record.get("revision") or 1)
        expected_status = str(record["status"])
        dispatched_stations: list[str] = []
        dispatched_revisions: dict[str, int] = dict(record.get("station_revisions") or {})
        for stage in record["stages"]:
            if stage["job_ids"]:
                for jid in stage["job_ids"]:
                    try:
                        jrec = jobs.get(jid)
                        if jrec.get("station_revision") is not None:
                            dispatched_revisions[jrec["station_id"]] = int(jrec["station_revision"])
                    except ValueError:
                        pass
                for sid in stage["stations"]:
                    if sid not in dispatched_stations:
                        dispatched_stations.append(sid)

        with registry.connect() as db:
            busy_or_unknown = {
                r[0]
                for r in db.execute(
                    "SELECT station_id FROM fleet_jobs WHERE status IN ('queued','sending','running','unknown')"
                ).fetchall()
            }
            inventory_map = {
                r["id"]: (bool(r["enabled"]), int(r["revision"]))
                for r in db.execute("SELECT id, enabled, revision FROM inventory").fetchall()
            }

        eligible: list[str] = []
        skipped_attention: list[dict[str, str]] = []
        for sid in dispatched_stations:
            inv = inventory_map.get(sid)
            if not inv or not inv[0]:
                skipped_attention.append({"station_id": sid, "reason": "工位已停用或不存在，未自动发送回滚"})
            elif sid in busy_or_unknown:
                skipped_attention.append(
                    {"station_id": sid, "reason": "工位仍有在途或结果未知任务；遵循契约不自动重发，请人工核对后再回滚"}
                )
            elif sid in dispatched_revisions and inv[1] != dispatched_revisions[sid]:
                skipped_attention.append(
                    {
                        "station_id": sid,
                        "reason": (
                            f"工位登记版本已变更（发布时 v{dispatched_revisions[sid]}，当前 v{inv[1]}）；"
                            "遵循契约不向新地址转移回滚任务，请人工核对原边缘"
                        ),
                    }
                )
            else:
                eligible.append(sid)

        actor = access.actor(request)["username"]

        def _apply_rollback(
            current_rec: dict[str, Any],
            rb_jobs: list[dict[str, Any]],
        ) -> dict[str, Any]:
            now_rb = time.time()
            for st in current_rec["stages"]:
                if st["status"] in ("pending", "blocked"):
                    st["status"] = "skipped"
            current_rec["status"] = "rolled_back"
            current_rec["updated"] = now_rb
            current_rec["finished"] = now_rb
            current_rec["rollback"] = {
                "triggered_at": now_rb,
                "actor": actor,
                "action": rb_action,
                "target": rb_target,
                "dispatched_stations": eligible,
                "job_ids": [j["id"] for j in rb_jobs],
                "skipped_attention_stations": skipped_attention,
                "note": command.note.strip(),
            }
            current_rec["message"] = (
                f"已向 {len(eligible)} 台已触达工位下发显式回滚任务"
                + (f"；{len(skipped_attention)} 台待核对工位未自动重发" if skipped_attention else "")
            )
            return current_rec

        try:
            if eligible:
                record, rb_jobs = store.transition_with_jobs(
                    rollout_id,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                    station_ids=eligible,
                    action=rb_action,
                    target=rb_target,
                    actor=actor,
                    expected_station_revisions={
                        sid: dispatched_revisions[sid]
                        for sid in eligible
                        if sid in dispatched_revisions
                    },
                    apply_fn=_apply_rollback,
                )
            else:
                record = _apply_rollback(record, [])
                record = store.save_if_revision(
                    record,
                    expected_revision=expected_rev,
                    expected_status=expected_status,
                )
                rb_jobs = []
        except (CanaryStateConflict, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

        for job in rb_jobs:
            spawn_job(job["id"])
        return record

    return store
