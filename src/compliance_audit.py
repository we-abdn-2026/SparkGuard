"""Standardized Compliance Quality Audit Evidence Package export & verification (Slice 39).

Bundles immutable frozen original/reference/heatmap PNGs, spatial & measurement snapshots,
model/recipe digests, `DensePatchMemory` false-call adaptation lineage (`parent_model_id`),
simulated `line_commands` feedback & human confirmations, and human assessment actor records
into a self-contained, cryptographically manifest-verified ZIP archive (`spark-compliance-audit-v1`).
"""

from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import stat
import time
from typing import Any
import zipfile

from src.evidence_attachments import (
    EvidenceAttachmentError,
    parse_attachment_reference,
    verify_png_bytes,
)
from src.human_facts import IncidentNotFoundError, project_assessment
from src.protocol import PRODUCT_VERSION, PROTOCOL_VERSION
from src.storage import EvidenceStore

AUDIT_PACKAGE_FORMAT = "spark-compliance-audit-v1"
COMPLIANCE_BOUNDARIES = {
    "simulated_line_control_only": True,
    "physical_plc_connected": False,
    "automatic_release_or_reject": False,
    "llm_advisory_only": True,
    "synthetic_not_field_acceptance": True,
    "statement": (
        "本合规质量审计包完整保留原始冻结图像（SHA-256 逐字节校验）、空间与测量快照、"
        "模型与视觉配方版本摘要、免重训记忆库派生谱系、模拟停线命令反馈链与人工复核签名记录；"
        "自动停线仅为软件模拟器记录，语言模型输出仅为旁路辅助消歧假设。"
    ),
}


def _json_bytes(payload: Any) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_and_rewrite_images(
    payload: dict[str, Any],
    *,
    store: EvidenceStore,
    blob_map: dict[str, bytes],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Verify every image slot in `payload['images']`, stage PNG bytes, and rewrite pointer."""
    rewritten = deepcopy(payload)
    images = rewritten.get("images")
    refs_out: list[dict[str, Any]] = []
    if not isinstance(images, dict):
        return rewritten, refs_out

    new_images: dict[str, Any] = {}
    for slot, raw_val in sorted(images.items()):
        if raw_val is None:
            new_images[slot] = None
            continue
        if isinstance(raw_val, dict):
            ref = parse_attachment_reference(raw_val, slot=slot)
            png_bytes = store.attachments.read_png_bytes(ref, slot=slot)
            sha = ref.sha256
        elif isinstance(raw_val, str) and raw_val:
            try:
                png_bytes = base64.b64decode(raw_val, validate=True)
            except Exception as exc:
                raise EvidenceAttachmentError(f"内联图像 Base64 解码失败（槽位 {slot}）") from exc
            verify_png_bytes(png_bytes)
            sha = _sha256_bytes(png_bytes)
        else:
            new_images[slot] = raw_val
            continue

        blob_map.setdefault(sha, png_bytes)
        archive_rel = f"attachments/{sha}.png"
        pointer = {
            "slot": slot,
            "sha256": sha,
            "bytes": len(png_bytes),
            "media_type": "image/png",
            "archive_path": archive_rel,
        }
        new_images[slot] = pointer
        refs_out.append(pointer)

    rewritten["images"] = new_images
    return rewritten, refs_out


def build_compliance_audit_package(
    store: EvidenceStore,
    destination: Path | str,
    *,
    station_id: str,
    session: str,
    incident_id: int | None = None,
    vision_catalog: Any = None,
) -> dict[str, Any]:
    """Assemble and cryptographically verify a compliance audit ZIP archive."""
    dest_path = Path(destination).expanduser().resolve()
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    blob_map: dict[str, bytes] = {}

    with store.attachments.lifecycle.shared(), store.connect() as db:
        # Pin all SELECTs in this export to a single consistent SQLite MVCC read snapshot!
        db.execute("BEGIN")
        session_row = db.execute(
            "SELECT started, last_event, event_count FROM session_projection WHERE session=?",
            (session,),
        ).fetchone()
        if session_row is None:
            any_ev = db.execute("SELECT 1 FROM events WHERE session=? LIMIT 1", (session,)).fetchone()
            if any_ev is None:
                raise ValueError(f"会话不存在：{session}")

        if incident_id is not None:
            inc_row = db.execute(
                "SELECT kind FROM events WHERE session=? AND id=?",
                (session, incident_id),
            ).fetchone()
            if inc_row is None:
                raise IncidentNotFoundError("Evidence event does not exist in this session")
            if inc_row[0] != "incident":
                raise IncidentNotFoundError("Not an incident")
            event_rows = db.execute(
                "SELECT id, kind, created, payload FROM events "
                "WHERE session=? AND kind != 'frame' AND ("
                "  id=? "
                "  OR kind IN ('baseline','regime_activated','vision_memory_adapted') "
                "  OR (json_valid(payload) AND json_extract(payload, '$.incident_id') = ?)"
                ") ORDER BY id ASC",
                (session, incident_id, incident_id),
            ).fetchall()
        else:
            event_rows = db.execute(
                "SELECT id, kind, created, payload FROM events "
                "WHERE session=? AND kind != 'frame' ORDER BY id ASC",
                (session,),
            ).fetchall()

        cmd_rows = db.execute(
            "SELECT id, created, session, command, result, feedback, error, confirmation "
            "FROM line_commands WHERE session=? ORDER BY created ASC, id ASC",
            (session,),
        ).fetchall()

        fault_case_rows = db.execute(
            "SELECT case_id, created, session, incident_id, assessment_id, active, origin, "
            "drift_type, outcome, product_verdict, drift_verdict, disposition_action, "
            "recovery_status, fingerprint_json, summary_json, published_by "
            "FROM fault_cases WHERE session=? ORDER BY created ASC",
            (session,),
        ).fetchall()

        prior_adapt_rows = db.execute(
            "SELECT id, session, created, payload FROM events "
            "WHERE session != ? AND kind='vision_memory_adapted' ORDER BY id ASC",
            (session,),
        ).fetchall()

        ledger_events: list[dict[str, Any]] = []
        human_records: list[dict[str, Any]] = []
        model_reviews: list[dict[str, Any]] = []
        adaptation_events: list[dict[str, Any]] = []
        referenced_model_ids: set[str] = set()
        provenance_sources: dict[str, int] = {}
        synthetic_incident_count = 0
        contains_synthetic = False
        incident_count = 0

        for eid, kind, created, raw_payload in event_rows:
            payload = json.loads(raw_payload)
            clean_payload, img_refs = _extract_and_rewrite_images(
                payload,
                store=store,
                blob_map=blob_map,
            )
            ledger_events.append(
                {
                    "id": int(eid),
                    "session": session,
                    "kind": str(kind),
                    "created": float(created),
                    "attachment_refs": img_refs,
                    "payload": clean_payload,
                }
            )

            insp_src_ev = (
                clean_payload.get("inspection_source")
                if isinstance(clean_payload.get("inspection_source"), dict)
                else {}
            )
            for mid_cand in (
                insp_src_ev.get("model_id"),
                (insp_src_ev.get("producer") or {}).get("version")
                if isinstance(insp_src_ev.get("producer"), dict)
                else None,
                clean_payload.get("new_model_id"),
                clean_payload.get("parent_model_id"),
            ):
                if isinstance(mid_cand, str) and len(mid_cand) == 64:
                    referenced_model_ids.add(mid_cand)

            if kind == "incident":
                incident_count += 1
                src = str(clean_payload.get("source") or "unknown")
                inj = clean_payload.get("injected")
                synth_flag = bool(clean_payload.get("synthetic"))
                sample_obj = clean_payload.get("sample") if isinstance(clean_payload.get("sample"), dict) else {}
                sample_is_synth = (
                    sample_obj.get("origin") == "synthetic"
                    or sample_obj.get("perturbation") not in (None, "", "none")
                )
                provenance_sources[src] = provenance_sources.get(src, 0) + 1
                if (
                    src == "synthetic"
                    or synth_flag
                    or (inj not in (None, False, 0, "", "none"))
                    or sample_is_synth
                ):
                    contains_synthetic = True
                    synthetic_incident_count += 1
            elif kind == "incident_assessment":
                projected = project_assessment(clean_payload)
                human_records.append(
                    {
                        "event_id": int(eid),
                        "record_type": "incident_assessment",
                        "created": float(created),
                        "incident_id": clean_payload.get("incident_id"),
                        "actor": projected.get("actor"),
                        "outcome": projected.get("outcome"),
                        "product_verdict": projected.get("product_verdict"),
                        "drift_verdict": projected.get("drift_verdict"),
                        "disposition_action": projected.get("disposition_action"),
                        "recovery_observation": projected.get("recovery_observation"),
                        "note": projected.get("note"),
                    }
                )
            elif kind in ("hard_case_enrolled", "fault_case_published"):
                human_records.append(
                    {
                        "event_id": int(eid),
                        "record_type": str(kind),
                        "created": float(created),
                        "incident_id": clean_payload.get("incident_id"),
                        "actor": clean_payload.get("actor") or clean_payload.get("published_by"),
                        "details": clean_payload,
                    }
                )
            elif kind in ("model_review", "model_error"):
                model_reviews.append(
                    {
                        "event_id": int(eid),
                        "kind": str(kind),
                        "created": float(created),
                        "incident_id": clean_payload.get("incident_id"),
                        "review_id": clean_payload.get("review_id"),
                        "review_recipe": clean_payload.get("review_recipe"),
                        "prompt_sha256": clean_payload.get("prompt_sha256"),
                        "deployment": clean_payload.get("deployment"),
                        "evidence_warnings": clean_payload.get("evidence_warnings", []),
                        "error": clean_payload.get("error"),
                    }
                )
            elif kind == "vision_memory_adapted":
                adaptation_events.append(
                    {
                        "event_id": int(eid),
                        "created": float(created),
                        **clean_payload,
                    }
                )

    line_commands_chain: list[dict[str, Any]] = []
    for cid, created, cmd_sess, raw_cmd, result, raw_fb, error, raw_conf in cmd_rows:
        cmd_obj = json.loads(raw_cmd)
        fb_obj = json.loads(raw_fb) if raw_fb else None
        conf_obj = json.loads(raw_conf) if raw_conf else None
        if isinstance(conf_obj, dict):
            human_records.append(
                {
                    "event_id": None,
                    "record_type": "line_command_confirmation",
                    "created": float(conf_obj.get("created") or created),
                    "command_id": cid,
                    "actor": conf_obj.get("actor"),
                    "note": conf_obj.get("note"),
                }
            )
        line_commands_chain.append(
            {
                "id": cid,
                "created": float(created),
                "session": cmd_sess,
                "command": cmd_obj,
                "result": result,
                "feedback": fb_obj,
                "error": error,
                "confirmation": conf_obj,
                "simulated": True,
            }
        )

    fault_cases_export: list[dict[str, Any]] = []
    for frow in fault_case_rows:
        if incident_id is not None and int(frow[3]) != incident_id:
            continue
        fault_cases_export.append(
            {
                "case_id": frow[0],
                "created": float(frow[1]),
                "session": frow[2],
                "incident_id": int(frow[3]),
                "assessment_id": int(frow[4]),
                "active": bool(frow[5]),
                "origin": frow[6],
                "drift_type": frow[7],
                "outcome": frow[8],
                "product_verdict": frow[9],
                "drift_verdict": frow[10],
                "disposition_action": frow[11],
                "recovery_status": frow[12],
                "fingerprint": json.loads(frow[13]),
                "summary": json.loads(frow[14]),
                "published_by": frow[15],
            }
        )

    catalog_lineage: list[dict[str, Any]] = []
    catalog_parent_map: dict[str, str] = {}
    if vision_catalog is not None and hasattr(vision_catalog, "snapshot"):
        snap = vision_catalog.snapshot()
        for asset in snap.get("assets", []):
            aid = asset.get("id")
            pmid = asset.get("parent_model_id")
            if isinstance(aid, str) and isinstance(pmid, str):
                catalog_parent_map[aid] = pmid
            catalog_lineage.append(
                {
                    "id": aid,
                    "name": asset.get("name"),
                    "lifecycle_state": "active",
                    "retirement_id": None,
                    "removed_at": None,
                    "method": asset.get("method"),
                    "method_sha256": asset.get("method_sha256"),
                    "mode": asset.get("mode"),
                    "file_status": asset.get("file_status"),
                    "parent_model_id": pmid,
                    "adaptation": asset.get("adaptation"),
                }
            )
        for ret_entry in snap.get("retired", []):
            if not isinstance(ret_entry, dict):
                continue
            r_asset = ret_entry.get("asset") if isinstance(ret_entry.get("asset"), dict) else {}
            aid = r_asset.get("id")
            pmid = r_asset.get("parent_model_id")
            if isinstance(aid, str) and isinstance(pmid, str):
                catalog_parent_map[aid] = pmid
            catalog_lineage.append(
                {
                    "id": aid,
                    "name": r_asset.get("name"),
                    "lifecycle_state": "retired",
                    "retirement_id": ret_entry.get("retirement_id"),
                    "removed_at": ret_entry.get("removed"),
                    "files_present": ret_entry.get("files_present"),
                    "method": r_asset.get("method"),
                    "method_sha256": r_asset.get("method_sha256"),
                    "mode": r_asset.get("mode"),
                    "file_status": r_asset.get("file_status"),
                    "parent_model_id": pmid,
                    "adaptation": r_asset.get("adaptation"),
                }
            )

    # Walk ancestor chain across both catalog and historical `vision_memory_adapted` events!
    prior_by_new_id: dict[str, dict[str, Any]] = {}
    for p_eid, p_sess, p_created, p_raw in prior_adapt_rows:
        p_obj = json.loads(p_raw)
        new_id = p_obj.get("new_model_id")
        parent_id = p_obj.get("parent_model_id")
        if isinstance(new_id, str):
            prior_by_new_id[new_id] = {
                "event_id": int(p_eid),
                "session": str(p_sess),
                "created": float(p_created),
                **p_obj,
            }
            if isinstance(parent_id, str):
                catalog_parent_map.setdefault(new_id, parent_id)

    expanded_ids = set(referenced_model_ids)
    frontier = list(referenced_model_ids)
    while frontier:
        cur = frontier.pop()
        parent = catalog_parent_map.get(cur)
        if isinstance(parent, str) and parent not in expanded_ids:
            expanded_ids.add(parent)
            frontier.append(parent)

    ancestor_adaptations = [
        prior_by_new_id[mid]
        for mid in sorted(expanded_ids)
        if mid in prior_by_new_id
    ]

    staged_files: dict[str, tuple[bytes, str]] = {
        "events-ledger.json": (
            _json_bytes({"session": session, "incident_filter": incident_id, "events": ledger_events}),
            "application/json",
        ),
        "human-assessments-and-signatures.json": (
            _json_bytes({"session": session, "records": human_records}),
            "application/json",
        ),
        "models-and-adaptations.json": (
            _json_bytes(
                {
                    "session": session,
                    "vision_catalog_lineage": catalog_lineage,
                    "session_memory_adaptations": adaptation_events,
                    "ancestor_memory_adaptations": ancestor_adaptations,
                    "model_reviews": model_reviews,
                    "fault_cases": fault_cases_export,
                }
            ),
            "application/json",
        ),
        "line-control-chain.json": (
            _json_bytes(
                {
                    "session": session,
                    "physical_plc_connected": False,
                    "simulated_only": True,
                    "commands": line_commands_chain,
                }
            ),
            "application/json",
        ),
    }

    for sha, png_bytes in sorted(blob_map.items()):
        staged_files[f"attachments/{sha}.png"] = (png_bytes, "image/png")

    file_inventory = [
        {
            "path": rel_path,
            "bytes": len(raw_bytes),
            "sha256": _sha256_bytes(raw_bytes),
            "media_type": media_type,
        }
        for rel_path, (raw_bytes, media_type) in sorted(staged_files.items())
    ]
    package_content_sha256 = _sha256_bytes(_json_bytes(file_inventory))

    manifest = {
        "format": AUDIT_PACKAGE_FORMAT,
        "exported_at": time.time(),
        "station_id": station_id,
        "product_version": PRODUCT_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "session": session,
        "incident_filter": incident_id,
        "provenance_summary": {
            "incident_sources": provenance_sources,
            "synthetic_or_perturbed_incidents": synthetic_incident_count,
            "contains_synthetic": contains_synthetic,
        },
        "counts": {
            "events": len(ledger_events),
            "incidents": incident_count,
            "human_records": len(human_records),
            "model_reviews": len(model_reviews),
            "memory_adaptations": len(adaptation_events),
            "fault_cases": len(fault_cases_export),
            "line_commands": len(line_commands_chain),
            "attachment_blobs": len(blob_map),
        },
        "package_content_sha256": package_content_sha256,
        "files": file_inventory,
        "compliance_boundaries": COMPLIANCE_BOUNDARIES,
    }
    manifest_bytes = _json_bytes(manifest)

    temp_zip = dest_path.with_name(f".tmp-{dest_path.name}")
    try:
        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("audit-manifest.json", manifest_bytes)
            for rel_path, (raw_bytes, _) in sorted(staged_files.items()):
                zf.writestr(rel_path, raw_bytes)
        verify_compliance_audit_package(temp_zip)
        temp_zip.replace(dest_path)
    except Exception:
        temp_zip.unlink(missing_ok=True)
        raise

    return manifest


def verify_compliance_audit_package(zip_path: Path | str) -> dict[str, Any]:
    """Verify ZIP structure, file inventory SHA-256 digests, and lossless PNG attachments."""
    target = Path(zip_path).expanduser().resolve()
    if target.is_symlink() or not target.is_file():
        raise ValueError("合规审计包不存在或为符号链接")

    with zipfile.ZipFile(target, "r") as zf:
        infos = zf.infolist()
        seen_names: set[str] = set()
        for info in infos:
            name = info.filename
            rel = PurePosixPath(name)
            mode = (info.external_attr >> 16) & 0xFFFF
            if (
                not name
                or name in seen_names
                or rel.is_absolute()
                or ".." in rel.parts
                or "\\" in name
                or stat.S_ISLNK(mode)
            ):
                raise ValueError(f"合规审计包包含越界、重复或符号链接条目：{name}")
            seen_names.add(name)

        if "audit-manifest.json" not in seen_names:
            raise ValueError("合规审计包缺少 audit-manifest.json")

        manifest = json.loads(zf.read("audit-manifest.json").decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format") != AUDIT_PACKAGE_FORMAT:
            raise ValueError("不支持的合规审计包清单格式")

        files = manifest.get("files")
        if not isinstance(files, list):
            raise ValueError("合规审计包文件清单无效")

        expected_content_sha = _sha256_bytes(_json_bytes(files))
        if manifest.get("package_content_sha256") != expected_content_sha:
            raise ValueError("合规审计包整体内容摘要 package_content_sha256 校验失败")

        expected_paths = {"audit-manifest.json"}
        for entry in files:
            if not isinstance(entry, dict):
                raise ValueError("合规审计包文件清单项无效")
            rel_path = str(entry.get("path") or "")
            if not rel_path or rel_path == "audit-manifest.json" or rel_path not in seen_names:
                raise ValueError(f"合规审计包缺失清单声明文件：{rel_path}")
            expected_paths.add(rel_path)
            raw = zf.read(rel_path)
            if len(raw) != int(entry.get("bytes", -1)):
                raise ValueError(f"合规审计包文件字节数不匹配：{rel_path}")
            if _sha256_bytes(raw) != entry.get("sha256"):
                raise ValueError(f"合规审计包文件 SHA-256 校验失败：{rel_path}")
            if rel_path.startswith("attachments/"):
                verify_png_bytes(raw)

        extra = seen_names - expected_paths
        if extra:
            raise ValueError(f"合规审计包存在未声明文件：{sorted(extra)}")

    return manifest
