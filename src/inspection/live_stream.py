"""Bounded, monotonic-TTL live upstream inspection evidence stream (`inspection-live-stream-v1`).

Zero frozen files (`src/inspection/results.py`, `src/monitoring/*.py`) are modified.
Queue operations use an internal lock and never acquire `Workstation.lock` or touch SQLite.
"""

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.inspection.results import Alignment, Producer, Text
from src.monitoring import DetectionRecord
from src.sqlite_store import connect

LIVE_STREAM_CONTRACT = "inspection-live-stream-v1"
FRAME_DIGEST_PROTOCOL = "spark-frame-bgr640x480-u8-v1"
PREFERENCE_KEY_STREAM = "inspection_stream_config"
MAX_PUSH_BODY_BYTES = 64 * 1024
MAX_TOMBSTONES = 2048
MAX_CONSUMED_PAYLOAD_DIGESTS = 2048
TOMBSTONE_TTL_SECONDS = 60.0


def _payload_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()

_FRAME_HEADER = b"spark-frame-bgr640x480-u8-v1\x00640\x00480\x003\x00uint8\x00bgr\x00"


class StreamQueueFullError(RuntimeError):
    """Raised when the bounded unconsumed result queue is at capacity (HTTP 429)."""


class StreamConflictError(RuntimeError):
    """Raised on stale stream_epoch, finalized frame, identity mismatch, or conflicting payload (HTTP 409)."""

    def __init__(self, message: str, *, code: str):
        super().__init__(message)
        self.code = code


def compute_normalized_frame_digest(frame: np.ndarray) -> str:
    """Compute SHA-256 of fixed header + contiguous 640x480 uint8 BGR pixel buffer."""
    if not isinstance(frame, np.ndarray) or frame.shape != (480, 640, 3) or frame.dtype != np.uint8:
        raise ValueError("实时流帧摘要仅接受归一化 640x480 uint8 BGR 图像")
    contiguous = np.ascontiguousarray(frame, dtype=np.uint8)
    hasher = hashlib.sha256(_FRAME_HEADER)
    hasher.update(memoryview(contiguous))
    return hasher.hexdigest()


class StreamResultPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    status: Literal["ok", "error", "timeout", "missing"]
    detected: bool | None = Field(default=None, strict=True)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0, strict=True)
    anomaly_score: float | None = Field(default=None, ge=0.0, strict=True)
    alignment: Alignment | None = None
    is_ng: bool | None = Field(default=None, strict=True)
    defect_types: list[Text] = Field(default_factory=list, max_length=30)
    error: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _validate_status_semantics(self) -> "StreamResultPayload":
        if self.status == "ok":
            if self.detected is None or self.is_ng is None:
                raise ValueError("成功结果必须提供 detected 和 is_ng")
            if self.error.strip() or (not self.is_ng and self.defect_types):
                raise ValueError("成功结果不能包含错误信息；OK 判定不能携带缺陷类别")
            if self.alignment and self.alignment.status == "rejected":
                raise ValueError("对齐拒绝不能携带 ok 判定")
        else:
            if (
                self.detected is not None
                or self.confidence is not None
                or self.anomaly_score is not None
                or self.is_ng is not None
                or self.defect_types
            ):
                raise ValueError("不可用结果（missing/timeout/error）不能携带判定、分数或缺陷类别")
            if self.status in ("error", "timeout") and not self.error.strip():
                raise ValueError("error 或 timeout 状态必须附带错误原因")
        if len(set(self.defect_types)) != len(self.defect_types):
            raise ValueError("缺陷类别不能重复")
        return self


class ConfigureInspectionStreamCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    stream_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    producer: Producer
    queue_capacity: int = Field(default=256, ge=16, le=1024, strict=True)
    result_ttl_seconds: float = Field(default=5.0, ge=0.1, le=30.0)
    frame_wait_seconds: float = Field(default=1.0, ge=0.05, le=5.0)

    @model_validator(mode="after")
    def _producer_threshold_consistency(self) -> "ConfigureInspectionStreamCommand":
        anomaly = self.producer.score_semantics == "anomaly_score"
        if anomaly != (self.producer.decision_threshold is not None):
            raise ValueError("异常分数模式必须声明判定阈值；置信度模式不能声明异常阈值")
        return self


class PushStreamResultCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal[1]
    station_id: str = Field(min_length=1, max_length=100)
    stream_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    stream_epoch: int = Field(ge=1, strict=True)
    producer_identity: Producer
    frame_id: str | None = Field(default=None, min_length=1, max_length=256)
    image_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    digest_protocol: Literal["spark-frame-bgr640x480-u8-v1"] = FRAME_DIGEST_PROTOCOL
    captured_at: str | None = Field(default=None, max_length=100)
    result: StreamResultPayload

    @model_validator(mode="after")
    def _validate_alignment_and_score(self) -> "PushStreamResultCommand":
        if self.frame_id is None and self.image_sha256 is None:
            raise ValueError("推送结果必须至少提供 frame_id 或归一化像素 image_sha256")
        anomaly = self.producer_identity.score_semantics == "anomaly_score"
        if anomaly != (self.producer_identity.decision_threshold is not None):
            raise ValueError("producer_identity 分数语义与阈值声明不匹配")
        if self.result.status == "ok":
            if anomaly:
                if self.result.confidence is not None or self.result.anomaly_score is None:
                    raise ValueError("异常分数模式必须提供 anomaly_score 且保持 confidence 为 null")
                assert self.producer_identity.decision_threshold is not None
                if self.result.is_ng != (
                    self.result.anomaly_score > self.producer_identity.decision_threshold
                ):
                    raise ValueError("NG 判定必须与 anomaly_score > decision_threshold 一致")
            else:
                if self.result.confidence is None or self.result.anomaly_score is not None:
                    raise ValueError("置信度模式必须提供 confidence 且保持 anomaly_score 为 null")
        return self


@dataclass
class _QueuedStreamEntry:
    entry_id: int
    stream_epoch: int
    frame_id: str | None
    image_sha256: str | None
    captured_at: str | None
    payload: dict[str, Any]
    received_utc: float
    received_mono: float
    expires_mono: float
    conflicted: bool = False
    conflict_error: str = ""


@dataclass
class _PendingStreamFrame:
    frame_id: str
    image_sha256: str
    stream_epoch: int
    captured_utc: float
    submitted_mono: float
    deadline_mono: float


class LiveInspectionStream:
    """Thread-safe bounded live inspection queue & single-frame alignment kernel."""

    def __init__(
        self,
        database_path: Path | None,
        *,
        station_id: str = "local",
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_fn: Callable[[], float] = time.time,
    ):
        self._database_path = database_path
        self.station_id = station_id
        self._mono = monotonic_fn
        self._wall = wall_fn
        self._lock = threading.Lock()
        self._config: ConfigureInspectionStreamCommand | None = None
        self._connected = False
        self._stream_epoch = 0
        self._frame_seq = 0
        self._entry_seq = 0
        self._queue: OrderedDict[int, _QueuedStreamEntry] = OrderedDict()
        self._tombstones: OrderedDict[str, float] = OrderedDict()
        self._digest_tombstones: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._pending: _PendingStreamFrame | None = None
        self._counters = {
            "received": 0,
            "matched": 0,
            "duplicate": 0,
            "conflict": 0,
            "expired": 0,
            "late_rejected": 0,
            "full_rejected": 0,
            "timeout": 0,
        }
        self._load_saved_preference()

    def _load_saved_preference(self) -> None:
        """Load saved stream configuration on startup; never auto-connects or restores queues."""
        if self._database_path is None:
            return
        try:
            with connect(self._database_path) as db:
                row = db.execute(
                    "SELECT payload FROM workstation_preferences WHERE key=?",
                    (PREFERENCE_KEY_STREAM,),
                ).fetchone()
            if row is not None:
                parsed = ConfigureInspectionStreamCommand.model_validate_json(row[0])
                with self._lock:
                    self._config = parsed
                    self._connected = False
        except Exception:
            pass

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def inspection_source(self) -> dict[str, Any]:
        with self._lock:
            if not self._connected or self._config is None:
                raise RuntimeError("实时检测流尚未连接")
            return {
                "kind": "external_live_stream",
                "contract": LIVE_STREAM_CONTRACT,
                "stream_id": self._config.stream_id,
                "provenance": self._config.producer.provenance,
                "producer": self._config.producer.model_dump(),
            }

    def configure(self, command: ConfigureInspectionStreamCommand) -> dict[str, Any]:
        if self._database_path is not None:
            raw = command.model_dump_json()
            with connect(self._database_path) as db:
                db.execute(
                    "INSERT INTO workstation_preferences(key, schema_version, payload) "
                    "VALUES (?, 1, ?) ON CONFLICT(key) DO UPDATE SET "
                    "schema_version=excluded.schema_version, payload=excluded.payload",
                    (PREFERENCE_KEY_STREAM, raw),
                )
        with self._lock:
            self._config = command
            if self._connected:
                self._advance_epoch_locked()
            return self._snapshot_locked()

    def connect_stream(self) -> dict[str, Any]:
        with self._lock:
            if self._config is None:
                raise ValueError("请先配置实时检测流 producer 与边界参数，再执行连接")
            self._connected = True
            self._advance_epoch_locked()
            return self._snapshot_locked()

    def disconnect_stream(self) -> dict[str, Any]:
        with self._lock:
            self._connected = False
            self._advance_epoch_locked()
            return self._snapshot_locked()

    def on_context_changed(self) -> None:
        """Invalidate queued/pending items and increment `stream_epoch` on any workstation context switch."""
        with self._lock:
            if self._connected or self._queue or self._pending is not None:
                self._advance_epoch_locked()

    def _advance_epoch_locked(self) -> None:
        self._stream_epoch += 1
        self._queue.clear()
        self._digest_tombstones.clear()
        self._pending = None

    def _prune_locked(self, now_mono: float) -> None:
        expired_ids = [
            eid for eid, item in self._queue.items() if now_mono >= item.expires_mono
        ]
        for eid in expired_ids:
            self._queue.pop(eid, None)
            self._counters["expired"] += 1

        stale_tombs = [
            fid for fid, exp in self._tombstones.items() if now_mono >= exp
        ]
        for fid in stale_tombs:
            self._tombstones.pop(fid, None)
        while len(self._tombstones) > MAX_TOMBSTONES:
            self._tombstones.popitem(last=False)

        stale_digs = [
            dig
            for dig, meta in self._digest_tombstones.items()
            if now_mono >= meta["expires_mono"]
        ]
        for dig in stale_digs:
            self._digest_tombstones.pop(dig, None)
        while len(self._digest_tombstones) > MAX_TOMBSTONES:
            self._digest_tombstones.popitem(last=False)

    def _record_tombstone_locked(self, frame_id: str, now_mono: float) -> None:
        self._tombstones[frame_id] = now_mono + TOMBSTONE_TTL_SECONDS
        self._tombstones.move_to_end(frame_id)
        while len(self._tombstones) > MAX_TOMBSTONES:
            self._tombstones.popitem(last=False)

    def _record_digest_tombstone_locked(
        self,
        image_sha256: str,
        now_mono: float,
        *,
        unresolved: bool,
        consumed_payload: dict[str, Any] | None = None,
    ) -> None:
        ttl = self._config.result_ttl_seconds if self._config is not None else 5.0
        existing = self._digest_tombstones.get(image_sha256)
        consumed_digests: OrderedDict[str, None] = (
            OrderedDict(existing["consumed_digests"]) if existing else OrderedDict()
        )
        if consumed_payload is not None:
            p_dig = _payload_digest(consumed_payload)
            consumed_digests[p_dig] = None
            consumed_digests.move_to_end(p_dig)
            while len(consumed_digests) > MAX_CONSUMED_PAYLOAD_DIGESTS:
                consumed_digests.popitem(last=False)
        self._digest_tombstones[image_sha256] = {
            "finalized_mono": now_mono,
            "expires_mono": now_mono + max(ttl, float(self._config.frame_wait_seconds if self._config else 1.0)),
            "unresolved": bool(unresolved or (existing["unresolved"] if existing else False)),
            "consumed_digests": consumed_digests,
        }
        self._digest_tombstones.move_to_end(image_sha256)
        while len(self._digest_tombstones) > MAX_TOMBSTONES:
            self._digest_tombstones.popitem(last=False)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._prune_locked(self._mono())
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        now_mono = self._mono()
        cfg = self._config
        if self._connected:
            status = "processing" if self._pending is not None else "connected"
        elif cfg is not None:
            status = "configured_pending_connect"
        else:
            status = "disabled"

        in_flight = None
        if self._pending is not None:
            in_flight = {
                "frame_id": self._pending.frame_id,
                "image_sha256": self._pending.image_sha256,
                "digest_protocol": FRAME_DIGEST_PROTOCOL,
                "stream_epoch": self._pending.stream_epoch,
                "remaining_ms": round(max(0.0, (self._pending.deadline_mono - now_mono) * 1000.0), 1),
            }

        return {
            "contract": LIVE_STREAM_CONTRACT,
            "digest_protocol": FRAME_DIGEST_PROTOCOL,
            "status": status,
            "connected": self._connected,
            "stream_id": cfg.stream_id if cfg else None,
            "stream_epoch": self._stream_epoch,
            "producer": cfg.producer.model_dump() if cfg else None,
            "config": (
                {
                    "queue_capacity": cfg.queue_capacity,
                    "result_ttl_seconds": cfg.result_ttl_seconds,
                    "frame_wait_seconds": cfg.frame_wait_seconds,
                }
                if cfg
                else None
            ),
            "queue_size": len(self._queue),
            "queue_capacity": cfg.queue_capacity if cfg else 0,
            "tombstone_count": len(self._tombstones),
            "counters": dict(self._counters),
            "in_flight": in_flight,
        }

    def push_result(self, command: PushStreamResultCommand) -> dict[str, Any]:
        """Validate and enqueue one upstream result without touching Workstation.lock or SQLite."""
        now_mono = self._mono()
        now_utc = self._wall()
        payload_dict = {
            "captured_at": command.captured_at,
            "image_sha256": command.image_sha256,
            "digest_protocol": command.digest_protocol,
            "result": command.result.model_dump(),
        }

        with self._lock:
            self._prune_locked(now_mono)
            if not self._connected or self._config is None:
                raise StreamConflictError("实时检测流尚未连接，拒绝接收结果", code="stream_disconnected")
            if command.station_id != self.station_id:
                raise StreamConflictError("结果工位身份与当前工位不匹配", code="station_mismatch")
            if command.stream_id != self._config.stream_id:
                raise StreamConflictError("结果 stream_id 与当前已连接流不匹配", code="stream_id_mismatch")
            if command.producer_identity.model_dump() != self._config.producer.model_dump():
                raise StreamConflictError("结果 producer_identity 与当前流配置不一致", code="producer_mismatch")
            if command.stream_epoch != self._stream_epoch:
                raise StreamConflictError(
                    "结果 stream_epoch 已过期或与当前观测上下文不匹配",
                    code="stream_epoch_mismatch",
                )

            if command.frame_id is not None and command.frame_id in self._tombstones:
                self._counters["late_rejected"] += 1
                raise StreamConflictError(
                    "frame_finalized: 该帧已完成留证，迟到结果不可改写历史证据",
                    code="frame_finalized",
                )

            # Check duplicate / conflict by explicit frame_id first:
            if command.frame_id is not None:
                for existing in self._queue.values():
                    if existing.frame_id == command.frame_id:
                        if (
                            not existing.conflicted
                            and existing.image_sha256 == command.image_sha256
                            and existing.payload == payload_dict
                        ):
                            self._counters["duplicate"] += 1
                            return {
                                "accepted": True,
                                "duplicate": True,
                                "stream_epoch": self._stream_epoch,
                                "queue_size": len(self._queue),
                            }
                        existing.conflicted = True
                        existing.conflict_error = "同一 frame_id 收到内容冲突或摘要不一致的上游检测结果"
                        self._counters["conflict"] += 1
                        raise StreamConflictError(
                            "result_conflict: 同一帧身份收到冲突结果，该帧将记录为 error",
                            code="result_conflict",
                        )
            else:
                if command.image_sha256 is not None:
                    dt = self._digest_tombstones.get(command.image_sha256)
                    if dt is not None:
                        if _payload_digest(payload_dict) in dt["consumed_digests"]:
                            self._counters["late_rejected"] += 1
                            raise StreamConflictError(
                                "frame_finalized: 该像素摘要结果已被先前帧消费，拒绝重复绑定后续帧",
                                code="frame_finalized",
                            )
                        if dt["unresolved"] and (
                            self._pending is None
                            or self._pending.image_sha256 != command.image_sha256
                        ):
                            self._counters["late_rejected"] += 1
                            raise StreamConflictError(
                                "frame_finalized: 相同像素摘要的等待帧已超时结案，迟到结果不可串入后续帧",
                                code="frame_finalized",
                            )
                # Digest-only mode: exact identical `(image_sha256, captured_at, result)` is idempotent without TTL refresh.
                for existing in self._queue.values():
                    if (
                        existing.frame_id is None
                        and existing.image_sha256 == command.image_sha256
                        and existing.payload == payload_dict
                    ):
                        self._counters["duplicate"] += 1
                        return {
                            "accepted": True,
                            "duplicate": True,
                            "stream_epoch": self._stream_epoch,
                            "queue_size": len(self._queue),
                        }

            if len(self._queue) >= self._config.queue_capacity:
                self._counters["full_rejected"] += 1
                raise StreamQueueFullError("实时检测结果队列已达容量上限，未丢弃旧结果，请稍后重试")

            self._entry_seq += 1
            self._counters["received"] += 1
            entry = _QueuedStreamEntry(
                entry_id=self._entry_seq,
                stream_epoch=self._stream_epoch,
                frame_id=command.frame_id,
                image_sha256=command.image_sha256,
                captured_at=command.captured_at,
                payload=payload_dict,
                received_utc=now_utc,
                received_mono=now_mono,
                expires_mono=now_mono + self._config.result_ttl_seconds,
            )
            self._queue[entry.entry_id] = entry
            return {
                "accepted": True,
                "duplicate": False,
                "stream_epoch": self._stream_epoch,
                "queue_size": len(self._queue),
            }

    def _build_unavailable_record(
        self,
        *,
        status: Literal["missing", "timeout", "error"],
        error_code: str,
        error_message: str,
        frame_id: str | None,
        image_sha256: str,
        stream_epoch: int,
        elapsed_ms: float,
        received_utc: float | None = None,
        upstream_result: dict[str, Any] | None = None,
    ) -> DetectionRecord:
        cfg = self._config
        producer_dump = cfg.producer.model_dump() if cfg is not None else None
        result_meta = upstream_result or {
            "sample_id": frame_id or image_sha256[:16],
            "status": status,
            "detected": None,
            "confidence": None,
            "anomaly_score": None,
            "alignment": None,
            "is_ng": None,
            "defect_types": [],
            "error": error_message,
        }
        return DetectionRecord(
            timestamp=self._wall(),
            detected=None,
            confidence=None,
            is_ng=None,
            status=status,
            metadata={
                "contract": LIVE_STREAM_CONTRACT,
                "stream_id": cfg.stream_id if cfg else None,
                "stream_epoch": stream_epoch,
                "frame_id": frame_id,
                "image_sha256": image_sha256,
                "digest_protocol": FRAME_DIGEST_PROTOCOL,
                "error_code": error_code,
                "received_at": received_utc,
                "elapsed_ms": round(max(0.0, elapsed_ms), 2),
                "producer": producer_dump,
                "result": result_meta,
            },
        )

    def _entry_to_record_locked(
        self,
        entry: _QueuedStreamEntry,
        *,
        frame_id: str,
        image_sha256: str,
        now_mono: float,
        submitted_mono: float,
    ) -> DetectionRecord:
        assert self._config is not None
        elapsed_ms = (now_mono - submitted_mono) * 1000.0
        if entry.conflicted:
            return self._build_unavailable_record(
                status="error",
                error_code="result_conflict",
                error_message=entry.conflict_error or "同一帧收到冲突的上游检测结果",
                frame_id=frame_id,
                image_sha256=image_sha256,
                stream_epoch=entry.stream_epoch,
                elapsed_ms=elapsed_ms,
                received_utc=entry.received_utc,
            )
        if entry.image_sha256 is not None and entry.image_sha256 != image_sha256:
            return self._build_unavailable_record(
                status="error",
                error_code="digest_mismatch",
                error_message="上游结果 frame_id 匹配但归一化图像像素摘要不一致",
                frame_id=frame_id,
                image_sha256=image_sha256,
                stream_epoch=entry.stream_epoch,
                elapsed_ms=elapsed_ms,
                received_utc=entry.received_utc,
            )

        res = deepcopy(entry.payload["result"])
        res_with_id = {"sample_id": frame_id, **res}
        status = res["status"]
        if status != "ok":
            return self._build_unavailable_record(
                status=status,
                error_code=f"upstream_{status}",
                error_message=res.get("error") or f"上游检测返回 {status}",
                frame_id=frame_id,
                image_sha256=image_sha256,
                stream_epoch=entry.stream_epoch,
                elapsed_ms=elapsed_ms,
                received_utc=entry.received_utc,
                upstream_result=res_with_id,
            )

        self._counters["matched"] += 1
        return DetectionRecord(
            timestamp=entry.received_utc,
            detected=res["detected"],
            confidence=res["confidence"],
            is_ng=res["is_ng"],
            status="ok",
            metadata={
                "contract": LIVE_STREAM_CONTRACT,
                "stream_id": self._config.stream_id,
                "stream_epoch": entry.stream_epoch,
                "frame_id": frame_id,
                "image_sha256": image_sha256,
                "digest_protocol": FRAME_DIGEST_PROTOCOL,
                "received_at": entry.received_utc,
                "elapsed_ms": round(max(0.0, elapsed_ms), 2),
                "producer": self._config.producer.model_dump(),
                "result": res_with_id,
                **(
                    {"anomaly_score": res["anomaly_score"]}
                    if res.get("anomaly_score") is not None
                    else {}
                ),
            },
        )

    def _try_match_locked(
        self,
        pending: _PendingStreamFrame,
        now_mono: float,
    ) -> DetectionRecord | None:
        # 1. Exact `frame_id` match takes priority (and validates arrival <= deadline + `image_sha256` if supplied):
        for eid, entry in list(self._queue.items()):
            if entry.frame_id == pending.frame_id:
                self._queue.pop(eid, None)
                if entry.received_mono > pending.deadline_mono:
                    self._counters["late_rejected"] += 1
                    continue
                self._record_tombstone_locked(pending.frame_id, now_mono)
                return self._entry_to_record_locked(
                    entry,
                    frame_id=pending.frame_id,
                    image_sha256=pending.image_sha256,
                    now_mono=now_mono,
                    submitted_mono=pending.submitted_mono,
                )

        # 2. Digest-only mode (`entry.frame_id is None` and `entry.image_sha256 == pending.image_sha256`):
        all_digest = [
            entry
            for entry in self._queue.values()
            if entry.frame_id is None and entry.image_sha256 == pending.image_sha256
        ]
        digest_candidates: list[_QueuedStreamEntry] = []
        for entry in all_digest:
            if entry.received_mono > pending.deadline_mono:
                self._queue.pop(entry.entry_id, None)
                self._counters["late_rejected"] += 1
            else:
                digest_candidates.append(entry)

        if digest_candidates:
            dt = self._digest_tombstones.get(pending.image_sha256)
            if dt is not None and dt["unresolved"]:
                for cand in digest_candidates:
                    self._queue.pop(cand.entry_id, None)
                    self._record_digest_tombstone_locked(
                        pending.image_sha256,
                        now_mono,
                        unresolved=True,
                        consumed_payload=cand.payload,
                    )
                self._counters["conflict"] += 1
                self._record_tombstone_locked(pending.frame_id, now_mono)
                return self._build_unavailable_record(
                    status="error",
                    error_code="alignment_ambiguous",
                    error_message="alignment_ambiguous: 先前相同像素摘要帧已超时未决，无 frame_id 结果无法唯一定位归属",
                    frame_id=pending.frame_id,
                    image_sha256=pending.image_sha256,
                    stream_epoch=pending.stream_epoch,
                    elapsed_ms=(now_mono - pending.submitted_mono) * 1000.0,
                )

        if len(digest_candidates) == 1:
            chosen = digest_candidates[0]
            self._queue.pop(chosen.entry_id, None)
            self._record_tombstone_locked(pending.frame_id, now_mono)
            self._record_digest_tombstone_locked(
                pending.image_sha256,
                now_mono,
                unresolved=False,
                consumed_payload=chosen.payload,
            )
            return self._entry_to_record_locked(
                chosen,
                frame_id=pending.frame_id,
                image_sha256=pending.image_sha256,
                now_mono=now_mono,
                submitted_mono=pending.submitted_mono,
            )
        if len(digest_candidates) > 1:
            for cand in digest_candidates:
                self._queue.pop(cand.entry_id, None)
                self._record_digest_tombstone_locked(
                    pending.image_sha256,
                    now_mono,
                    unresolved=True,
                    consumed_payload=cand.payload,
                )
            self._counters["conflict"] += 1
            self._record_tombstone_locked(pending.frame_id, now_mono)
            return self._build_unavailable_record(
                status="error",
                error_code="alignment_ambiguous",
                error_message="alignment_ambiguous: 相同像素摘要存在多个候选结果，无法唯一定位当前帧",
                frame_id=pending.frame_id,
                image_sha256=pending.image_sha256,
                stream_epoch=pending.stream_epoch,
                elapsed_ms=(now_mono - pending.submitted_mono) * 1000.0,
            )
        return None

    def submit_frame(
        self,
        frame: np.ndarray,
        *,
        session: str,
        baseline_generation: int,
    ) -> tuple[str, DetectionRecord | None]:
        """Register one captured frame for alignment, or return an immediately matched/missing record."""
        image_sha256 = compute_normalized_frame_digest(frame)
        now_mono = self._mono()
        now_utc = self._wall()

        with self._lock:
            self._prune_locked(now_mono)
            if not self._connected or self._config is None:
                return (
                    "",
                    self._build_unavailable_record(
                        status="missing",
                        error_code="stream_disconnected",
                        error_message="实时检测流未处于已连接状态，未开始等待",
                        frame_id=None,
                        image_sha256=image_sha256,
                        stream_epoch=self._stream_epoch,
                        elapsed_ms=0.0,
                    ),
                )
            if self._pending is not None:
                raise RuntimeError("实时检测流已有单帧在途等待，请等待完成后采样")

            self._frame_seq += 1
            frame_id = (
                f"{self.station_id}:{self._config.stream_id}:e{self._stream_epoch}:"
                f"s{session}:b{baseline_generation}:f{self._frame_seq}"
            )
            pending = _PendingStreamFrame(
                frame_id=frame_id,
                image_sha256=image_sha256,
                stream_epoch=self._stream_epoch,
                captured_utc=now_utc,
                submitted_mono=now_mono,
                deadline_mono=now_mono + self._config.frame_wait_seconds,
            )
            immediate = self._try_match_locked(pending, now_mono)
            if immediate is not None:
                return frame_id, immediate
            self._pending = pending
            return frame_id, None

    def poll_frame(self) -> DetectionRecord | None:
        """Poll the single in-flight frame without blocking; finalize as `timeout` on deadline."""
        now_mono = self._mono()
        with self._lock:
            if self._pending is None:
                return None
            pending = self._pending
            self._prune_locked(now_mono)
            if not self._connected or self._config is None:
                self._pending = None
                self._record_tombstone_locked(pending.frame_id, now_mono)
                self._record_digest_tombstone_locked(
                    pending.image_sha256, now_mono, unresolved=True
                )
                return self._build_unavailable_record(
                    status="missing",
                    error_code="stream_disconnected",
                    error_message="实时检测流在等待期间断开连接",
                    frame_id=pending.frame_id,
                    image_sha256=pending.image_sha256,
                    stream_epoch=pending.stream_epoch,
                    elapsed_ms=(now_mono - pending.submitted_mono) * 1000.0,
                )
            matched = self._try_match_locked(pending, now_mono)
            if matched is not None:
                self._pending = None
                return matched
            if now_mono >= pending.deadline_mono:
                self._pending = None
                self._counters["timeout"] += 1
                self._record_tombstone_locked(pending.frame_id, now_mono)
                self._record_digest_tombstone_locked(
                    pending.image_sha256, now_mono, unresolved=True
                )
                return self._build_unavailable_record(
                    status="timeout",
                    error_code="wait_timeout",
                    error_message="等待实时上游检测结果超时",
                    frame_id=pending.frame_id,
                    image_sha256=pending.image_sha256,
                    stream_epoch=pending.stream_epoch,
                    elapsed_ms=(now_mono - pending.submitted_mono) * 1000.0,
                )
            return None

    def resolve_reference_frame(
        self, frame: np.ndarray, *, session: str, index: int
    ) -> DetectionRecord:
        """Match a pre-pushed reference result by normalized pixel digest during calibration."""
        image_sha256 = compute_normalized_frame_digest(frame)
        now_mono = self._mono()
        with self._lock:
            self._prune_locked(now_mono)
            if not self._connected or self._config is None:
                raise RuntimeError("实时检测流尚未连接，无法标定实时流基线")
            frame_id = f"{self.station_id}:{self._config.stream_id}:e{self._stream_epoch}:s{session}:cal:{index}"
            temp_pending = _PendingStreamFrame(
                frame_id=frame_id,
                image_sha256=image_sha256,
                stream_epoch=self._stream_epoch,
                captured_utc=self._wall(),
                submitted_mono=now_mono,
                deadline_mono=now_mono,
            )
            matched = self._try_match_locked(temp_pending, now_mono)
            if matched is None:
                return self._build_unavailable_record(
                    status="missing",
                    error_code="calibration_result_missing",
                    error_message=f"基线第 {index + 1} 帧缺少实时流检测结果",
                    frame_id=frame_id,
                    image_sha256=image_sha256,
                    stream_epoch=self._stream_epoch,
                    elapsed_ms=0.0,
                )
            return matched
