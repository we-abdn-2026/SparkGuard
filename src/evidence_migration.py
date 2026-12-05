"""Explicit offline copy-based migration from inline base64 incidents to SHA-256 attachments."""

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Any
import uuid

from src.evidence_attachments import (
    AttachmentStore,
    EvidenceAttachmentError,
    _fsync_directory,
    _is_link,
    attachment_root_for,
    collect_database_attachment_references,
    copy_verified_attachments,
    parse_attachment_reference,
    validate_attachment_manifest_payload,
    verify_snapshot_attachments,
)
from src.query_projections import DRIFT_SEARCH_LABELS, DEFAULT_DRIFT_SEARCH_LABEL, rebuild_projections_in_transaction
from src.sqlite_store import SCHEMA_VERSION, SQLiteSchemaError, connect, initialize_database
from src.storage import EvidenceStore


def _reject_constant(value: str) -> Any:
    raise ValueError(f'证据含非法数值常量：{value}')


def _file_state(path: Path) -> tuple[bool, int, str]:
    if _is_link(path):
        raise ValueError(f'路径包含符号链接，拒绝迁移：{path}')
    if not path.exists():
        return (False, 0, '')
    if not path.is_file():
        raise ValueError(f'路径不是普通文件：{path}')
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return (True, size, digest.hexdigest())


def _capture_source_fingerprint(source: Path) -> dict[str, tuple[bool, int, str]]:
    return {
        'db': _file_state(source),
        'wal': _file_state(source.with_name(source.name + '-wal')),
        'shm': _file_state(source.with_name(source.name + '-shm')),
    }


def _check_no_link_ancestors(raw_path: Path) -> None:
    expanded = Path(raw_path).expanduser()
    # Find deepest existing ancestor, resolve OS aliases above it (e.g. /var -> /private/var on macOS),
    # and ensure neither the leaf nor any managed relative tail component is a symlink.
    if _is_link(expanded):
        raise ValueError(f'路径不能是符号链接：{raw_path}')
    probe = expanded
    while not probe.exists() and probe != probe.parent:
        if _is_link(probe):
            raise ValueError(f'路径包含符号链接：{probe}')
        probe = probe.parent
    if _is_link(probe):
        raise ValueError(f'路径包含符号链接：{probe}')


def _paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _raw_table_rows(path: Path, table: str, order_by: str) -> list[tuple]:
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            return []
        return db.execute(f'SELECT * FROM {table} ORDER BY {order_by}').fetchall()


def _exhaust_incident_pages(store: EvidenceStore, session: str, **kwargs: Any) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    before: int | None = None
    while True:
        page = store.incident_page(session, limit=50, before=before, **kwargs)
        collected.extend(page['items'])
        before = page['next_before']
        if before is None:
            break
    return collected


def _exhaust_pending(store: EvidenceStore) -> tuple[int, list[dict[str, Any]]]:
    collected: list[dict[str, Any]] = []
    before: int | None = None
    total = 0
    while True:
        page = store.pending_incidents(limit=50, before=before)
        total = page['pending_count']
        collected.extend(page['items'])
        before = page['next_before']
        if before is None:
            break
    return total, collected


def _verify_migration_equivalence(
    reference_db: Path,
    migrated_db: Path,
    converted_ids: set[int],
) -> None:
    ref_store = EvidenceStore(reference_db)
    mig_store = EvidenceStore(migrated_db)

    # 1. Business tables outside events must match row-for-row.
    for table, order_col in (
        ('model_tasks', 'id'),
        ('line_control', 'id'),
        ('line_commands', 'rowid'),
        ('regimes', 'id'),
        ('regime_versions', 'version_id'),
        ('workstation_preferences', 'key'),
        ('forecast_backtest_jobs', 'id'),
        ('fault_cases', 'case_id'),
    ):
        if _raw_table_rows(reference_db, table, order_col) != _raw_table_rows(migrated_db, table, order_col):
            raise RuntimeError(f'迁移发布前校验失败：{table} 原始记录不一致')

    # 2. Raw & hydrated event stream equivalence (streaming in batches).
    batch_size = 200
    last_id = 0
    distinct_frames_by_session: dict[str, set[int]] = {}
    distinct_gens_by_session: dict[str, set[int]] = {}
    search_terms_by_session: dict[str, set[str]] = {}

    with connect(reference_db, readonly=True) as ref_conn, connect(migrated_db, readonly=True) as mig_conn:
        ref_count = ref_conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        mig_count = mig_conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        if ref_count != mig_count:
            raise RuntimeError('迁移发布前校验失败：事件总数不一致')

        while True:
            ref_rows = ref_conn.execute(
                'SELECT id, session, kind, created, payload FROM events WHERE id > ? ORDER BY id LIMIT ?',
                (last_id, batch_size),
            ).fetchall()
            mig_rows = mig_conn.execute(
                'SELECT id, session, kind, created, payload FROM events WHERE id > ? ORDER BY id LIMIT ?',
                (last_id, batch_size),
            ).fetchall()
            if len(ref_rows) != len(mig_rows):
                raise RuntimeError('迁移发布前校验失败：事件分页批次长度不一致')
            if not ref_rows:
                break

            for ref_row, mig_row in zip(ref_rows, mig_rows):
                event_id, session, kind, created, ref_raw = ref_row
                m_id, m_session, m_kind, m_created, mig_raw = mig_row
                if (event_id, session, kind, created) != (m_id, m_session, m_kind, m_created):
                    raise RuntimeError(f'迁移发布前校验失败：事件 {event_id} 元数据不一致')

                if event_id not in converted_ids:
                    if mig_raw != ref_raw:
                        raise RuntimeError(f'迁移发布前校验失败：未转换事件 {event_id} 原始字节被修改')
                else:
                    ref_dict = json.loads(ref_raw, parse_constant=_reject_constant)
                    mig_dict = json.loads(mig_raw, parse_constant=_reject_constant)
                    if {k: v for k, v in ref_dict.items() if k != 'images'} != {
                        k: v for k, v in mig_dict.items() if k != 'images'
                    }:
                        raise RuntimeError(f'迁移发布前校验失败：转换事件 {event_id} 非图像字段发生变化')
                    if set(ref_dict['images'].keys()) != set(mig_dict['images'].keys()):
                        raise RuntimeError(f'迁移发布前校验失败：转换事件 {event_id} 图像槽位集合不一致')

                ref_hydrated = ref_store.attachments.hydrate_event({
                    'id': event_id,
                    'kind': kind,
                    'created': created,
                    'payload': json.loads(ref_raw, parse_constant=_reject_constant),
                })
                mig_hydrated = mig_store.attachments.hydrate_event({
                    'id': m_id,
                    'kind': m_kind,
                    'created': m_created,
                    'payload': json.loads(mig_raw, parse_constant=_reject_constant),
                })
                if ref_hydrated != mig_hydrated:
                    raise RuntimeError(f'迁移发布前校验失败：事件 {event_id} hydrated 结果不一致')

                payload_obj = ref_hydrated['payload']
                if kind in ('incident', 'incident_updated') and type(payload_obj.get('frame')) is int:
                    distinct_frames_by_session.setdefault(session, set()).add(payload_obj['frame'])
                if kind == 'incident':
                    if type(payload_obj.get('baseline_generation')) is int:
                        distinct_gens_by_session.setdefault(session, set()).add(payload_obj['baseline_generation'])
                    terms = search_terms_by_session.setdefault(
                        session,
                        {*DRIFT_SEARCH_LABELS.values(), DEFAULT_DRIFT_SEARCH_LABEL},
                    )
                    terms.add(str(event_id))
                    drift = (payload_obj.get('rule_report') or {}).get('drift_type') if isinstance(
                        payload_obj.get('rule_report'), dict
                    ) else None
                    if isinstance(drift, str) and drift:
                        terms.add(drift)

            last_id = int(ref_rows[-1][0])

    # 3. Full sessions() pagination & revision() equivalence.
    offset = 0
    all_sessions: list[str] = []
    while True:
        ref_page = ref_store.sessions(limit=100, offset=offset)
        mig_page = mig_store.sessions(limit=100, offset=offset)
        if ref_page != mig_page:
            raise RuntimeError('迁移发布前校验失败：sessions() 分页结果不一致')
        if not ref_page:
            break
        all_sessions.extend(item['session'] for item in ref_page)
        offset += len(ref_page)

    for session in all_sessions:
        if ref_store.revision(session) != mig_store.revision(session):
            raise RuntimeError(f'迁移发布前校验失败：会话 {session} revision 不一致')
        for status in ('all', 'pending', 'done'):
            if _exhaust_incident_pages(ref_store, session, status=status) != _exhaust_incident_pages(
                mig_store, session, status=status
            ):
                raise RuntimeError(f'迁移发布前校验失败：会话 {session} status={status} 分页不一致')
        for frame in sorted(distinct_frames_by_session.get(session, ())):
            if _exhaust_incident_pages(ref_store, session, frame=frame) != _exhaust_incident_pages(
                mig_store, session, frame=frame
            ):
                raise RuntimeError(f'迁移发布前校验失败：会话 {session} frame={frame} 筛选不一致')
        for gen in sorted(distinct_gens_by_session.get(session, ())):
            if _exhaust_incident_pages(ref_store, session, baseline_generation=gen) != _exhaust_incident_pages(
                mig_store, session, baseline_generation=gen
            ):
                raise RuntimeError(f'迁移发布前校验失败：会话 {session} baseline_generation={gen} 筛选不一致')
        for query in sorted(search_terms_by_session.get(session, ())):
            if _exhaust_incident_pages(ref_store, session, search=query) != _exhaust_incident_pages(
                mig_store, session, search=query
            ):
                raise RuntimeError(f'迁移发布前校验失败：会话 {session} search={query!r} 搜索结果不一致')

    # 4. Global pending_incidents() equivalence.
    if _exhaust_pending(ref_store) != _exhaust_pending(mig_store):
        raise RuntimeError('迁移发布前校验失败：全局 pending_incidents() 结果不一致')


def migrate_evidence(source: Path, destination: Path, *, batch_size: int = 100) -> dict[str, Any]:
    """Copy a stopped evidence DB to a new path, externalizing inline PNGs with full verification."""
    raw_source = Path(source)
    raw_dest = Path(destination)
    _check_no_link_ancestors(raw_source)
    _check_no_link_ancestors(raw_dest)

    source_path = raw_source.parent.resolve(strict=False) / raw_source.name
    dest_path = raw_dest.parent.resolve(strict=False) / raw_dest.name

    if not source_path.is_file():
        raise ValueError('迁移源数据库不存在')
    if source_path == dest_path:
        raise ValueError('迁移目标不能与源数据库相同；请指定全新路径')

    source_att_root = attachment_root_for(source_path)
    dest_att_root = attachment_root_for(dest_path)
    if _is_link(source_att_root):
        raise ValueError('源伴随附件目录包含符号链接，拒绝迁移')

    source_companions = (
        source_path,
        source_path.with_name(source_path.name + '-wal'),
        source_path.with_name(source_path.name + '-shm'),
        source_att_root,
    )
    dest_companions = (
        dest_path,
        dest_path.with_name(dest_path.name + '-wal'),
        dest_path.with_name(dest_path.name + '-shm'),
        dest_att_root,
    )
    for left in source_companions:
        for right in dest_companions:
            if _paths_overlap(left, right):
                raise ValueError('迁移源路径或其伴随文件与目标路径重叠；请指定独立新目录或文件名')

    if any(p.exists() or _is_link(p) for p in dest_companions):
        raise ValueError('迁移目标或其伴随 WAL／附件路径已存在；请选择全新目标路径')

    initial_source_state = _capture_source_fingerprint(source_path)

    with tempfile.TemporaryDirectory(prefix='spark-evidence-migrate-src-') as temp_work:
        work_root = Path(temp_work).resolve()
        staged_source_dir = work_root / 'staged-source'
        staged_source_dir.mkdir()
        staged_source_db = staged_source_dir / source_path.name

        # Byte-copy source DB and any existing WAL into private staging so SQLite NEVER touches source!
        with source_path.open('rb') as src_f, staged_source_db.open('xb') as dst_f:
            shutil.copyfileobj(src_f, dst_f, 1024 * 1024)
        source_wal = source_path.with_name(source_path.name + '-wal')
        if initial_source_state['wal'][0]:
            staged_wal = staged_source_db.with_name(staged_source_db.name + '-wal')
            with source_wal.open('rb') as src_w, staged_wal.open('xb') as dst_w:
                shutil.copyfileobj(src_w, dst_w, 1024 * 1024)

        if _capture_source_fingerprint(source_path) != initial_source_state:
            raise RuntimeError('迁移复制期间检测到源数据库或 WAL 发生变化；请先停止源库写入后再执行离线迁移')

        # Validate staged source DB (recovers staged WAL safely inside temp_work without ever opening source_path in SQLite!).
        with connect(staged_source_db, wal=False) as staged_conn:
            if staged_conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('迁移源数据库完整性检查失败')
            cols = {r[1] for r in staged_conn.execute('PRAGMA table_info(events)')}
            if cols != {'id', 'session', 'kind', 'created', 'payload'}:
                raise ValueError('不是受支持的会话证据数据库')
            for (raw_payload,) in staged_conn.execute('SELECT payload FROM events'):
                if not isinstance(json.loads(raw_payload, parse_constant=_reject_constant), dict):
                    raise ValueError('源数据库事件 payload 不是受支持的 JSON 对象')
            try:
                existing_source_refs = collect_database_attachment_references(staged_conn)
            except EvidenceAttachmentError as exc:
                raise ValueError(str(exc)) from exc

        try:
            if existing_source_refs:
                if not source_att_root.is_dir():
                    raise EvidenceAttachmentError('源数据库包含外置图像引用，但缺少伴随附件目录')
                manifest_file = source_att_root / 'manifest.json'
                if manifest_file.exists() and not initial_source_state['wal'][0]:
                    manifest_obj = json.loads(manifest_file.read_bytes(), parse_constant=_reject_constant)
                    validate_attachment_manifest_payload(
                        manifest_obj,
                        expected_db_sha256=initial_source_state['db'][2],
                        expected_refs=existing_source_refs,
                    )
                src_att_store = AttachmentStore(source_path)
                for ref in existing_source_refs.values():
                    src_att_store.read_png_bytes(ref)
        except (OSError, ValueError, EvidenceAttachmentError) as exc:
            raise ValueError(f'源数据库伴随图像附件校验失败：{exc}') from exc

        # Build isolated upgraded reference baseline copy (for pre-publish comparison).
        reference_dir = work_root / 'reference'
        reference_dir.mkdir()
        reference_db = reference_dir / source_path.name
        with connect(staged_source_db, readonly=True) as src_ro, connect(reference_db, wal=False) as ref_target:
            src_ro.backup(ref_target)
        if existing_source_refs:
            try:
                copy_verified_attachments(
                    AttachmentStore(source_path),
                    AttachmentStore(reference_db),
                    existing_source_refs,
                    write_manifest_for_db=None,
                )
            except EvidenceAttachmentError as exc:
                raise ValueError(str(exc)) from exc
        initialize_database(reference_db)

        # Stage destination in destination.parent so final publish is same-filesystem atomic rename.
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        publish_stage = dest_path.parent / f'.spark-migrate-stage-{uuid.uuid4().hex}'
        publish_stage.mkdir()
        try:
            work_dest_db = publish_stage / dest_path.name
            with connect(staged_source_db, readonly=True) as src_ro, connect(work_dest_db, wal=False) as dst_target:
                src_ro.backup(dst_target)
            initialize_database(work_dest_db)

            source_att_store = AttachmentStore(source_path)
            work_dest_att_store = AttachmentStore(work_dest_db)

            converted_incidents = 0
            converted_slots = 0
            copied_external_slots = 0
            converted_ids: set[int] = set()
            step = max(1, int(batch_size))
            cursor_id = 0

            with connect(work_dest_db) as db:
                db.execute('BEGIN IMMEDIATE')
                try:
                    while True:
                        rows = db.execute(
                            "SELECT id, payload FROM events WHERE kind = 'incident' AND id > ? ORDER BY id LIMIT ?",
                            (cursor_id, step),
                        ).fetchall()
                        if not rows:
                            break
                        updates: list[tuple[str, int]] = []
                        for event_id, raw_payload in rows:
                            payload = json.loads(raw_payload, parse_constant=_reject_constant)
                            images = payload.get('images')
                            if images is None:
                                continue
                            if not isinstance(images, dict):
                                raise ValueError(f'事件 {event_id} 的 images 字段不是对象，拒绝迁移')
                            new_images: dict[str, Any] = {}
                            row_converted = False
                            for slot, item in images.items():
                                if not isinstance(slot, str) or not slot:
                                    raise ValueError(f'事件 {event_id} 存在非法图像槽位名')
                                if item is None:
                                    new_images[slot] = None
                                elif isinstance(item, str):
                                    try:
                                        png_bytes = base64.b64decode(item.encode('ascii'), validate=True)
                                    except Exception as exc:
                                        raise ValueError(
                                            f'事件 {event_id}.{slot} 内联 base64 解码失败，拒绝跳过损坏图像'
                                        ) from exc
                                    if base64.b64encode(png_bytes).decode('ascii') != item:
                                        raise ValueError(
                                            f'事件 {event_id}.{slot} 内联 base64 非规范编码，无法精确往返还原'
                                        )
                                    try:
                                        ref = work_dest_att_store.put_png_bytes(png_bytes)
                                    except EvidenceAttachmentError as exc:
                                        raise ValueError(
                                            f'事件 {event_id}.{slot} PNG 校验或写入失败：{exc}'
                                        ) from exc
                                    new_images[slot] = ref.to_payload()
                                    row_converted = True
                                    converted_slots += 1
                                elif isinstance(item, dict):
                                    try:
                                        ref = parse_attachment_reference(item, slot=f'event {event_id}.{slot}')
                                        png_bytes = source_att_store.read_png_bytes(ref, slot=slot)
                                        written = work_dest_att_store.put_png_bytes(png_bytes)
                                        if written != ref:
                                            raise EvidenceAttachmentError('复制已有外置附件摘要不一致')
                                    except EvidenceAttachmentError as exc:
                                        raise ValueError(
                                            f'事件 {event_id}.{slot} 既有外置附件校验失败：{exc}'
                                        ) from exc
                                    new_images[slot] = item
                                    copied_external_slots += 1
                                else:
                                    raise ValueError(f'事件 {event_id}.{slot} 图像值类型不受支持')

                            if row_converted:
                                updated_payload = {**payload, 'images': new_images}
                                updates.append(
                                    (json.dumps(updated_payload, ensure_ascii=False, allow_nan=False), int(event_id))
                                )
                                converted_incidents += 1
                                converted_ids.add(int(event_id))

                        if updates:
                            db.executemany('UPDATE events SET payload = ? WHERE id = ?', updates)
                        cursor_id = int(rows[-1][0])

                    projection_counts = rebuild_projections_in_transaction(db)
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('迁移目标数据库完整性检查失败')

            try:
                final_refs = verify_snapshot_attachments(work_dest_db)
            except EvidenceAttachmentError as exc:
                raise RuntimeError(f'迁移目标附件闭包校验失败：{exc}') from exc

            _verify_migration_equivalence(reference_db, work_dest_db, converted_ids)

            if _capture_source_fingerprint(source_path) != initial_source_state:
                raise RuntimeError('迁移发布前检测到源数据库或 WAL 发生变化；已放弃发布并保留源库原样')
            if any(p.exists() or _is_link(p) for p in dest_companions):
                raise ValueError('迁移目标或其伴随路径在迁移期间被创建，拒绝覆盖')

            with work_dest_db.open('r+b') as db_stream:
                os.fsync(db_stream.fileno())

            staged_att_root = attachment_root_for(work_dest_db)
            published_att = False
            published_db = False
            try:
                if staged_att_root.exists():
                    os.replace(staged_att_root, dest_att_root)
                    published_att = True
                os.replace(work_dest_db, dest_path)
                published_db = True
                _fsync_directory(dest_path.parent)
            except BaseException:
                if published_db:
                    dest_path.unlink(missing_ok=True)
                if published_att:
                    shutil.rmtree(dest_att_root, ignore_errors=True)
                raise
        finally:
            shutil.rmtree(publish_stage, ignore_errors=True)

    return {
        'source': str(source_path),
        'destination': str(dest_path),
        'attachments_directory': str(dest_att_root) if final_refs else None,
        'schema_version': SCHEMA_VERSION,
        'events': projection_counts['events'],
        'sessions': projection_counts['sessions'],
        'incidents': projection_counts['incidents'],
        'converted_incidents': converted_incidents,
        'converted_image_slots': converted_slots,
        'copied_external_slots': copied_external_slots,
        'unique_blobs': len(final_refs),
        'source_preserved': True,
    }
