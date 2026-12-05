"""Workstation SQLite connections and additive, versioned schema migrations.

Connections belong to one context and one thread. Snapshot sources are read-only;
only unpublished copy targets may opt out of WAL while SQLite replaces pages.
Schema versions describe database tables, not event/JSON export schema versions.
"""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from src.query_projections import PROJECTION_TABLE_COLUMNS, migrate_query_projections

TIMEOUT_SECONDS = 10
SCHEMA_VERSION = 6

REGIME_TABLE_COLUMNS = {
    'regimes': ('id', 'created', 'created_by'),
    'regime_versions': (
        'version_id', 'regime_id', 'created',
        'manifest_json', 'manifest_sha256', 'bundle_sha256',
    ),
    'workstation_preferences': ('key', 'schema_version', 'payload'),
}

FORECAST_TABLE_COLUMNS = {
    'forecast_backtest_jobs': (
        'id', 'created', 'updated', 'status',
        'spec_json', 'report_id', 'error',
    ),
}

FAULT_CASE_TABLE_COLUMNS = {
    'fault_cases': (
        'case_id',
        'created',
        'session',
        'incident_id',
        'assessment_id',
        'active',
        'origin',
        'drift_type',
        'outcome',
        'product_verdict',
        'drift_verdict',
        'disposition_action',
        'recovery_status',
        'fingerprint_json',
        'summary_json',
        'published_by',
    ),
}


class SQLiteSchemaError(sqlite3.DatabaseError):
    """The database cannot safely be used by this workstation version."""


def schema_version(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if not 0 <= version <= SCHEMA_VERSION:
        raise SQLiteSchemaError(
            f'不支持的 SQLite Schema 版本 {version}；当前代码最高支持 {SCHEMA_VERSION}，拒绝打开')
    return version


@contextmanager
def connect(database, *, readonly=False, wal=True):
    """Open a fresh thread-bound connection; commit/rollback and always close.

    The version guard precedes persistent PRAGMAs, including for an existing
    store object whose file was subsequently replaced by a newer database.
    Callers supplying an external transaction to append retain its ownership.
    """
    path = Path(database).resolve()
    db = sqlite3.connect(path.as_uri() + '?mode=ro' if readonly else path,
                         uri=readonly, timeout=TIMEOUT_SECONDS)
    try:
        db.execute(f'PRAGMA busy_timeout={TIMEOUT_SECONDS * 1000}')
        db.execute('PRAGMA foreign_keys=ON')
        schema_version(db)
        if readonly:
            db.execute('PRAGMA query_only=ON')
        elif wal:
            if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                raise SQLiteSchemaError('工作站文件数据库无法启用 WAL')
        with db:
            yield db
    finally:
        db.close()


def _base_schema(db):
    # Do not use executescript: it implicitly commits an enclosing transaction.
    db.execute('CREATE TABLE IF NOT EXISTS events ('
               'id INTEGER PRIMARY KEY, session TEXT NOT NULL, '
               'kind TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS events_session ON events(session,id)')
    db.execute("CREATE INDEX IF NOT EXISTS events_nonframe ON events(session,id) WHERE kind != 'frame'")
    db.execute('CREATE INDEX IF NOT EXISTS events_kind ON events(session,kind,id)')
    db.execute("CREATE INDEX IF NOT EXISTS events_incident ON events(session,kind,json_extract(payload,'$.incident_id'),id) WHERE json_valid(payload)")
    db.execute('CREATE TABLE IF NOT EXISTS model_tasks (id TEXT PRIMARY KEY, created REAL NOT NULL, record TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS line_control (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')


def _command_history(db):
    existed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_commands'").fetchone()
    db.execute('CREATE TABLE IF NOT EXISTS line_commands (id TEXT PRIMARY KEY, created REAL NOT NULL, '
               'session TEXT NOT NULL, command TEXT NOT NULL, result TEXT NOT NULL, feedback TEXT, '
               'error TEXT NOT NULL, confirmation TEXT)')
    db.execute('CREATE INDEX IF NOT EXISTS line_command_time ON line_commands(created,id)')
    # An existing command table is authoritative, including unknown outcomes and
    # human confirmations. Only pre-table databases replay the historical journal.
    if existed:
        return
    for session, kind, created, raw in db.execute(
            "SELECT session,kind,created,payload FROM events WHERE kind IN "
            "('line_command','line_feedback','line_control_error','line_confirmation') ORDER BY id"):
        payload = json.loads(raw)
        if kind == 'line_command':
            db.execute('INSERT OR IGNORE INTO line_commands(id,created,session,command,result,error) VALUES(?,?,?,?,?,?)',
                       (payload['id'], created, session, raw, 'unknown', '历史命令反馈未确认'))
        elif kind == 'line_confirmation':
            db.execute('UPDATE line_commands SET confirmation=? WHERE id=?', (raw, payload['command_id']))
        else:
            db.execute('UPDATE line_commands SET result=?,feedback=?,error=? WHERE id=?',
                       ('succeeded' if kind == 'line_feedback' else 'unknown',
                        json.dumps(payload.get('feedback')), payload.get('error', ''), payload['command_id']))


def _regimes_and_preferences(db):
    db.execute(
        'CREATE TABLE IF NOT EXISTS regimes ('
        'id TEXT PRIMARY KEY, '
        'created REAL NOT NULL, '
        'created_by TEXT NOT NULL)'
    )
    db.execute(
        'CREATE TABLE IF NOT EXISTS regime_versions ('
        'version_id TEXT PRIMARY KEY, '
        'regime_id TEXT NOT NULL REFERENCES regimes(id) ON DELETE RESTRICT, '
        'created REAL NOT NULL, '
        'manifest_json TEXT NOT NULL, '
        'manifest_sha256 TEXT NOT NULL, '
        'bundle_sha256 TEXT NOT NULL)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS regime_versions_by_regime '
        'ON regime_versions(regime_id, created DESC, version_id)'
    )
    db.execute(
        'CREATE TABLE IF NOT EXISTS workstation_preferences ('
        'key TEXT PRIMARY KEY, '
        'schema_version INTEGER NOT NULL, '
        'payload TEXT NOT NULL)'
    )


def _forecast_backtest_jobs(db):
    db.execute(
        'CREATE TABLE IF NOT EXISTS forecast_backtest_jobs ('
        'id TEXT PRIMARY KEY, '
        'created REAL NOT NULL, '
        'updated REAL NOT NULL, '
        'status TEXT NOT NULL, '
        'spec_json TEXT NOT NULL, '
        'report_id TEXT, '
        'error TEXT NOT NULL)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS forecast_backtest_jobs_created '
        'ON forecast_backtest_jobs(created DESC, id)'
    )


def _fault_cases(db):
    db.execute(
        'CREATE TABLE IF NOT EXISTS fault_cases ('
        'case_id TEXT PRIMARY KEY, '
        'created REAL NOT NULL, '
        'session TEXT NOT NULL, '
        'incident_id INTEGER NOT NULL, '
        'assessment_id INTEGER NOT NULL, '
        'active INTEGER NOT NULL DEFAULT 1, '
        'origin TEXT NOT NULL, '
        'drift_type TEXT NOT NULL, '
        'outcome TEXT NOT NULL, '
        'product_verdict TEXT NOT NULL, '
        'drift_verdict TEXT NOT NULL, '
        'disposition_action TEXT NOT NULL, '
        'recovery_status TEXT NOT NULL, '
        'fingerprint_json TEXT NOT NULL, '
        'summary_json TEXT NOT NULL, '
        'published_by TEXT NOT NULL, '
        'UNIQUE(session, incident_id, assessment_id))'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS fault_cases_created '
        'ON fault_cases(created DESC, case_id)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS fault_cases_origin '
        'ON fault_cases(origin, created DESC, case_id)'
    )
    db.execute(
        'CREATE INDEX IF NOT EXISTS fault_cases_incident '
        'ON fault_cases(session, incident_id, created DESC)'
    )


MIGRATIONS = (
    _base_schema,
    _command_history,
    migrate_query_projections,
    _regimes_and_preferences,
    _forecast_backtest_jobs,
    _fault_cases,
)
TABLE_COLUMNS = {
    'events': ('id', 'session', 'kind', 'created', 'payload'),
    'model_tasks': ('id', 'created', 'record'),
    'line_control': ('id', 'payload'),
    'line_commands': ('id', 'created', 'session', 'command', 'result', 'feedback', 'error', 'confirmation'),
    **PROJECTION_TABLE_COLUMNS,
    **REGIME_TABLE_COLUMNS,
    **FORECAST_TABLE_COLUMNS,
    **FAULT_CASE_TABLE_COLUMNS,
}


def _validate_schema(db, version):
    for table, columns in TABLE_COLUMNS.items():
        if table == 'line_commands' and version < 2:
            continue
        if table in PROJECTION_TABLE_COLUMNS and version < 3:
            continue
        if table in REGIME_TABLE_COLUMNS and version < 4:
            continue
        if table in FORECAST_TABLE_COLUMNS and version < 5:
            continue
        if table in FAULT_CASE_TABLE_COLUMNS and version < 6:
            continue
        actual = tuple(row[1] for row in db.execute(f'PRAGMA table_info({table})'))
        if actual != columns:
            raise SQLiteSchemaError(f'SQLite Schema {version} 的 {table} 表结构不受支持')


def initialize_database(database):
    """Adopt unversioned supported tables without rewriting business records.

    Each numbered step locks before rechecking the version and atomically commits
    DDL, derived backfill and user_version. A failed step remains retryable.
    Historical event payload rewrites require explicit offline copies.
    """
    path = Path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path, wal=False) as db:
        for version, migrate in enumerate(MIGRATIONS, 1):
            db.execute('BEGIN IMMEDIATE')
            try:
                if schema_version(db) < version:
                    migrate(db)
                    _validate_schema(db, version)
                    db.execute(f'PRAGMA user_version={version}')
                db.commit()
            except BaseException:
                db.rollback()
                raise
        _validate_schema(db, SCHEMA_VERSION)
        if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
            raise SQLiteSchemaError('工作站文件数据库无法启用 WAL')
