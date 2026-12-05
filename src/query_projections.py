"""Rebuildable SQLite query projections derived strictly from immutable events."""

from dataclasses import dataclass
import json
import sqlite3
from typing import Any

KNOWN_EVENT_KINDS = frozenset({
    'baseline',
    'baseline_rejected',
    'frame',
    'incident',
    'incident_updated',
    'incident_recovered',
    'incident_closed',
    'incident_assessment',
    'hard_case_intent',
    'hard_case_enrolled',
    'model_review',
    'model_error',
    'human_review',
    'capture_error',
    'line_command',
    'line_feedback',
    'line_control_error',
    'line_confirmation',
    'line_control_restart',
    'line_control_policy',
    'line_simulation',
    'line_control_context_reset',
    'regime_activated',
    'forecast_observation',
    'forecast_error',
    'fault_case_published',
    'vision_memory_adapted',
})

DRIFT_SEARCH_LABELS = {
    'none': '未触发规则',
    'optical': '光学变化',
    'illumination': '光照变化',
    'mechanical': '位置／稳定性变化',
    'product': '检测结果变化',
}
DEFAULT_DRIFT_SEARCH_LABEL = '原因待核验'
HEX_DIGITS = frozenset('0123456789abcdef')

PROJECTION_TABLE_COLUMNS = {
    'session_projection': (
        'session', 'started', 'last_event', 'event_count',
        'last_event_id', 'nonframe_revision', 'payload_chars',
    ),
    'event_projection': (
        'event_id', 'session', 'kind', 'created', 'incident_id',
        'frame', 'inspection_version', 'detection_version', 'parse_status',
    ),
    'incident_projection': (
        'incident_id', 'session', 'created', 'frame', 'source', 'injected',
        'baseline_generation', 'trigger', 'drift_type', 'search_id',
        'search_label', 'latest_assessment_id', 'latest_assessment_payload',
        'latest_terminal_id', 'latest_terminal_kind',
        'latest_terminal_created', 'latest_terminal_payload',
    ),
    'attachment_references': (
        'event_id', 'slot', 'format_version', 'sha256',
        'byte_count', 'media_type',
    ),
}

PROJECTION_INDEXES = (
    'session_projection_recent',
    'event_projection_related',
    'event_projection_updated_frame',
    'event_projection_inspection_version',
    'event_projection_detection_version',
    'incident_projection_page',
    'incident_projection_generation',
    'incident_projection_pending',
    'incident_projection_session_pending',
    'incident_projection_session_done',
    'attachment_references_digest',
)


@dataclass(frozen=True)
class ProjectedAttachment:
    event_id: int
    slot: str
    format_version: int
    sha256: str
    byte_count: int
    media_type: str


@dataclass(frozen=True)
class ProjectedIncident:
    incident_id: int
    session: str
    created: float
    frame: int | None
    source: str | None
    injected: int | None
    baseline_generation: int | None
    trigger: str | None
    drift_type: str | None
    search_id: str
    search_label: str


@dataclass(frozen=True)
class ProjectedEvent:
    event_id: int
    session: str
    kind: str
    created: float
    payload_chars: int
    nonframe_id: int
    incident_id: int | None
    frame: int | None
    inspection_version: str | None
    detection_version: str | None
    parse_status: str
    incident: ProjectedIncident | None
    attachments: tuple[ProjectedAttachment, ...]


def _reject_constant(value: str) -> Any:
    raise ValueError(f'non-JSON numeric constant: {value}')


SQLITE_INT64_MIN = -(1 << 63)
SQLITE_INT64_MAX = (1 << 63) - 1


def _exact_int(value: Any) -> int | None:
    if type(value) is int and SQLITE_INT64_MIN <= value <= SQLITE_INT64_MAX:
        return value
    return None


def _exact_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _injected_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return 1 if value else 0
    if type(value) is int and SQLITE_INT64_MIN <= value <= SQLITE_INT64_MAX:
        return value
    return None


def _nested_str(mapping: dict[str, Any], *keys: str) -> tuple[str | None, bool]:
    current: Any = mapping
    for key in keys[:-1]:
        if key not in current or current[key] is None:
            return None, True
        current = current[key]
        if not isinstance(current, dict):
            return None, False
    leaf = keys[-1]
    if leaf not in current or current[leaf] is None:
        return None, True
    value = current[leaf]
    if isinstance(value, str):
        return value, True
    return None, False


def _parse_attachments(event_id: int, images: Any) -> tuple[tuple[ProjectedAttachment, ...], bool]:
    if images is None:
        return (), True
    if not isinstance(images, dict):
        return (), False
    attachments: list[ProjectedAttachment] = []
    valid = True
    for slot, item in images.items():
        if not isinstance(slot, str) or not slot:
            valid = False
            continue
        if item is None or isinstance(item, str):
            continue
        if not isinstance(item, dict):
            valid = False
            continue
        sha256 = item.get('sha256')
        version = item.get('version')
        byte_count = item.get('bytes')
        media_type = item.get('media_type')
        if (
            set(item.keys()) == {'storage', 'version', 'sha256', 'bytes', 'media_type'}
            and item.get('storage') == 'sha256'
            and type(version) is int
            and version == 1
            and isinstance(sha256, str)
            and len(sha256) == 64
            and all(ch in HEX_DIGITS for ch in sha256)
            and type(byte_count) is int
            and 0 < byte_count <= SQLITE_INT64_MAX
            and media_type == 'image/png'
        ):
            attachments.append(
                ProjectedAttachment(
                    event_id=event_id,
                    slot=slot,
                    format_version=1,
                    sha256=sha256,
                    byte_count=byte_count,
                    media_type='image/png',
                )
            )
        else:
            valid = False
    return tuple(attachments), valid


def drift_search_label(drift_type: str | None) -> str:
    if drift_type is None:
        return DEFAULT_DRIFT_SEARCH_LABEL
    return DRIFT_SEARCH_LABELS.get(drift_type, DEFAULT_DRIFT_SEARCH_LABEL)


def parse_projected_event(
    event_id: int,
    session: str,
    kind: str,
    created: float,
    raw_payload: str,
) -> ProjectedEvent:
    created_value = float(created)
    payload_chars = len(raw_payload)
    nonframe_id = int(event_id) if kind != 'frame' else 0
    try:
        parsed = json.loads(raw_payload, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        parsed = None

    if not isinstance(parsed, dict):
        incident = (
            ProjectedIncident(
                incident_id=event_id,
                session=session,
                created=created_value,
                frame=None,
                source=None,
                injected=None,
                baseline_generation=None,
                trigger=None,
                drift_type=None,
                search_id=str(event_id),
                search_label=DEFAULT_DRIFT_SEARCH_LABEL,
            )
            if kind == 'incident'
            else None
        )
        return ProjectedEvent(
            event_id=event_id,
            session=session,
            kind=kind,
            created=created_value,
            payload_chars=payload_chars,
            nonframe_id=nonframe_id,
            incident_id=None,
            frame=None,
            inspection_version=None,
            detection_version=None,
            parse_status='invalid',
            incident=incident,
            attachments=(),
        )

    incident_id = _exact_int(parsed.get('incident_id'))
    frame = _exact_int(parsed.get('frame'))
    inspection_version, insp_ok = _nested_str(parsed, 'inspection_source', 'producer', 'version')
    detection_version, det_ok = _nested_str(parsed, 'detection', 'metadata', 'producer', 'version')
    attachments, attach_ok = (
        _parse_attachments(event_id, parsed.get('images'))
        if kind == 'incident'
        else ((), True)
    )

    incident: ProjectedIncident | None = None
    if kind == 'incident':
        source = _exact_str(parsed.get('source'))
        injected = _injected_int(parsed.get('injected'))
        baseline_generation = _exact_int(parsed.get('baseline_generation'))
        trigger = _exact_str(parsed.get('trigger'))
        drift_type, drift_ok = _nested_str(parsed, 'rule_report', 'drift_type')
        incident = ProjectedIncident(
            incident_id=event_id,
            session=session,
            created=created_value,
            frame=frame,
            source=source,
            injected=injected,
            baseline_generation=baseline_generation,
            trigger=trigger,
            drift_type=drift_type,
            search_id=str(event_id),
            search_label=drift_search_label(drift_type),
        )
    else:
        drift_ok = True

    if not attach_ok:
        status = 'invalid'
    elif kind not in KNOWN_EVENT_KINDS:
        status = 'opaque'
    else:
        partial = not (insp_ok and det_ok and drift_ok)
        if 'incident_id' in parsed and parsed['incident_id'] is not None and incident_id is None:
            partial = True
        if 'frame' in parsed and parsed['frame'] is not None and frame is None:
            partial = True
        if kind == 'incident':
            assert incident is not None
            if (
                incident.frame is None
                or incident.source is None
                or incident.injected is None
                or incident.baseline_generation is None
                or incident.trigger is None
                or incident.drift_type is None
            ):
                partial = True
        elif kind == 'incident_updated':
            if incident_id is None or frame is None:
                partial = True
        elif kind in ('incident_recovered', 'incident_closed'):
            if incident_id is None or frame is None or _exact_str(parsed.get('reason')) is None:
                partial = True
        elif kind in ('incident_assessment', 'hard_case_intent', 'hard_case_enrolled'):
            if incident_id is None:
                partial = True
        status = 'partial' if partial else 'ok'

    return ProjectedEvent(
        event_id=event_id,
        session=session,
        kind=kind,
        created=created_value,
        payload_chars=payload_chars,
        nonframe_id=nonframe_id,
        incident_id=incident_id,
        frame=frame,
        inspection_version=inspection_version,
        detection_version=detection_version,
        parse_status=status,
        incident=incident,
        attachments=attachments,
    )


def create_projection_schema(db: sqlite3.Connection) -> None:
    # Never use executescript: caller owns BEGIN IMMEDIATE migration transactions.
    db.execute(
        'CREATE TABLE IF NOT EXISTS session_projection ('
        'session TEXT PRIMARY KEY, '
        'started REAL NOT NULL, '
        'last_event REAL NOT NULL, '
        'event_count INTEGER NOT NULL, '
        'last_event_id INTEGER NOT NULL, '
        'nonframe_revision INTEGER NOT NULL, '
        'payload_chars INTEGER NOT NULL)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS session_projection_recent '
        'ON session_projection(last_event DESC, session)'
    )
    db.execute(
        'CREATE TABLE IF NOT EXISTS event_projection ('
        'event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, '
        'session TEXT NOT NULL, '
        'kind TEXT NOT NULL, '
        'created REAL NOT NULL, '
        'incident_id INTEGER, '
        'frame INTEGER, '
        'inspection_version TEXT, '
        'detection_version TEXT, '
        'parse_status TEXT NOT NULL '
        "CHECK(parse_status IN ('ok', 'partial', 'opaque', 'invalid')))"
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS event_projection_related '
        'ON event_projection(session, kind, incident_id, event_id)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS event_projection_updated_frame '
        'ON event_projection(session, kind, incident_id, frame, event_id)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS event_projection_inspection_version '
        'ON event_projection(inspection_version, event_id)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS event_projection_detection_version '
        'ON event_projection(detection_version, event_id)'
    )
    db.execute(
        'CREATE TABLE IF NOT EXISTS incident_projection ('
        'incident_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, '
        'session TEXT NOT NULL, '
        'created REAL NOT NULL, '
        'frame INTEGER, '
        'source TEXT, '
        'injected INTEGER, '
        'baseline_generation INTEGER, '
        'trigger TEXT, '
        'drift_type TEXT, '
        'search_id TEXT NOT NULL, '
        'search_label TEXT NOT NULL, '
        'latest_assessment_id INTEGER, '
        'latest_assessment_payload TEXT, '
        'latest_terminal_id INTEGER, '
        'latest_terminal_kind TEXT, '
        'latest_terminal_created REAL, '
        'latest_terminal_payload TEXT)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS incident_projection_page '
        'ON incident_projection(session, incident_id DESC)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS incident_projection_generation '
        'ON incident_projection(session, baseline_generation, incident_id DESC)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS incident_projection_pending '
        'ON incident_projection(incident_id DESC) '
        'WHERE latest_assessment_id IS NULL'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS incident_projection_session_pending '
        'ON incident_projection(session, incident_id DESC) '
        'WHERE latest_assessment_id IS NULL'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS incident_projection_session_done '
        'ON incident_projection(session, incident_id DESC) '
        'WHERE latest_assessment_id IS NOT NULL'
    )
    db.execute(
        'CREATE TABLE IF NOT EXISTS attachment_references ('
        'event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, '
        'slot TEXT NOT NULL, '
        'format_version INTEGER NOT NULL CHECK(format_version = 1), '
        'sha256 TEXT NOT NULL '
        "CHECK(length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'), "
        'byte_count INTEGER NOT NULL CHECK(byte_count > 0), '
        "media_type TEXT NOT NULL CHECK(media_type = 'image/png'), "
        'PRIMARY KEY(event_id, slot))'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS attachment_references_digest '
        'ON attachment_references(sha256, event_id)'
    )


_UPSERT_SESSION_SQL = (
    'INSERT INTO session_projection('
    'session, started, last_event, event_count, last_event_id, nonframe_revision, payload_chars'
    ') VALUES (?, ?, ?, 1, ?, ?, ?) '
    'ON CONFLICT(session) DO UPDATE SET '
    'started = MIN(session_projection.started, excluded.started), '
    'last_event = MAX(session_projection.last_event, excluded.last_event), '
    'event_count = session_projection.event_count + 1, '
    'last_event_id = MAX(session_projection.last_event_id, excluded.last_event_id), '
    'nonframe_revision = MAX(session_projection.nonframe_revision, excluded.nonframe_revision), '
    'payload_chars = session_projection.payload_chars + excluded.payload_chars'
)

_INSERT_EVENT_SQL = (
    'INSERT INTO event_projection('
    'event_id, session, kind, created, incident_id, frame, '
    'inspection_version, detection_version, parse_status'
    ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)'
)

_INSERT_INCIDENT_SQL = (
    'INSERT INTO incident_projection('
    'incident_id, session, created, frame, source, injected, '
    'baseline_generation, trigger, drift_type, search_id, search_label, '
    'latest_assessment_id, latest_assessment_payload, '
    'latest_terminal_id, latest_terminal_kind, latest_terminal_created, latest_terminal_payload'
    ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
)

_INSERT_ATTACHMENT_SQL = (
    'INSERT INTO attachment_references('
    'event_id, slot, format_version, sha256, byte_count, media_type'
    ') VALUES (?, ?, ?, ?, ?, ?)'
)


def project_appended_event(
    db: sqlite3.Connection,
    *,
    event_id: int,
    session: str,
    kind: str,
    created: float,
    raw_payload: str,
) -> ProjectedEvent:
    projected = parse_projected_event(event_id, session, kind, created, raw_payload)
    db.execute(
        _UPSERT_SESSION_SQL,
        (
            projected.session,
            projected.created,
            projected.created,
            projected.event_id,
            projected.nonframe_id,
            projected.payload_chars,
        ),
    )
    db.execute(
        _INSERT_EVENT_SQL,
        (
            projected.event_id,
            projected.session,
            projected.kind,
            projected.created,
            projected.incident_id,
            projected.frame,
            projected.inspection_version,
            projected.detection_version,
            projected.parse_status,
        ),
    )
    if projected.attachments:
        db.executemany(
            _INSERT_ATTACHMENT_SQL,
            [
                (
                    ref.event_id,
                    ref.slot,
                    ref.format_version,
                    ref.sha256,
                    ref.byte_count,
                    ref.media_type,
                )
                for ref in projected.attachments
            ],
        )
    if projected.incident is not None:
        inc = projected.incident
        assessment_row = db.execute(
            "SELECT e.id, e.payload FROM event_projection p "
            "JOIN events e ON e.id = p.event_id "
            "WHERE p.session = ? AND p.kind = 'incident_assessment' AND p.incident_id = ? "
            "ORDER BY p.event_id DESC LIMIT 1",
            (inc.session, inc.incident_id),
        ).fetchone()
        terminal_row = db.execute(
            "SELECT e.id, e.kind, e.created, e.payload FROM event_projection p "
            "JOIN events e ON e.id = p.event_id "
            "WHERE p.session = ? AND p.kind IN ('incident_recovered', 'incident_closed') "
            "AND p.incident_id = ? ORDER BY p.event_id DESC LIMIT 1",
            (inc.session, inc.incident_id),
        ).fetchone()
        db.execute(
            _INSERT_INCIDENT_SQL,
            (
                inc.incident_id,
                inc.session,
                inc.created,
                inc.frame,
                inc.source,
                inc.injected,
                inc.baseline_generation,
                inc.trigger,
                inc.drift_type,
                inc.search_id,
                inc.search_label,
                assessment_row[0] if assessment_row else None,
                assessment_row[1] if assessment_row else None,
                terminal_row[0] if terminal_row else None,
                terminal_row[1] if terminal_row else None,
                terminal_row[2] if terminal_row else None,
                terminal_row[3] if terminal_row else None,
            ),
        )
    elif projected.kind == 'incident_assessment' and projected.incident_id is not None:
        db.execute(
            'UPDATE incident_projection '
            'SET latest_assessment_id = ?, latest_assessment_payload = ? '
            'WHERE incident_id = ? AND session = ? '
            'AND (latest_assessment_id IS NULL OR latest_assessment_id < ?)',
            (projected.event_id, raw_payload, projected.incident_id, projected.session, projected.event_id),
        )
    elif projected.kind in ('incident_recovered', 'incident_closed') and projected.incident_id is not None:
        db.execute(
            'UPDATE incident_projection '
            'SET latest_terminal_id = ?, latest_terminal_kind = ?, '
            'latest_terminal_created = ?, latest_terminal_payload = ? '
            'WHERE incident_id = ? AND session = ? '
            'AND (latest_terminal_id IS NULL OR latest_terminal_id < ?)',
            (
                projected.event_id,
                projected.kind,
                projected.created,
                raw_payload,
                projected.incident_id,
                projected.session,
                projected.event_id,
            ),
        )
    return projected


def rebuild_projections_in_transaction(
    db: sqlite3.Connection,
    *,
    batch_size: int = 500,
) -> dict[str, int]:
    """Clear and deterministically rebuild derived projection tables from events."""
    db.execute('DELETE FROM attachment_references')
    db.execute('DELETE FROM incident_projection')
    db.execute('DELETE FROM event_projection')
    db.execute('DELETE FROM session_projection')

    last_id = 0
    total_events = 0
    total_incidents = 0
    total_attachments = 0
    step = max(1, int(batch_size))

    while True:
        rows = db.execute(
            'SELECT id, session, kind, created, payload FROM events WHERE id > ? ORDER BY id LIMIT ?',
            (last_id, step),
        ).fetchall()
        if not rows:
            break
        session_params = []
        event_params = []
        incident_params = []
        attachment_params = []
        for event_id, session, kind, created, raw_payload in rows:
            projected = parse_projected_event(event_id, session, kind, created, raw_payload)
            session_params.append(
                (
                    projected.session,
                    projected.created,
                    projected.created,
                    projected.event_id,
                    projected.nonframe_id,
                    projected.payload_chars,
                )
            )
            event_params.append(
                (
                    projected.event_id,
                    projected.session,
                    projected.kind,
                    projected.created,
                    projected.incident_id,
                    projected.frame,
                    projected.inspection_version,
                    projected.detection_version,
                    projected.parse_status,
                )
            )
            if projected.incident is not None:
                inc = projected.incident
                incident_params.append(
                    (
                        inc.incident_id,
                        inc.session,
                        inc.created,
                        inc.frame,
                        inc.source,
                        inc.injected,
                        inc.baseline_generation,
                        inc.trigger,
                        inc.drift_type,
                        inc.search_id,
                        inc.search_label,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    )
                )
            for ref in projected.attachments:
                attachment_params.append(
                    (
                        ref.event_id,
                        ref.slot,
                        ref.format_version,
                        ref.sha256,
                        ref.byte_count,
                        ref.media_type,
                    )
                )
        db.executemany(_UPSERT_SESSION_SQL, session_params)
        db.executemany(_INSERT_EVENT_SQL, event_params)
        if incident_params:
            db.executemany(_INSERT_INCIDENT_SQL, incident_params)
        if attachment_params:
            db.executemany(_INSERT_ATTACHMENT_SQL, attachment_params)
        total_events += len(rows)
        total_incidents += len(incident_params)
        total_attachments += len(attachment_params)
        last_id = int(rows[-1][0])

    assessments = db.execute(
        'SELECT latest.incident_id, e.id, e.payload '
        'FROM ('
        '  SELECT p.session AS session, p.incident_id AS incident_id, MAX(p.event_id) AS max_id '
        '  FROM event_projection p '
        '  JOIN incident_projection i '
        '    ON i.incident_id = p.incident_id AND i.session = p.session '
        "  WHERE p.kind = 'incident_assessment' AND p.incident_id IS NOT NULL "
        '  GROUP BY p.session, p.incident_id'
        ') latest '
        'JOIN events e ON e.id = latest.max_id'
    ).fetchall()
    if assessments:
        db.executemany(
            'UPDATE incident_projection '
            'SET latest_assessment_id = ?, latest_assessment_payload = ? '
            'WHERE incident_id = ?',
            [(row[1], row[2], row[0]) for row in assessments],
        )

    terminals = db.execute(
        'SELECT latest.incident_id, e.id, e.kind, e.created, e.payload '
        'FROM ('
        '  SELECT p.session AS session, p.incident_id AS incident_id, MAX(p.event_id) AS max_id '
        '  FROM event_projection p '
        '  JOIN incident_projection i '
        '    ON i.incident_id = p.incident_id AND i.session = p.session '
        "  WHERE p.kind IN ('incident_recovered', 'incident_closed') AND p.incident_id IS NOT NULL "
        '  GROUP BY p.session, p.incident_id'
        ') latest '
        'JOIN events e ON e.id = latest.max_id'
    ).fetchall()
    if terminals:
        db.executemany(
            'UPDATE incident_projection '
            'SET latest_terminal_id = ?, latest_terminal_kind = ?, '
            'latest_terminal_created = ?, latest_terminal_payload = ? '
            'WHERE incident_id = ?',
            [(row[1], row[2], row[3], row[4], row[0]) for row in terminals],
        )

    sessions = db.execute('SELECT COUNT(*) FROM session_projection').fetchone()[0]
    return {
        'sessions': int(sessions),
        'events': total_events,
        'incidents': total_incidents,
        'attachment_references': total_attachments,
    }


def migrate_query_projections(db: sqlite3.Connection) -> None:
    create_projection_schema(db)
    rebuild_projections_in_transaction(db)
