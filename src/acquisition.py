"""Operator-owned capture drafts; pixels and annotations publish as immutable datasets."""

from datetime import datetime, timezone
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

from src.datasets import DatasetStore, Label, MAX_SAMPLES, Sample, Text
from src.inspection.quality_gate import quality_reasons
from src.monitoring.image_analyzer import ImageQualityMetrics


@contextmanager
def acquisition_io():
    try:
        yield
    except OSError as exc:
        raise RuntimeError(f"采集文件保存或读取失败，未发布本次变更：{type(exc).__name__}") from exc


class BatchMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    name: Text
    description: str = Field(default="", max_length=2000)
    created: str = Field(min_length=1, max_length=100)


class CapturedRecord(Sample):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    capture_token: str = Field(pattern=r"^[a-f0-9]{32}$")
    sequence: int = Field(ge=1, le=MAX_SAMPLES)
    source: str = Field(pattern=r"^(synthetic|camera|video)$")
    source_session: str = Field(pattern=r"^[a-f0-9]{32}$")
    source_generation: int = Field(ge=0)
    source_properties: dict[str, float | None]
    image_quality: dict[str, float]
    quality_reasons: list[str]
    provenance: str = Field(pattern=r"^operator_capture_unverified_labels$")


class IncidentCapturedRecord(Sample):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    record_type: Literal["incident_hard_case"] = "incident_hard_case"
    record_version: Literal[1] = 1
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    sequence: int = Field(ge=1, le=MAX_SAMPLES)
    source: Literal["synthetic", "camera", "video", "dataset"]
    source_session: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    incident_id: int = Field(ge=1)
    source_frame: int = Field(ge=0)
    source_generation: int = Field(ge=0)
    assessment_id: int = Field(ge=1)
    assessment_snapshot: dict[str, Any]
    source_provenance: dict[str, Any]
    root_lineage: dict[str, Any]
    enrolled_by: str = Field(min_length=1, max_length=200)
    enrolled_at: str = Field(min_length=1, max_length=100)
    source_properties: dict[str, float | None] = Field(default_factory=dict)
    image_quality: dict[str, float]
    quality_reasons: list[str]
    provenance: Literal["incident_hard_case_unverified_labels"] = "incident_hard_case_unverified_labels"


class HardCaseConflictError(RuntimeError):
    """Raised when the same incident slot is re-enrolled with different assessment or image content."""

    def __init__(self, message: str, *, batch_id: str, sample_id: str, existing: dict[str, Any]):
        super().__init__(message)
        self.batch_id = batch_id
        self.sample_id = sample_id
        self.existing = existing


def hard_case_ids(source_session: str, incident_id: int) -> tuple[str, str]:
    if incident_id < 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", source_session):
        raise ValueError("无效的事件入池身份")
    bucket = (incident_id - 1) // MAX_SAMPLES
    batch_id = hashlib.sha256(
        f"spark-hard-case-batch:v1:{source_session}:{bucket}".encode("utf-8")
    ).hexdigest()[:32]
    sample_id = hashlib.sha256(
        f"spark-hard-case-sample:v1:{source_session}:{incident_id}:current".encode("utf-8")
    ).hexdigest()[:32]
    return batch_id, sample_id


def write_json(path: Path, value: dict):
    """Replace metadata atomically; a failed update keeps the old annotation."""
    fd, temporary = tempfile.mkstemp(prefix=".metadata-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class AcquisitionStore:
    def __init__(self, root: Path, datasets: DatasetStore):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.datasets = datasets

    def directory(self, batch_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", batch_id):
            raise ValueError("无效的采集批次标识")
        return self.root / batch_id

    def create(self, name: str, description: str) -> dict:
        batch_id = uuid.uuid4().hex
        payload = BatchMetadata(id=batch_id, name=name, description=description,
                                created=datetime.now(timezone.utc).isoformat()).model_dump()
        with tempfile.TemporaryDirectory(prefix=".batch-", dir=self.root) as temporary:
            staging = Path(temporary)
            write_json(staging / "batch.json", payload)
            staging.rename(self.directory(batch_id))
        return self.load(batch_id)

    @classmethod
    def _parse_sample_record(cls, path: Path) -> dict:
        raw_bytes = (path / "sample.json").read_bytes()
        raw = json.loads(raw_bytes)
        if not isinstance(raw, dict):
            raise ValueError("采集样本记录格式无效")
        record_type = raw.get("record_type")
        if record_type is None:
            record = CapturedRecord.model_validate(raw).model_dump()
            if record["id"] != path.name or record["path"] != f"{path.name}/image.png":
                raise ValueError("采集样本标识不匹配")
            if any(key not in record["image_quality"] for key in ImageQualityMetrics.__dataclass_fields__):
                raise ValueError("采集质量指标不完整")
            if (record["quality_reasons"] != quality_reasons(record["image_quality"])
                    or record["perturbation"] != "none" or len(record["conditions"]) > 27
                    or (record["source"] == "synthetic" and record["origin"] != "synthetic")
                    or (record["source"] == "camera" and record["origin"] != "real")):
                raise ValueError("采集来源或质量记录不一致")
            cls.validate_reference(record)
            return record
        if record_type == "incident_hard_case" and raw.get("record_version") == 1:
            record = IncidentCapturedRecord.model_validate(raw).model_dump()
            if record["id"] != path.name or record["path"] != f"{path.name}/image.png":
                raise ValueError("采集样本标识不匹配")
            if record["sha256"] != record["image_sha256"]:
                raise ValueError("难例图像摘要字段不一致")
            if any(key not in record["image_quality"] for key in ImageQualityMetrics.__dataclass_fields__):
                raise ValueError("采集质量指标不完整")
            if (record["quality_reasons"] != quality_reasons(record["image_quality"])
                    or len(record["conditions"]) > 26
                    or (record["source"] == "synthetic" and record["origin"] != "synthetic")
                    or (record["source"] == "camera" and record["origin"] != "real")):
                raise ValueError("难例来源或质量记录不一致")
            cls.validate_reference(record)
            return record
        raise ValueError("不受支持的采集样本记录类型或版本")

    def load(self, batch_id: str) -> dict:
        directory = self.directory(batch_id)
        try:
            batch = BatchMetadata.model_validate_json((directory / "batch.json").read_bytes()).model_dump()
            if batch["id"] != batch_id:
                raise ValueError("采集批次标识不匹配")
            records = []
            for path in directory.iterdir():
                if re.fullmatch(r"[a-f0-9]{32}", path.name):
                    records.append(self._parse_sample_record(path))
            records.sort(key=lambda item: item["sequence"])
            if [r["sequence"] for r in records] != list(range(1, len(records) + 1)):
                raise ValueError("采集顺序记录不完整")
            return {**batch, "samples": records}
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError("采集批次不存在或记录损坏") from exc

    @staticmethod
    def summary(batch: dict) -> dict:
        samples = batch["samples"]
        hashes = [s["sha256"] for s in samples]
        return {k: v for k, v in batch.items() if k != "samples"} | {
            "sample_count": len(samples), "baseline_count": sum(s["split"] == "baseline" for s in samples),
            "evaluation_count": sum(s["split"] == "evaluation" for s in samples),
            "duplicate_images": len(hashes) - len(set(hashes)),
        }

    def catalog(self) -> list[dict]:
        batches = []
        for path in self.root.iterdir():
            if re.fullmatch(r"[a-f0-9]{32}", path.name):
                try:
                    batches.append(self.summary(self.load(path.name)))
                except ValueError:
                    batches.append({"id": path.name, "name": "批次损坏", "error": "请检查本地存储"})
        return sorted(batches, key=lambda item: item.get("created", ""), reverse=True)

    def record(self, batch_id: str, sample_id: str) -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", sample_id):
            raise ValueError("无效的采集样本标识")
        batch = self.load(batch_id)
        record = next((s for s in batch["samples"] if s["id"] == sample_id), None)
        if record is None:
            raise ValueError("采集样本不存在")
        return record

    def image_bytes(self, batch_id: str, sample_id: str) -> bytes:
        record = self.record(batch_id, sample_id)
        return self._verified_image(self.directory(batch_id), record)

    @staticmethod
    def _verified_image(directory: Path, record: dict) -> bytes:
        try:
            content = (directory / record["id"] / "image.png").read_bytes()
        except OSError as exc:
            raise ValueError("采集图像不存在") from exc
        if hashlib.sha256(content).hexdigest() != record["sha256"]:
            raise ValueError("采集图像摘要不匹配")
        return content

    def save(self, batch_id: str, preview: dict, content: bytes, *, split: str,
             origin: str, conditions: dict, label: dict) -> dict:
        batch = self.load(batch_id)
        if len(batch["samples"]) >= MAX_SAMPLES:
            raise ValueError("每个采集批次最多留存 500 个样本")
        if any(s.get("capture_token") == preview["token"] for s in batch["samples"]):
            raise ValueError("此预览已留存，请重新采集一帧")
        sample_id = uuid.uuid4().hex
        sample = Sample(id=sample_id, batch=batch["name"], path=f"{sample_id}/image.png", split=split,
                        origin=origin, conditions=conditions, label=Label.model_validate(label),
                        captured_at=preview["created"])
        record = {**sample.model_dump(), "sha256": hashlib.sha256(content).hexdigest(),
                  "capture_token": preview["token"], "source": preview["source"],
                  "sequence": len(batch["samples"]) + 1,
                  "source_session": preview["session"], "source_generation": preview["generation"],
                  "source_properties": preview["source_properties"], "image_quality": preview["image_quality"],
                  "quality_reasons": preview["quality_reasons"], "provenance": "operator_capture_unverified_labels"}
        record = CapturedRecord.model_validate(record).model_dump()
        self.validate_reference(record)
        with tempfile.TemporaryDirectory(prefix=".sample-", dir=self.directory(batch_id)) as temporary:
            staging = Path(temporary)
            (staging / "image.png").write_bytes(content)
            write_json(staging / "sample.json", record)
            staging.rename(self.directory(batch_id) / sample_id)
        return record

    def ensure_hard_case_batch(self, batch_id: str, source_session: str, bucket: int) -> dict:
        destination = self.directory(batch_id)
        if (destination / "batch.json").is_file():
            return self.load(batch_id)
        start_idx = bucket * MAX_SAMPLES + 1
        end_idx = (bucket + 1) * MAX_SAMPLES
        payload = BatchMetadata(
            id=batch_id,
            name=f"难例池 · {source_session[:24]} #{bucket + 1}",
            description=f"事件难例池（会话 {source_session}，事件区间 {start_idx}–{end_idx}）",
            created=datetime.now(timezone.utc).isoformat(),
        ).model_dump()
        with tempfile.TemporaryDirectory(prefix=".batch-", dir=self.root) as temporary:
            staging = Path(temporary)
            write_json(staging / "batch.json", payload)
            try:
                staging.rename(destination)
            except OSError:
                if not (destination / "batch.json").is_file():
                    raise
        return self.load(batch_id)

    def find_incident_hard_case(self, source_session: str, incident_id: int) -> dict[str, Any] | None:
        batch_id, sample_id = hard_case_ids(source_session, incident_id)
        sample_dir = self.directory(batch_id) / sample_id
        if not (sample_dir / "sample.json").is_file():
            return None
        record = self.record(batch_id, sample_id)
        self._verified_image(self.directory(batch_id), record)
        return {"batch_id": batch_id, "sample_id": sample_id, "record": record}

    def save_incident_hard_case(
        self,
        *,
        source_session: str,
        incident_id: int,
        source: str,
        source_frame: int,
        source_generation: int,
        captured_at: str,
        content: bytes,
        image_sha256: str,
        origin: str,
        perturbation: str,
        conditions: dict[str, str],
        product_verdict: str,
        assessment_id: int,
        assessment_snapshot: dict[str, Any],
        source_provenance: dict[str, Any],
        root_lineage: dict[str, Any],
        image_quality: dict[str, float],
        enrolled_by: str,
        enrolled_at: str,
    ) -> tuple[str, str, dict[str, Any], bool]:
        batch_id, sample_id = hard_case_ids(source_session, incident_id)
        existing = self.find_incident_hard_case(source_session, incident_id)
        if existing is not None:
            record = existing["record"]
            if (
                record.get("assessment_id") == assessment_id
                and record.get("image_sha256") == image_sha256
            ):
                return batch_id, sample_id, record, False
            raise HardCaseConflictError(
                "该事件已按其他人工评估或图像摘要入池，拒绝覆盖已有难例样本",
                batch_id=batch_id,
                sample_id=sample_id,
                existing={
                    "batch_id": batch_id,
                    "sample_id": sample_id,
                    "assessment_id": record.get("assessment_id"),
                    "image_sha256": record.get("image_sha256"),
                },
            )

        if product_verdict == "ok":
            defect = "normal"
        elif product_verdict == "ng":
            defect = "defect"
        else:
            raise ValueError("难例入池仅允许明确 OK 或 NG 的产品判定")

        actual_digest = hashlib.sha256(content).hexdigest()
        if actual_digest != image_sha256:
            raise ValueError("难例图像字节摘要与声明不一致")

        bucket = (incident_id - 1) // MAX_SAMPLES
        batch = self.ensure_hard_case_batch(batch_id, source_session, bucket)
        if len(batch["samples"]) >= MAX_SAMPLES:
            raise ValueError("每个采集批次最多留存 500 个样本")

        note_text = str(assessment_snapshot.get("note", ""))[:2000]
        label = Label(defect=defect, cause="unknown", note=note_text)
        sample = Sample(
            id=sample_id,
            batch=batch["name"],
            path=f"{sample_id}/image.png",
            split="evaluation",
            origin=origin,
            perturbation=perturbation,
            captured_at=captured_at[:100],
            conditions=conditions,
            label=label,
        )
        reasons = quality_reasons(image_quality)
        record = IncidentCapturedRecord.model_validate(
            {
                **sample.model_dump(),
                "record_type": "incident_hard_case",
                "record_version": 1,
                "sha256": actual_digest,
                "image_sha256": actual_digest,
                "sequence": len(batch["samples"]) + 1,
                "source": source,
                "source_session": source_session,
                "incident_id": incident_id,
                "source_frame": source_frame,
                "source_generation": source_generation,
                "assessment_id": assessment_id,
                "assessment_snapshot": assessment_snapshot,
                "source_provenance": source_provenance,
                "root_lineage": root_lineage,
                "enrolled_by": enrolled_by[:200],
                "enrolled_at": enrolled_at[:100],
                "source_properties": {},
                "image_quality": image_quality,
                "quality_reasons": reasons,
                "provenance": "incident_hard_case_unverified_labels",
            }
        ).model_dump()
        self.validate_reference(record)
        with tempfile.TemporaryDirectory(prefix=".sample-", dir=self.directory(batch_id)) as temporary:
            staging = Path(temporary)
            (staging / "image.png").write_bytes(content)
            write_json(staging / "sample.json", record)
            staging.rename(self.directory(batch_id) / sample_id)
        self._verified_image(self.directory(batch_id), record)
        return batch_id, sample_id, record, True

    @staticmethod
    def validate_reference(record: dict):
        if record["split"] == "baseline" and (
            quality_reasons(record["image_quality"])
            or record.get("perturbation", "none") != "none"
            or record["label"]["defect"] == "defect"
            or record["label"]["cause"] not in ("none", "unknown")
        ):
            raise ValueError("基线样本必须通过取景质量门，且不能标注为缺陷、异常原因或软件扰动")

    def annotate(self, batch_id: str, sample_id: str, *, split: str, conditions: dict, label: dict) -> dict:
        record = self.record(batch_id, sample_id)
        max_conditions = 26 if record.get("record_type") == "incident_hard_case" else 27
        if len(conditions) > max_conditions:
            raise ValueError("采集条件数量超出上限")
        validated = Sample.model_validate(
            {k: v for k, v in record.items() if k in Sample.model_fields}
            | {"split": split, "conditions": conditions, "label": label}
        )
        updated = {**record, **validated.model_dump()}
        model_cls = (
            IncidentCapturedRecord
            if record.get("record_type") == "incident_hard_case"
            else CapturedRecord
        )
        updated = model_cls.model_validate(updated).model_dump()
        self.validate_reference(updated)
        write_json(self.directory(batch_id) / sample_id / "sample.json", updated)
        return updated

    def publish(self, batch_id: str) -> dict:
        batch = self.load(batch_id)
        has_hard_cases = any(r.get("record_type") == "incident_hard_case" for r in batch["samples"])
        # DatasetStore validates partition counts and performs its usual atomic publication.
        with tempfile.TemporaryDirectory(prefix=".publish-", dir=self.directory(batch_id)) as temporary:
            staging = Path(temporary)
            samples = []
            lineage_map: dict[str, dict[str, Any]] = {}
            for record in batch["samples"]:
                self.validate_reference(record)
                content = self._verified_image(self.directory(batch_id), record)
                filename = f"{record['id']}.png"
                (staging / filename).write_bytes(content)
                conditions = {
                    **record["conditions"],
                    "capture_source": record["source"],
                    "capture_batch_id": batch_id,
                    "capture_session": record["source_session"],
                }
                if record.get("record_type") == "incident_hard_case":
                    conditions["incident_id"] = str(record["incident_id"])
                samples.append(
                    {k: v for k, v in record.items() if k in Sample.model_fields}
                    | {"path": filename, "conditions": conditions}
                )
                if has_hard_cases:
                    lineage_map[record["id"]] = record.get("root_lineage") or {
                        "kind": "capture",
                        "source_id": batch_id,
                        "sample_id": record["id"],
                        "batch_key": f"capture:{batch_id}",
                    }
            manifest = staging / "manifest.json"
            write_json(
                manifest,
                {
                    "schema_version": 1,
                    "name": batch["name"],
                    "description": batch["description"],
                    "samples": samples,
                },
            )
            if has_hard_cases:
                return self.datasets.import_manifest(manifest, lineage=lineage_map)
            return self.datasets.import_manifest(manifest)
