"""Append-only local evidence, scoped to a monitoring session."""

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from src.evidence_attachments import (
    AttachmentStore,
    EvidenceAttachmentError,
    _is_link,
    attachment_root_for,
    collect_database_attachment_references,
    copy_verified_attachments,
    verify_snapshot_attachments,
)
from src.query_projections import project_appended_event, rebuild_projections_in_transaction
from src.sqlite_store import connect, initialize_database


class EvidenceStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.attachments = AttachmentStore(self.path)
        initialize_database(self.path)

    def _hydrate_row(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return self.attachments.hydrate_event({
            "id": row[0],
            "kind": row[1],
            "created": row[2],
            "payload": json.loads(row[3]),
        })

    def connect(self):
        return connect(self.path)

    def append(self, session: str, kind: str, created: float, payload: dict[str, Any], *,
               connection: sqlite3.Connection | None = None) -> int:
        return self.append_many(session, [(kind, created, payload)], connection=connection)[0]

    def append_many(self, session: str, events: list[tuple[str, float, dict[str, Any]]], *,
                    connection: sqlite3.Connection | None = None) -> list[int]:
        """Publish related evidence together, or leave the journal unchanged."""
        encoded = [(kind, created, json.dumps(payload, ensure_ascii=False, allow_nan=False))
                   for kind, created, payload in events]

        def insert(db: sqlite3.Connection) -> list[int]:
            started_tx = not db.in_transaction
            if started_tx:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("SAVEPOINT spark_append_many")
            try:
                ids: list[int] = []
                for kind, created, raw_payload in encoded:
                    cursor = db.execute(
                        "INSERT INTO events(session,kind,created,payload) VALUES (?,?,?,?)",
                        (session, kind, created, raw_payload),
                    )
                    event_id = int(cursor.lastrowid)
                    project_appended_event(
                        db,
                        event_id=event_id,
                        session=session,
                        kind=kind,
                        created=created,
                        raw_payload=raw_payload,
                    )
                    ids.append(event_id)
            except BaseException:
                if started_tx:
                    db.rollback()
                else:
                    db.execute("ROLLBACK TO spark_append_many")
                    db.execute("RELEASE spark_append_many")
                raise
            else:
                if not started_tx:
                    db.execute("RELEASE spark_append_many")
                return ids

        if connection is not None:
            return insert(connection)
        with self.connect() as db:
            return insert(db)

    def rebuild_projections(
        self,
        *,
        connection: sqlite3.Connection | None = None,
        batch_size: int = 500,
    ) -> dict[str, int]:
        """Rebuild derived query projections from immutable events in one transaction."""
        def rebuild(db: sqlite3.Connection) -> dict[str, int]:
            started_tx = not db.in_transaction
            if started_tx:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("SAVEPOINT spark_rebuild_projections")
            try:
                counts = rebuild_projections_in_transaction(db, batch_size=batch_size)
            except BaseException:
                if started_tx:
                    db.rollback()
                else:
                    db.execute("ROLLBACK TO spark_rebuild_projections")
                    db.execute("RELEASE spark_rebuild_projections")
                raise
            else:
                if not started_tx:
                    db.execute("RELEASE spark_rebuild_projections")
                return counts

        if connection is not None:
            return rebuild(connection)
        with self.connect() as db:
            return rebuild(db)

    def events(self, session: str, limit: int = 1000, kind: str | None = None) -> list[dict[str, Any]]:
        filter_sql = " AND kind=?" if kind is not None else ""
        parameters = (session, kind) if kind is not None else (session,)
        with self.attachments.lifecycle.shared():
            with self.connect() as db:
                rows = db.execute(
                    "SELECT id,kind,created,payload FROM events WHERE session=?" + filter_sql + " ORDER BY id DESC LIMIT ?",
                    (*parameters, max(1, min(limit, 10000))),
                ).fetchall()
            return [self._hydrate_row(row) for row in reversed(rows)]

    def count(self, session: str) -> int:
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM events WHERE session=?", (session,)).fetchone()[0]

    def all_events(self, session: str, kind: str | None = None, incident_id: int | None = None):
        with self.attachments.lifecycle.shared():
            with self.connect() as db:
                if incident_id is not None:
                    conditions = ['p.session=?']
                    parameters: list[Any] = [session]
                    if kind is not None:
                        conditions.append('p.kind=?')
                        parameters.append(kind)
                    conditions.append('p.incident_id=?')
                    parameters.append(incident_id)
                    rows = db.execute(
                        'SELECT e.id,e.kind,e.created,e.payload '
                        'FROM event_projection p JOIN events e ON e.id=p.event_id '
                        'WHERE ' + ' AND '.join(conditions) + ' ORDER BY p.event_id',
                        parameters,
                    ).fetchall()
                else:
                    conditions, parameters = ['session=?'], [session]
                    if kind is not None:
                        conditions.append('kind=?')
                        parameters.append(kind)
                    rows = db.execute(
                        'SELECT id,kind,created,payload FROM events WHERE ' + ' AND '.join(conditions) + ' ORDER BY id',
                        parameters,
                    ).fetchall()
            return [self._hydrate_row(r) for r in rows]

    def export_session(self, session, metadata):
        """Stream one read snapshot without holding capture's lock or buffering images."""
        with self.attachments.lifecycle.shared(), self.connect() as db:
            db.execute('BEGIN')
            count = db.execute('SELECT COUNT(*) FROM events WHERE session=?', (session,)).fetchone()[0]
            header = {**metadata, 'schema_version': 1, 'session': session, 'total_events': count,
                      'event_limit': None, 'truncated': False}
            yield (json.dumps(header, ensure_ascii=False, allow_nan=False)[:-1] + ',"events":[').encode()
            first = True
            for row in db.execute('SELECT id,kind,created,payload FROM events WHERE session=? ORDER BY id', (session,)):
                event = self._hydrate_row(row)
                yield (('' if first else ',') + json.dumps(event, ensure_ascii=False, allow_nan=False)).encode()
                first = False
            yield b']}'

    def incident_page(self, session, *, limit=50, before=None, status='all', search='',
                      frame=None, baseline_generation=None, include_terminal: bool = False):
        """Keyset pagination and latest assessment in one consistent SQLite snapshot."""
        predicates, parameters = ['p.session=?'], [session]
        if before is not None:
            predicates.append('p.incident_id<?')
            parameters.append(before)
        if frame is not None:
            predicates.append(
                "(p.frame=? OR EXISTS ("
                "SELECT 1 FROM event_projection u "
                "WHERE u.session=p.session AND u.kind='incident_updated' "
                "AND u.incident_id=p.incident_id AND u.frame=?))"
            )
            parameters.extend([frame, frame])
        if baseline_generation is not None:
            predicates.append('p.baseline_generation=?')
            parameters.append(baseline_generation)
        if status != 'all':
            predicates.append('p.latest_assessment_id IS ' + ('NULL' if status == 'pending' else 'NOT NULL'))
        if search:
            predicates.append(
                "(p.search_id LIKE ? ESCAPE '\\' "
                "OR p.drift_type LIKE ? ESCAPE '\\' "
                "OR p.search_label LIKE ? ESCAPE '\\')"
            )
            escaped = search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            parameters.extend([f'%{escaped}%'] * 3)
        # Never retrieve frozen image payloads for a queue of summaries.
        fields = ['frame', 'source', 'injected', 'baseline_generation', 'trigger']
        terminal_cols = (
            ',p.latest_terminal_id,p.latest_terminal_kind,p.latest_terminal_created,p.latest_terminal_payload'
            if include_terminal
            else ''
        )
        with self.connect() as db:
            rows = db.execute(
                'SELECT p.incident_id,p.created,p.frame,p.source,p.injected,'
                'p.baseline_generation,p.trigger,p.drift_type,p.latest_assessment_payload'
                + terminal_cols
                + ' FROM incident_projection p WHERE '
                + ' AND '.join(predicates)
                + ' ORDER BY p.incident_id DESC LIMIT ?',
                (*parameters, limit + 1),
            ).fetchall()
        items = []
        for r in rows[:limit]:
            item = {
                'id': r[0],
                'created': r[1],
                **dict(zip(fields, r[2:7])),
                'drift_type': r[7],
                'assessment': json.loads(r[8]) if r[8] else None,
            }
            if include_terminal:
                item['terminal'] = (
                    {
                        'id': r[9],
                        'kind': r[10],
                        'created': r[11],
                        'payload': json.loads(r[12]),
                    }
                    if r[9] is not None and r[12] is not None
                    else None
                )
            items.append(item)
        return {'items': items, 'next_before': items[-1]['id'] if len(rows) > limit else None}

    def pending_incidents(self, limit=20, before=None):
        """All sessions in the active database; no image payloads or assessment claims."""
        with self.connect() as db:
            db.execute('BEGIN')
            count = db.execute(
                'SELECT COUNT(*) FROM incident_projection WHERE latest_assessment_id IS NULL'
            ).fetchone()[0]
            rows = db.execute(
                'SELECT incident_id,session,created,trigger,drift_type,source '
                'FROM incident_projection '
                'WHERE latest_assessment_id IS NULL AND incident_id < ? '
                'ORDER BY incident_id DESC LIMIT ?',
                (before or 2**63 - 1, limit + 1),
            ).fetchall()
        items = [dict(zip(('id', 'session', 'created', 'trigger', 'drift_type', 'source'), row)) for row in rows[:limit]]
        return {'items': items, 'pending_count': count, 'next_before': items[-1]['id'] if len(rows) > limit else None,
                'scope': 'active_database', 'observed_at': time.time()}

    def revision(self, session: str) -> int:
        with self.connect() as db:
            row = db.execute(
                'SELECT nonframe_revision FROM session_projection WHERE session=?',
                (session,),
            ).fetchone()
        return 0 if row is None else int(row[0])

    def backup(self, destination: Path):
        """Snapshot committed WAL evidence and its referenced attachment closure."""
        destination = Path(destination)
        if _is_link(destination):
            raise ValueError('备份目标不能是符号链接')
        companions = (
            destination,
            destination.with_name(destination.name + '-wal'),
            destination.with_name(destination.name + '-shm'),
            attachment_root_for(destination),
        )
        if any(path.exists() or _is_link(path) for path in companions):
            raise ValueError('备份目标已存在，请选择新路径')
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        deadline = time.monotonic() + 60

        def progress(*_):
            if time.monotonic() > deadline:
                raise RuntimeError('证据备份超时，请稍后重试')

        try:
            with self.attachments.lifecycle.shared():
                with connect(self.path, readonly=True) as source, connect(destination, wal=False) as target:
                    source.backup(target, pages=128, progress=progress, sleep=.01)
                    if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                        raise RuntimeError('证据备份完整性检查失败')
                    # Authoritative closure comes strictly from the completed snapshot DB.
                    refs = collect_database_attachment_references(target)
                if refs:
                    copy_verified_attachments(
                        self.attachments,
                        AttachmentStore(destination),
                        refs,
                        write_manifest_for_db=destination,
                    )
                    verify_snapshot_attachments(destination, require_manifest_when_nonempty=True)
        except Exception:
            for path in (
                destination,
                destination.with_name(destination.name + '-wal'),
                destination.with_name(destination.name + '-shm'),
            ):
                path.unlink(missing_ok=True)
            shutil.rmtree(attachment_root_for(destination), ignore_errors=True)
            raise

    def storage_info(self):
        with self.connect() as db:
            events, sessions = db.execute('SELECT COUNT(*),COUNT(DISTINCT session) FROM events').fetchone()
        try:
            wal_bytes = self.path.with_name(self.path.name + '-wal').stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        attachment_files, attachment_bytes = self.attachments.storage_usage()
        return {
            'database_bytes': self.path.stat().st_size,
            'wal_bytes': wal_bytes,
            'attachment_bytes': attachment_bytes,
            'attachment_files': attachment_files,
            'events': events,
            'sessions': sessions,
            'scope': '会话图像、指标、事件、人工记录和模型操作记录；不含外部数据集、模型文件及部署配置',
        }

    def event(self, session: str, event_id: int) -> dict[str, Any]:
        with self.attachments.lifecycle.shared():
            with self.connect() as db:
                row = db.execute(
                    "SELECT id,kind,created,payload FROM events WHERE session=? AND id=?",
                    (session, event_id),
                ).fetchone()
            if row is None:
                raise ValueError("Evidence event does not exist in this session")
            return self._hydrate_row(row)

    def sessions(self, limit: int = 30, offset: int = 0) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT session, started, last_event, event_count FROM session_projection "
                "ORDER BY last_event DESC,session LIMIT ? OFFSET ?",
                (max(1, min(limit, 100)), offset),
            ).fetchall()
        return [{"session": row[0], "started": row[1], "last_event": row[2], "count": row[3]} for row in rows]


def restore_evidence(source: Path, destination: Path):
    """Validate a backup and its companion attachments, then publish a new DB."""
    raw_source, raw_dest = Path(source), Path(destination)
    if _is_link(raw_source):
        raise ValueError('备份文件不能是符号链接')
    if _is_link(raw_dest):
        raise ValueError('恢复目标不能是符号链接')
    source = raw_source.resolve()
    if not source.is_file():
        raise ValueError('备份文件不存在')
    destination = raw_dest.parent.resolve(strict=False) / raw_dest.name
    source_companions = (
        source,
        source.with_name(source.name + '-wal'),
        source.with_name(source.name + '-shm'),
        attachment_root_for(source),
    )
    dest_companions = (
        destination,
        destination.with_name(destination.name + '-wal'),
        destination.with_name(destination.name + '-shm'),
        attachment_root_for(destination),
    )
    for src_item in source_companions:
        for dst_item in dest_companions:
            if src_item == dst_item or src_item.is_relative_to(dst_item) or dst_item.is_relative_to(src_item):
                raise ValueError('恢复目标与备份源或其伴随路径重叠；请选择新数据库路径')
    if any(path.exists() or _is_link(path) for path in dest_companions):
        raise ValueError('恢复目标已存在；请选择新数据库路径')

    with connect(source, readonly=True) as backup:
        if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('备份数据库完整性检查失败')
        columns = {row[1] for row in backup.execute('PRAGMA table_info(events)')}
        if columns != {'id', 'session', 'kind', 'created', 'payload'}:
            raise ValueError('不是受支持的会话证据备份')

        def invalid_constant(value):
            raise ValueError(f'证据含非法数值：{value}')

        for (payload,) in backup.execute('SELECT payload FROM events'):
            if not isinstance(json.loads(payload, parse_constant=invalid_constant), dict):
                raise ValueError('备份证据格式无效')

    try:
        refs = verify_snapshot_attachments(source)
    except EvidenceAttachmentError as exc:
        raise ValueError(str(exc)) from exc

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Reserve exclusively: another process cannot make us overwrite its database.
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        if refs:
            copy_verified_attachments(
                AttachmentStore(source),
                AttachmentStore(destination),
                refs,
                write_manifest_for_db=None,
            )
        with connect(source, readonly=True) as backup, connect(destination, wal=False) as target:
            backup.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('恢复数据库完整性检查失败')
            count = target.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        initialize_database(destination)
        verify_snapshot_attachments(destination)
    except Exception:
        for path in (
            destination,
            destination.with_name(destination.name + '-wal'),
            destination.with_name(destination.name + '-shm'),
        ):
            path.unlink(missing_ok=True)
        shutil.rmtree(attachment_root_for(destination), ignore_errors=True)
        raise
    return {
        'path': str(destination),
        'events': count,
        'attachments': len(refs),
        'source_preserved': True,
    }
