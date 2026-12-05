"""Explicit retention and portable snapshots of application-owned workspace data."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import time
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

from src.datasets import digest, file_digest
from src.evidence_attachments import (
    EvidenceAttachmentError,
    _fsync_directory,
    attachment_root_for,
    build_attachment_manifest,
    collect_database_attachment_references,
    copy_verified_attachments,
    prune_unreferenced_blobs,
    verify_snapshot_attachments,
)
from src.regimes import verify_restored_regimes
from src.storage import EvidenceStore, restore_evidence
from src.sqlite_store import connect, TABLE_COLUMNS
from src.acquisition import write_json

DATA_DIRECTORIES = ('datasets', 'acquisition', 'inspection-results', 'review-studies')
MAX_FILES = 50000
MAX_BYTES = 20 * 1024**3


def managed_paths(database):
    database = Path(database).resolve()
    return [*(database.parent / name for name in DATA_DIRECTORIES),
            database.with_name(database.name + '-attachments'),
            database.with_name(database.name + '-regimes'),
            database.with_name(database.name + '-model.json'),
            database.with_name(database.name + '-vision-models'),
            database.parent / 'archives']


def workspace_inventory(database):
    files = []
    for root in managed_paths(database):
        if root.is_symlink(): raise ValueError('受管目录包含符号链接，须先将数据移入真实目录再备份')
        if not root.exists(): continue
        for path in root.rglob('*') if root.is_dir() else [root]:
            if path.is_symlink(): raise ValueError('受管数据包含符号链接，不能创建完整工作空间备份')
            if path.is_file(): files.append(path)
    if len(files) > MAX_FILES: raise ValueError('工作空间文件数超过备份上限 50000')
    total = sum(p.stat().st_size for p in files)
    if total > MAX_BYTES: raise ValueError('受管文件超过单次备份上限 20 GiB，请先归档到独立存储')
    return files, total


def backup_workspace(store, destination):
    """Called only while API writes/capture/model tasks are reserved inactive."""
    database = store.path.resolve()
    files, _ = workspace_inventory(database)
    stamps = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in files}
    active_attachments = attachment_root_for(database)
    managed_non_active = [p for p in files if not p.is_relative_to(active_attachments)]
    destination = Path(destination)
    with tempfile.TemporaryDirectory(prefix='spark-snapshot-') as temporary:
        temp_root = Path(temporary).resolve()
        snapshot = temp_root / database.name
        store.backup(snapshot)
        snapshot_attachments = attachment_root_for(snapshot)
        snapshot_attachment_files = (
            sorted(p for p in snapshot_attachments.rglob('*') if p.is_file())
            if snapshot_attachments.is_dir()
            else []
        )
        entries_to_pack = [
            (snapshot, database.name),
            *((p, p.relative_to(temp_root).as_posix()) for p in snapshot_attachment_files),
            *((p, p.relative_to(database.parent).as_posix()) for p in managed_non_active),
        ]
        if len(entries_to_pack) > MAX_FILES:
            raise ValueError('工作空间文件数超过备份上限 50000')
        packed_total = sum(p.stat().st_size for p, _ in entries_to_pack)
        if packed_total > MAX_BYTES:
            raise ValueError('工作空间超过单次备份 20 GiB 上限')

        manifest = {'schema_version': 1, 'database': database.name, 'created': time.time(),
                    'scope': '生产会话数据库及其图像附件、生产工况参考包、受管数据集、采集留存、上游结果、生产复核研究、视觉资产、模型配置及旧会话归档（含归档附件）',
                    'excluded': ['项目源码与 Python/Node 依赖', '外部原始数据和视频',
                                 '独立 Lab 实验数据库（lab.db）、Lab 图像附件与 Lab 私有复核研究',
                                 '官方语言模型 GGUF 缓存与 Ollama 运行时/驻留库', '进程 PID、运行日志和浏览器草稿'],
                    'files': {}}
        with ZipFile(destination, 'x', compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for path, relative in entries_to_pack:
                checksum, length = hashlib.sha256(), 0
                with path.open('rb') as stream, archive.open('workspace/' + relative, 'w', force_zip64=True) as output:
                    while chunk := stream.read(1024**2):
                        checksum.update(chunk); length += len(chunk); output.write(chunk)
                manifest['files'][relative] = {'sha256': checksum.hexdigest(), 'bytes': length}
            current, _ = workspace_inventory(database)
            if set(current) != set(files) or any((p.stat().st_size, p.stat().st_mtime_ns) != stamps[p] for p in files):
                raise RuntimeError('备份期间受管文件发生变化，未发布备份；请暂停其他终端写入后重试')
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, allow_nan=False))
    return manifest


def _validate_restored_archives(archives_root: Path) -> None:
    if not archives_root.exists():
        return
    if archives_root.is_symlink() or not archives_root.is_dir():
        raise ValueError('归档目录格式无效')
    sqlite_ids: set[str] = set()
    json_ids: set[str] = set()
    attachment_ids: set[str] = set()
    for entry in archives_root.iterdir():
        if entry.is_symlink():
            raise ValueError('归档目录包含符号链接')
        if entry.is_file() and re.fullmatch(r'[a-f0-9]{32}\.sqlite', entry.name):
            sqlite_ids.add(entry.stem)
        elif entry.is_file() and re.fullmatch(r'[a-f0-9]{32}\.json', entry.name):
            json_ids.add(entry.stem)
        elif entry.is_file() and re.fullmatch(r'[a-f0-9]{32}\.sqlite-(?:wal|shm)', entry.name):
            sidecar_id = entry.name.split('.', 1)[0]
            attachment_ids.add(sidecar_id)
        elif entry.is_dir() and re.fullmatch(r'[a-f0-9]{32}\.sqlite-attachments', entry.name):
            attachment_ids.add(entry.name.removesuffix('.sqlite-attachments'))
        else:
            raise ValueError(f'归档目录包含不受支持的文件：{entry.name}')

    if sqlite_ids != json_ids or not attachment_ids.issubset(sqlite_ids):
        raise ValueError('归档数据库、清单或伴随附件不配对')

    def invalid_constant(value):
        raise ValueError(f'归档清单含非法数值：{value}')

    for archive_id in sorted(sqlite_ids):
        db_file = archives_root / f'{archive_id}.sqlite'
        meta_file = archives_root / f'{archive_id}.json'
        meta = json.loads(meta_file.read_bytes(), parse_constant=invalid_constant)
        if not isinstance(meta, dict) or file_digest(db_file) != meta.get('sha256'):
            raise ValueError(f'归档 {archive_id} 摘要不一致')
        with connect(db_file, readonly=True) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError(f'归档 {archive_id} 数据库完整性检查失败')
            for (payload,) in db.execute('SELECT payload FROM events'):
                if not isinstance(json.loads(payload, parse_constant=invalid_constant), dict):
                    raise ValueError(f'归档 {archive_id} 事件 JSON 格式无效')
        try:
            verify_snapshot_attachments(
                db_file,
                expected_manifest=meta.get('attachments'),
            )
        except EvidenceAttachmentError as exc:
            raise ValueError(str(exc)) from exc


def restore_workspace(source, destination):
    """Extract into an exclusive new directory, validate all hashes and attachment closures before use."""
    destination = Path(destination).expanduser().resolve()
    if destination.exists(): raise ValueError('恢复目标已存在；请选择不存在的新工作空间目录')
    with ZipFile(source) as archive:
        if len(archive.infolist()) > MAX_FILES + 2: raise ValueError('备份文件数超过上限')
        if len(set(archive.namelist())) != len(archive.namelist()): raise ValueError('备份包含重复路径')
        if archive.getinfo('manifest.json').file_size > 16 * 1024**2: raise ValueError('备份清单过大')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('schema_version') != 1 or not isinstance(manifest.get('files'), dict): raise ValueError('工作空间备份版本或清单无效')
        name = manifest['database']
        if not isinstance(name, str) or Path(name).name != name or any(c in name for c in '\\:/\0') or name in ('', '.', '..', 'manifest.json'): raise ValueError('备份数据库名称无效')
        expected = {'manifest.json', *('workspace/' + p for p in manifest['files'])}
        if set(archive.namelist()) != expected or name not in manifest['files']: raise ValueError('备份清单与实际文件不一致')
        total = 0
        allowed = (*DATA_DIRECTORIES, 'archives', name + '-vision-models', name + '-attachments', name + '-regimes', name + '-model.json', name)
        for relative, record in manifest['files'].items():
            path = PurePosixPath(relative)
            if path.is_absolute() or '..' in path.parts or '\\' in relative or not path.parts or path.parts[0] not in allowed:
                raise ValueError('备份路径越界')
            if path.parts[0] in (name, name + '-model.json') and len(path.parts) != 1:
                raise ValueError('备份路径越界')
            info = archive.getinfo('workspace/' + relative)
            if ((info.external_attr >> 16) & 0o170000) == 0o120000: raise ValueError('备份包含符号链接')
            if info.file_size != record['bytes']: raise ValueError('备份文件大小不一致')
            total += info.file_size
        if total > MAX_BYTES: raise ValueError('备份解压后超过 20 GiB 上限')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(destination.parent).free < total + 64 * 1024**2: raise ValueError('恢复目标磁盘空间不足')
        destination.mkdir()  # Exclusive creation; never overwrite or attach an existing workspace.
        try:
            for relative, record in manifest['files'].items():
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open('workspace/' + relative) as stream, target.open('xb') as output:
                    shutil.copyfileobj(stream, output, 1024**2)
                if file_digest(target) != record['sha256']: raise ValueError('备份文件摘要不一致')
            with connect(destination / name, readonly=True) as db:
                if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok': raise ValueError('恢复数据库完整性检查失败')
            _validate_restored_archives(destination / 'archives')
            # Validate and migrate main DB + companion attachments together in private staging.
            staging = destination / '.spark-restore-staging'
            staging.mkdir()
            restore_evidence(destination / name, staging / name)
            shutil.rmtree(attachment_root_for(destination / name), ignore_errors=True)
            os.replace(staging / name, destination / name)
            staged_attachments = attachment_root_for(staging / name)
            if staged_attachments.exists():
                os.replace(staged_attachments, attachment_root_for(destination / name))
            shutil.rmtree(staging, ignore_errors=True)
            verify_restored_regimes(destination / name)
            config = destination / (name + '-model.json')
            if config.is_file():
                settings = json.loads(config.read_bytes())
                settings.setdefault('policy', {}).update(autostart=False, auto_restart=False)
                write_json(config, settings)
            write_json(destination / 'restoration.json', {'source_manifest': manifest, 'restored': time.time(),
                'runtime': 'inactive; external executable/cache paths must be checked on destination device',
                'automatic_model_actions_disabled': True})
        except Exception:
            shutil.rmtree(destination)
            raise
    return {'database': str(destination / name), 'source_preserved': True, 'files': len(manifest['files']),
            'excluded': manifest['excluded'], 'automatic_model_actions_disabled': True}


def retention_preview(store, current_session, before, keep_latest):
    with store.connect() as db:
        rows = db.execute(
            'SELECT session,started,last_event,event_count,last_event_id,payload_chars '
            'FROM session_projection ORDER BY last_event DESC,session'
        ).fetchall()
    protected = {r[0] for r in rows[:keep_latest]} | {current_session}
    selected = [{'session': r[0], 'started': r[1], 'last_event': r[2], 'count': r[3], 'revision': r[4], 'payload_bytes': r[5]}
                for r in rows if r[0] not in protected and r[2] < before]
    return {'sessions': selected, 'token': digest({'sessions': selected, 'current': current_session, 'before': before, 'keep_latest': keep_latest}),
            'events': sum(r['count'] for r in selected), 'payload_bytes': sum(r['payload_bytes'] for r in selected),
            'protected_current': current_session, 'keep_latest': keep_latest, 'before': before}


def archive_sessions(store, preview):
    if not preview['sessions']: raise ValueError('当前保留规则没有可归档的旧会话')
    root = store.path.parent / 'archives'
    if root.is_symlink(): raise ValueError('归档目录不能是符号链接')
    root.mkdir(exist_ok=True)
    target = root / (uuid.uuid4().hex + '.sqlite')
    archive = EvidenceStore(target)
    try:
        with store.attachments.lifecycle.shared():
            with store.connect() as source, archive.connect() as output:
                source.execute('BEGIN IMMEDIATE')
                for record in preview['sessions']:
                    session = record['session']
                    counts = source.execute('SELECT COUNT(*),MAX(id),MAX(created) FROM events WHERE session=?', (session,)).fetchone()
                    if counts != (record['count'], record['revision'], record['last_event']): raise RuntimeError('会话在预览后发生变化，请重新预览')
                    for rows in source.execute('SELECT id,session,kind,created,payload FROM events WHERE session=? ORDER BY id', (session,)):
                        output.execute('INSERT INTO events VALUES (?,?,?,?,?)', rows)
                    for row in source.execute('SELECT * FROM line_commands WHERE session=?', (session,)):
                        output.execute('INSERT INTO line_commands VALUES (?,?,?,?,?,?,?,?)', row)
                archived_refs = collect_database_attachment_references(output)
                if archived_refs:
                    copy_verified_attachments(
                        store.attachments,
                        archive.attachments,
                        archived_refs,
                        write_manifest_for_db=None,
                    )
                archive.rebuild_projections(connection=output)
                output.commit()
                output.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                output.execute('PRAGMA journal_mode=DELETE')
                if output.execute('PRAGMA integrity_check').fetchone()[0] != 'ok': raise RuntimeError('归档完整性检查失败')
                count = output.execute('SELECT COUNT(*) FROM events').fetchone()[0]
                if count != preview['events']: raise RuntimeError('归档数量不一致')
                # Verify content, not only row count, before removing any active evidence.
                # Sessions can have interleaved ids; compare each session independently.
                for record in preview['sessions']:
                    for table in ('events', 'line_commands'):
                        def content(db):
                            checksum = hashlib.sha256()
                            columns = ','.join(TABLE_COLUMNS[table])
                            for row in db.execute(f'SELECT {columns} FROM {table} WHERE session=? ORDER BY id', (record['session'],)):
                                checksum.update(json.dumps(row, ensure_ascii=False).encode())
                            return checksum.hexdigest()
                        if content(source) != content(output): raise RuntimeError('归档内容不一致')
                with target.open('r+b') as stream: os.fsync(stream.fileno())
                archive_sha256 = file_digest(target)
                attachment_manifest = build_attachment_manifest(archive_sha256, archived_refs)
                if archived_refs:
                    write_json(archive.attachments.root / 'manifest.json', attachment_manifest)
                    verify_snapshot_attachments(
                        target,
                        expected_manifest=attachment_manifest,
                        require_manifest_when_nonempty=True,
                    )
                write_json(
                    target.with_suffix('.json'),
                    {
                        'schema_version': 1,
                        'preview': preview,
                        'created': time.time(),
                        'sha256': archive_sha256,
                        'attachments': attachment_manifest,
                    },
                )
                _fsync_directory(root)
                for record in preview['sessions']:
                    source.execute('DELETE FROM events WHERE session=?', (record['session'],))
                    source.execute('DELETE FROM session_projection WHERE session=?', (record['session'],))
    except Exception:
        # A verified archive remains recoverable even if final deletion fails.
        if not target.with_suffix('.json').exists():
            for path in (
                target,
                target.with_name(target.name + '-wal'),
                target.with_name(target.name + '-shm'),
            ):
                path.unlink(missing_ok=True)
            shutil.rmtree(attachment_root_for(target), ignore_errors=True)
        raise

    # Prune unreferenced active blobs ONLY after the active SQLite transaction has committed.
    gc_report = prune_unreferenced_blobs(store.path)
    return {
        'archive': str(target),
        'events': preview['events'],
        'sessions': len(preview['sessions']),
        'archived_attachments': len(archived_refs),
        'attachment_gc': gc_report,
        'scope': '旧会话已归档；活动数据库空页可复用，归档保留原图和记录，受管数据/模型不清理',
    }


def compact_store(store):
    deadline = time.monotonic() + 60
    with store.connect() as db:
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        db.execute('VACUUM')
    return store.storage_info()
