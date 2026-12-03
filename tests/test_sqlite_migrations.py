"""SQLite lifecycle, historical data and failure boundaries (no device/model IO)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

import pytest

from src import sqlite_store
from src.line_control import LineControl
from src.llm.tasks import ModelTasks
from src.storage import EvidenceStore, restore_evidence
from src.workspace import archive_sessions, backup_workspace, restore_workspace, retention_preview


def legacy_database(path, *, commands=False):
    """Pre-versioning layout, deliberately independent of the migration code."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, session TEXT NOT NULL, '
                   'kind TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL)')
        db.execute('CREATE TABLE model_tasks (id TEXT PRIMARY KEY, created REAL NOT NULL, record TEXT NOT NULL)')
        db.execute('CREATE TABLE line_control (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        db.execute('INSERT INTO model_tasks VALUES (?,?,?)',
                   ('task', 1., '{"id":"task","created":1,"status":"failed","error":"原失败"}'))
        db.execute('INSERT INTO line_control VALUES (1,?)',
                   (json.dumps({'state': 'stopped', 'policy': {'enabled': True}, 'original': '停线锁定'}),))
        events = [
            ('unknown_future_event', '{ "opaque" : [1, "原文"] }'),
            ('line_command', '{"id":"ack","action":"stop","session":"old"}'),
            ('line_feedback', '{"command_id":"ack","feedback":{"acknowledged":true,"state":"stopped"}}'),
            ('line_command', '{"id":"lost","action":"stop","session":"old"}'),
            ('line_control_error', '{"command_id":"lost","error":"超时未知"}'),
            ('line_confirmation', '{"command_id":"lost","state":"stopped","actor":"human"}'),
            ('line_command', '{"id":"no-feedback","action":"stop","session":"old"}'),
        ]
        for i, (kind, raw) in enumerate(events, 1):
            db.execute('INSERT INTO events VALUES (?,?,?,?,?)', (i, 'old', kind, float(i), raw))
        if commands:
            db.execute('CREATE TABLE line_commands (id TEXT PRIMARY KEY, created REAL NOT NULL, '
                       'session TEXT NOT NULL, command TEXT NOT NULL, result TEXT NOT NULL, '
                       'feedback TEXT, error TEXT NOT NULL, confirmation TEXT)')
            # Existing records must never be replaced by inferred journal outcomes.
            db.execute('INSERT INTO line_commands VALUES (?,?,?,?,?,?,?,?)',
                       ('ack', 2., 'old', events[1][1], 'unknown', '{"original":true}', '原反馈', '{"actor":"original"}'))
    return raw_rows(path)


def raw_rows(path):
    with closing(sqlite3.connect(path)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {table: db.execute(f'SELECT * FROM {table} ORDER BY id').fetchall()
                for table in ('events', 'model_tasks', 'line_control', 'line_commands') if table in tables}


def version(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('PRAGMA user_version').fetchone()[0]


@pytest.mark.parametrize('owner', [EvidenceStore, ModelTasks])
def test_shared_policy_distinct_connections_thread_affinity_and_closure(tmp_path, owner):
    store = owner(tmp_path / 'nested' / 'workstation.db')
    with store.connect() as first, store.connect() as second:
        assert first is not second
        for db in (first, second):
            assert db.execute('PRAGMA journal_mode').fetchone() == ('wal',)
            assert db.execute('PRAGMA foreign_keys').fetchone() == (1,)
            assert db.execute('PRAGMA busy_timeout').fetchone() == (10000,)
            assert db.execute('PRAGMA user_version').fetchone() == (sqlite_store.SCHEMA_VERSION,)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(sqlite3.ProgrammingError, match='thread'):
                executor.submit(first.execute, 'SELECT 1').result()
            def independent():
                with store.connect() as db:
                    return db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            assert executor.submit(independent).result() == 0
    for db in (first, second):
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            db.execute('SELECT 1')


def test_external_transaction_rolls_back_all_business_writes(tmp_path):
    store = EvidenceStore(tmp_path / 'workstation.db')
    with pytest.raises(RuntimeError, match='transaction failure'):
        with store.connect() as db:
            db.execute('INSERT INTO model_tasks VALUES (?,?,?)', ('task', 1., '{}'))
            store.append('s', 'incident', 1., {}, connection=db)
            store.append_many('s', [('frame', 2., {}), ('model_error', 3., {'error': '保留'})], connection=db)
            db.execute('INSERT INTO line_control VALUES (1,?)', ('{"state":"unknown"}',))
            assert db.in_transaction
            raise RuntimeError('transaction failure')
    assert raw_rows(store.path) == {'events': [], 'model_tasks': [], 'line_control': [], 'line_commands': []}
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        db.execute('SELECT 1')
    with store.connect() as db:
        store.append('s', 'incident', 1., {}, connection=db)
        store.append_many('s', [('frame', 2., {})], connection=db)
        assert db.in_transaction
    assert store.count('s') == 2


@pytest.mark.parametrize('deferred', [False, True])
def test_foreign_key_failure_rolls_back_and_closes(tmp_path, deferred):
    store = EvidenceStore(tmp_path / 'workstation.db')
    with store.connect() as db:
        db.execute('CREATE TABLE parent (id INTEGER PRIMARY KEY)')
        db.execute('CREATE TABLE child (parent_id INTEGER REFERENCES parent(id)' +
                   (' DEFERRABLE INITIALLY DEFERRED' if deferred else '') + ')')
    with pytest.raises(sqlite3.IntegrityError):
        with store.connect() as db:
            store.append('s', 'incident', 1., {}, connection=db)
            db.execute('INSERT INTO child VALUES (10)')
    assert store.count('s') == 0
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        db.execute('SELECT 1')


@pytest.mark.parametrize('commands', [False, True])
def test_unversioned_adoption_preserves_records_and_backfills_once(tmp_path, commands):
    path = tmp_path / 'legacy.db'
    before = legacy_database(path, commands=commands)
    store = EvidenceStore(path)
    assert version(path) == sqlite_store.SCHEMA_VERSION
    after = raw_rows(path)
    for table, rows in before.items():
        assert after[table] == rows
    if not commands:
        history = {row[0]: row for row in after['line_commands']}
        assert history['ack'][4] == 'succeeded'
        assert json.loads(history['ack'][5])['acknowledged']
        assert history['lost'][4] == 'unknown' and history['lost'][6] == '超时未知'
        assert json.loads(history['lost'][7])['actor'] == 'human'
        assert history['no-feedback'][4:] == ('unknown', None, '历史命令反馈未确认', None)
    assert ModelTasks(path).get('task')['status'] == 'failed'
    EvidenceStore(path)
    assert raw_rows(path) == after
    with store.connect() as db:
        indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {'events_session', 'events_nonframe', 'events_kind', 'events_incident', 'line_command_time'} <= indexes


def test_event_only_snapshot_and_task_first_initialization(tmp_path):
    path = tmp_path / 'events-only.db'
    legacy_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('DROP TABLE model_tasks')
        db.execute('DROP TABLE line_control')
    original = raw_rows(path)['events']
    tasks = ModelTasks(path)
    assert tasks.snapshot() == []
    assert raw_rows(path)['events'] == original
    assert len(raw_rows(path)['line_commands']) == 3
    # New databases also work when model maintenance is the first owner.
    tasks = ModelTasks(tmp_path / 'tasks-first.db')
    task = tasks.begin('check', 'fixture')
    assert EvidenceStore(tasks.database).count('s') == 0
    assert tasks.get(task)['status'] == 'running'


@pytest.mark.parametrize('schema', [sqlite_store.SCHEMA_VERSION + 1, 2147483647, -1])
def test_unknown_versions_rejected_before_any_persistent_change(tmp_path, schema):
    path = tmp_path / 'future.db'
    legacy_database(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute(f'PRAGMA user_version={schema}')
    original = path.read_bytes()
    for open_store in (EvidenceStore, ModelTasks):
        with pytest.raises(sqlite_store.SQLiteSchemaError, match='拒绝打开'):
            open_store(path)
        assert path.read_bytes() == original
    for readonly in (False, True):
        with pytest.raises(sqlite_store.SQLiteSchemaError):
            with sqlite_store.connect(path, readonly=readonly):
                pytest.fail('unsupported schema was opened')
    with pytest.raises(sqlite_store.SQLiteSchemaError):
        restore_evidence(path, tmp_path / 'not-published.db')
    assert not (tmp_path / 'not-published.db').exists()
    assert path.read_bytes() == original
    assert not path.with_name(path.name + '-wal').exists()
    assert not path.with_name(path.name + '-shm').exists()


def test_existing_owner_cannot_use_or_backup_newer_schema(tmp_path):
    store = EvidenceStore(tmp_path / 'workstation.db')
    with store.connect() as db:
        db.execute('PRAGMA user_version=999')
    original = store.path.read_bytes()
    for operation in (lambda: store.append('s', 'frame', 1., {}),
                      lambda: LineControl(store, 's'),
                      lambda: store.backup(tmp_path / 'backup.sqlite')):
        with pytest.raises(sqlite_store.SQLiteSchemaError):
            operation()
        assert store.path.read_bytes() == original
    assert not (tmp_path / 'backup.sqlite').exists()


def test_configuration_failure_still_closes_connection(tmp_path, monkeypatch):
    path = tmp_path / 'future.db'
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA user_version=999')
    opened = []
    original = sqlite3.connect
    def tracking(*args, **kwargs):
        db = original(*args, **kwargs)
        opened.append(db)
        return db
    monkeypatch.setattr(sqlite_store.sqlite3, 'connect', tracking)
    with pytest.raises(sqlite_store.SQLiteSchemaError):
        with sqlite_store.connect(path):
            pytest.fail('version guard was skipped')
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        opened[0].execute('SELECT 1')


@pytest.mark.parametrize('step', [0, 1])
def test_failed_migration_rolls_back_ddl_rows_and_version_then_retries(tmp_path, monkeypatch, step):
    path = tmp_path / 'legacy.db'
    before = legacy_database(path)
    migrations = sqlite_store.MIGRATIONS
    def fail(db):
        migrations[step](db)
        db.execute('CREATE TABLE half_migrated (id INTEGER)')
        db.execute("UPDATE events SET payload='{}' WHERE id=1")
        raise RuntimeError('injected migration failure')
    changed = list(migrations)
    changed[step] = fail
    monkeypatch.setattr(sqlite_store, 'MIGRATIONS', tuple(changed))
    with pytest.raises(RuntimeError, match='injected migration failure'):
        EvidenceStore(path)
    assert version(path) == step  # Earlier committed steps remain valid.
    assert raw_rows(path) == before
    with closing(sqlite3.connect(path)) as db:
        names = {r[0] for r in db.execute('SELECT name FROM sqlite_master')}
        assert 'half_migrated' not in names and 'line_commands' not in names
        assert 'line_command_time' not in names
        if step == 0:
            assert 'events_incident' not in names
        assert db.execute('PRAGMA journal_mode').fetchone() == ('delete',)
    monkeypatch.setattr(sqlite_store, 'MIGRATIONS', migrations)
    EvidenceStore(path)
    assert version(path) == sqlite_store.SCHEMA_VERSION
    assert raw_rows(path)['events'] == before['events']


def test_bad_historical_backfill_is_rejected_atomically(tmp_path):
    path = tmp_path / 'legacy.db'
    legacy_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE events SET payload='{}' WHERE kind='line_command' AND id=4")
    before = raw_rows(path)
    with pytest.raises(KeyError):
        EvidenceStore(path)
    assert version(path) == 1 and raw_rows(path) == before


def test_malformed_supported_schema_is_not_silently_stamped_current(tmp_path):
    path = tmp_path / 'invalid.db'
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, payload TEXT)')
    with pytest.raises(sqlite3.DatabaseError):
        EvidenceStore(path)
    assert version(path) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('events',)]


def test_concurrent_initializers_do_not_repeat_backfill(tmp_path):
    path = tmp_path / 'legacy.db'
    before = legacy_database(path)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: EvidenceStore(path), range(4)))
    assert raw_rows(path)['events'] == before['events']
    assert len(raw_rows(path)['line_commands']) == 3


def test_readonly_validation_preserves_legacy_bytes_and_configuration(tmp_path):
    path = tmp_path / 'legacy.db'
    legacy_database(path)
    original = path.read_bytes()
    with sqlite_store.connect(path, readonly=True) as db:
        assert db.execute('PRAGMA journal_mode').fetchone() == ('delete',)
        assert db.execute('PRAGMA user_version').fetchone() == (0,)
        assert db.execute('PRAGMA foreign_keys').fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            db.execute("DELETE FROM events")
    assert path.read_bytes() == original
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        db.execute('SELECT 1')


def test_live_wal_snapshot_and_restore_preserve_all_business_tables(tmp_path):
    path = tmp_path / 'legacy.db'
    legacy_database(path, commands=True)
    store = EvidenceStore(path)
    with store.connect() as live:
        live.execute('PRAGMA wal_autocheckpoint=0')
        store.append('s', 'incident', 100., {'frozen': '图像'}, connection=live)
        live.commit()
        committed = raw_rows(path)
        live.execute("INSERT INTO events(session,kind,created,payload) VALUES ('s','uncommitted',101,'{}')")
        snapshot = tmp_path / 'snapshot.sqlite'
        store.backup(snapshot)
        assert raw_rows(snapshot) == committed
        live.rollback()
    original = snapshot.read_bytes()
    destination = tmp_path / 'restored.db'
    restore_evidence(snapshot, destination)
    assert version(snapshot) == version(destination) == sqlite_store.SCHEMA_VERSION
    assert raw_rows(destination) == committed
    assert snapshot.read_bytes() == original
    assert not destination.with_name(destination.name + '-wal').exists()


def test_legacy_restore_cli_upgrades_only_destination(tmp_path):
    source = tmp_path / 'legacy.sqlite'
    original_rows = legacy_database(source)
    original = source.read_bytes()
    destination = tmp_path / 'restored.db'
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts/restore_evidence.py'),
               '--source', str(source), '--destination', str(destination)]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)['source_preserved']
    assert source.read_bytes() == original and version(source) == 0
    assert version(destination) == sqlite_store.SCHEMA_VERSION
    assert all(raw_rows(destination)[table] == rows for table, rows in original_rows.items())
    assert len(raw_rows(destination)['line_commands']) == 3


def test_restore_migration_failure_never_publishes_partial_target(tmp_path, monkeypatch):
    source = tmp_path / 'legacy.sqlite'
    legacy_database(source)
    original = source.read_bytes()
    def fail(db):
        db.execute('CREATE TABLE partial (id INTEGER)')
        raise RuntimeError('copy migration failed')
    monkeypatch.setattr(sqlite_store, 'MIGRATIONS', (sqlite_store.MIGRATIONS[0], fail))
    destination = tmp_path / 'restored.db'
    with pytest.raises(RuntimeError, match='copy migration failed'):
        restore_evidence(source, destination)
    assert source.read_bytes() == original
    assert not list(tmp_path.glob('restored.db*'))


def workspace_zip(source, target):
    data = source.read_bytes()
    manifest = {'schema_version': 1, 'database': source.name, 'excluded': [],
                'files': {source.name: {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}}}
    with ZipFile(target, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        archive.writestr('workspace/' + source.name, data)


@pytest.mark.parametrize('future', [False, True])
def test_workspace_restore_upgrades_legacy_copy_or_rejects_future(tmp_path, future):
    source = tmp_path / 'legacy.db'
    rows = legacy_database(source)
    if future:
        with closing(sqlite3.connect(source)) as db:
            db.execute('PRAGMA user_version=999')
    target = tmp_path / 'workspace.zip'
    workspace_zip(source, target)
    original = target.read_bytes()
    destination = tmp_path / 'new-workspace'
    if future:
        with pytest.raises(sqlite_store.SQLiteSchemaError):
            restore_workspace(target, destination)
        assert not destination.exists()
    else:
        result = restore_workspace(target, destination)
        assert version(result['database']) == sqlite_store.SCHEMA_VERSION
        assert all(raw_rows(result['database'])[table] == record for table, record in rows.items())
        assert len(raw_rows(result['database'])['line_commands']) == 3
        assert result['automatic_model_actions_disabled']
    assert target.read_bytes() == original


def test_archive_and_workspace_snapshot_retain_command_feedback_and_confirmation(tmp_path):
    source = tmp_path / 'source' / 'workstation.db'
    source.parent.mkdir()
    legacy_database(source, commands=True)
    store = EvidenceStore(source)
    original = raw_rows(source)
    preview = retention_preview(store, 'current', 100., 0)
    result = archive_sessions(store, preview)
    archived = Path(result['archive'])
    before = archived.read_bytes()
    assert raw_rows(archived)['events'] == original['events']
    assert raw_rows(archived)['line_commands'] == original['line_commands']
    restore_evidence(archived, tmp_path / 'archive-restored.db')
    assert raw_rows(tmp_path / 'archive-restored.db')['line_commands'] == original['line_commands']
    assert archived.read_bytes() == before
    assert store.count('old') == 0
    assert raw_rows(source)['model_tasks'] == original['model_tasks']
    assert raw_rows(source)['line_commands'] == original['line_commands']
    bundle = tmp_path / 'workspace.zip'
    backup_workspace(store, bundle)
    result = restore_workspace(bundle, tmp_path / 'workspace-restored')
    assert raw_rows(result['database']) == raw_rows(source)
    restored_archive = tmp_path / 'workspace-restored' / 'archives' / archived.name
    assert restored_archive.read_bytes() == before
