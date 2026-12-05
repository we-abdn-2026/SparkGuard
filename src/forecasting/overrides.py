"""Lock-free human override rate statistics derived from SQLite events without reading PNGs."""

import json
from pathlib import Path
from typing import Any

from src.sqlite_store import connect


def _empty_cohort() -> dict[str, Any]:
    return {
        "scope_count": 0,
        "upstream_valid_count": 0,
        "human_decisive_count": 0,
        "paired_count": 0,
        "overridden_count": 0,
        "unreviewed_count": 0,
        "insufficient_count": 0,
        "upstream_unavailable_count": 0,
        "conflict_count": 0,
        "pair_coverage": None,
        "override_rate": None,
    }


def _classify_cohort(
    *,
    source: str | None,
    synthetic: bool,
    injected: bool,
    inspection_kind: str | None,
    provenance: str | None,
) -> str:
    if inspection_kind in (None, "reference_residual_demo"):
        return "demo_proxy"
    if (
        synthetic
        or source == "synthetic"
        or injected
        or provenance == "synthetic_fixture"
    ):
        return "synthetic_or_perturbed"
    return "real_upstream"


def compute_override_stats(
    database: Path,
    *,
    window_start_utc: float | None = None,
    session_filter: str | None = None,
) -> dict[str, Any]:
    """Compute override rate in a single read-only SQLite snapshot outside Workstation.lock."""
    db_path = Path(database).resolve()
    if not db_path.exists():
        empty = _empty_cohort()
        return {
            "as_of_event_id": 0,
            "window_start_utc": window_start_utc,
            "session_filter": session_filter,
            "production": dict(empty),
            "cohorts": {
                "real_upstream": dict(empty),
                "demo_proxy": dict(empty),
                "synthetic_or_perturbed": dict(empty),
            },
        }

    with connect(db_path, readonly=True) as db:
        db.execute("BEGIN")
        as_of_event_id = int(
            db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        )
        clauses = ["e.kind = 'incident'", "e.id <= ?"]
        params: list[Any] = [as_of_event_id]
        if window_start_utc is not None:
            clauses.append("e.created >= ?")
            params.append(float(window_start_utc))
        if session_filter is not None:
            clauses.append("e.session = ?")
            params.append(str(session_filter))

        where_sql = " AND ".join(clauses)
        incident_rows = db.execute(
            f"SELECT "
            f"  e.id, "
            f"  e.session, "
            f"  e.created, "
            f"  json_extract(e.payload, '$.frame'), "
            f"  json_extract(e.payload, '$.baseline_generation'), "
            f"  json_extract(e.payload, '$.source'), "
            f"  json_extract(e.payload, '$.synthetic'), "
            f"  json_extract(e.payload, '$.injected'), "
            f"  json_extract(e.payload, '$.inspection_source.kind'), "
            f"  json_extract(e.payload, '$.inspection_source.provenance'), "
            f"  json_extract(e.payload, '$.detection.status'), "
            f"  json_extract(e.payload, '$.detection.is_ng'), "
            f"  json_extract(e.payload, '$.images.current.sha256') "
            f"FROM events e "
            f"WHERE {where_sql} AND json_valid(e.payload) "
            f"ORDER BY e.id ASC",
            params,
        ).fetchall()

        if not incident_rows:
            empty = _empty_cohort()
            return {
                "as_of_event_id": as_of_event_id,
                "window_start_utc": window_start_utc,
                "session_filter": session_filter,
                "production": dict(empty),
                "cohorts": {
                    "real_upstream": dict(empty),
                    "demo_proxy": dict(empty),
                    "synthetic_or_perturbed": dict(empty),
                },
            }

        sessions = sorted({str(row[1]) for row in incident_rows})
        placeholders = ",".join("?" for _ in sessions)
        assessment_rows = db.execute(
            f"SELECT "
            f"  e.id, "
            f"  e.session, "
            f"  json_extract(e.payload, '$.incident_id'), "
            f"  e.payload "
            f"FROM events e "
            f"WHERE e.kind = 'incident_assessment' "
            f"  AND e.id <= ? "
            f"  AND e.session IN ({placeholders}) "
            f"  AND json_valid(e.payload) "
            f"ORDER BY e.id ASC",
            [as_of_event_id, *sessions],
        ).fetchall()

    # Latest assessment per (session, incident_id) as of snapshot cutoff `as_of_event_id`.
    latest_assessment: dict[tuple[str, int], dict[str, Any]] = {}
    for assess_id, sess, inc_id, raw_payload in assessment_rows:
        if type(inc_id) is not int:
            continue
        try:
            parsed = json.loads(raw_payload)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            latest_assessment[(str(sess), inc_id)] = {
                "assessment_id": int(assess_id),
                "payload": parsed,
            }

    # Group duplicate bookmarks by full frame identity `(session, baseline_generation, frame, image_sha256)`.
    grouped_frames: dict[tuple[Any, ...], dict[str, Any]] = {}
    for (
        inc_id,
        sess,
        created,
        frame_no,
        base_gen,
        source,
        synthetic,
        injected,
        insp_kind,
        provenance,
        det_status,
        det_is_ng,
        img_sha256,
    ) in incident_rows:
        frame_identity = (
            str(sess),
            int(base_gen) if isinstance(base_gen, int) else None,
            int(frame_no) if isinstance(frame_no, int) else f"incident:{inc_id}",
            str(img_sha256) if isinstance(img_sha256, str) and img_sha256 else None,
        )
        cohort = _classify_cohort(
            source=str(source) if source is not None else None,
            synthetic=bool(synthetic),
            injected=bool(injected),
            inspection_kind=str(insp_kind) if insp_kind is not None else None,
            provenance=str(provenance) if provenance is not None else None,
        )
        upstream_valid = det_status == "ok" and det_is_ng in (0, 1, True, False)
        upstream_ng: bool | None = bool(det_is_ng) if upstream_valid else None

        entry = grouped_frames.get(frame_identity)
        if entry is None:
            entry = {
                "cohort": cohort,
                "upstream_valid": upstream_valid,
                "upstream_ng": upstream_ng,
                "upstream_conflict": False,
                "incident_verdicts": [],
            }
            grouped_frames[frame_identity] = entry
        else:
            if entry["upstream_valid"] != upstream_valid or entry["upstream_ng"] != upstream_ng:
                entry["upstream_conflict"] = True

        assess = latest_assessment.get((str(sess), int(inc_id)))
        if assess is not None:
            payload = assess["payload"]
            schema_ver = payload.get("assessment_version", payload.get("schema_version", 1))
            prod_verdict = payload.get("product_verdict")
            if (
                isinstance(schema_ver, int)
                and schema_ver >= 2
                and prod_verdict in ("ok", "ng", "insufficient_evidence", "not_assessed")
            ):
                entry["incident_verdicts"].append(prod_verdict)

    cohorts: dict[str, dict[str, Any]] = {
        "real_upstream": _empty_cohort(),
        "demo_proxy": _empty_cohort(),
        "synthetic_or_perturbed": _empty_cohort(),
    }

    for item in grouped_frames.values():
        stats = cohorts[item["cohort"]]
        stats["scope_count"] += 1

        up_valid = bool(item["upstream_valid"] and not item["upstream_conflict"])
        if up_valid:
            stats["upstream_valid_count"] += 1
        else:
            stats["upstream_unavailable_count"] += 1

        meaningful_verdicts = [
            v for v in item["incident_verdicts"] if v != "not_assessed"
        ]
        distinct = set(meaningful_verdicts)

        if not distinct:
            stats["unreviewed_count"] += 1
        elif len(distinct) > 1:
            # Duplicate bookmarks on the same frame received conflicting human product verdicts.
            stats["conflict_count"] += 1
        else:
            verdict = next(iter(distinct))
            if verdict == "insufficient_evidence":
                stats["insufficient_count"] += 1
            elif verdict in ("ok", "ng"):
                stats["human_decisive_count"] += 1
                if up_valid:
                    stats["paired_count"] += 1
                    human_ng = verdict == "ng"
                    if bool(item["upstream_ng"]) != human_ng:
                        stats["overridden_count"] += 1

    for c_stats in cohorts.values():
        scope = c_stats["scope_count"]
        paired = c_stats["paired_count"]
        c_stats["pair_coverage"] = round(paired / scope, 4) if scope > 0 else None
        c_stats["override_rate"] = (
            round(c_stats["overridden_count"] / paired, 4) if paired > 0 else None
        )

    return {
        "as_of_event_id": as_of_event_id,
        "window_start_utc": window_start_utc,
        "session_filter": session_filter,
        "production": dict(cohorts["real_upstream"]),
        "cohorts": cohorts,
    }
