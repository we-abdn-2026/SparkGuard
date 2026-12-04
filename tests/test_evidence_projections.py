"""Rebuildable SQLite query projections, schema v3 migration and query plans (Slice 18)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import inspect
import json
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from src import query_projections, sqlite_store, storage, workspace
from src.api.app import create_app
from src.api.history import HistoryQueries, capture_history
from src.api.routers import vision as vision_router
from src.query_projections import PROJECTION_INDEXES, PROJECTION_TABLE_COLUMNS
from src.storage import EvidenceStore
from src.workspace import archive_sessions, retention_preview


def _projection_dump(path: Path) -> dict[str, list[tuple]]:
    order_col = {
        'session_projection': 'session',
        'event_projection': 'event_id',
        'incident_projection': 'incident_id',
        'attachment_references': 'event_id, slot',
    }
    with closing(sqlite3.connect(path)) as db:
        return {
            table: db.execute(f'SELECT * FROM {table} ORDER BY {order_col[table]}').fetchall()
            for table in PROJECTION_TABLE_COLUMNS
        }


def _v2_database_with_edge_payloads(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path)) as db, db:
        sqlite_store._base_schema(db)
        sqlite_store._command_history(db)
        db.execute('PRAGMA user_version=2')
        rows = [
            ('s1', 'unknown_future_event', 1.0, '{ "opaque" : [1, "原文保留"] }'),
            ('s1', 'frame', 2.0, '{corrupted_json'),
            ('s1', 'incident', 3.0, '["not-a-dict"]'),
            ('s1', 'incident', 4.0, '{"frame": 7}'),
            ('s1', 'incident_assessment', 5.0, '{"incident_id": 4, "outcome": "insufficient_evidence", "note": "初评"}'),
            ('s1', 'incident_assessment', 6.0, '{"incident_id": 99999, "outcome": "false_alarm", "note": "悬空评估"}'),
            (
                's2',
                'incident',
                10.0,
                json.dumps(
                    {
                        'frame': 12,
                        'source': 'synthetic',
                        'injected': True,
                        'baseline_generation': 2,
                        'trigger': 'rule_transition',
                        'rule_report': {'drift_type': 'optical'},
                        'images': {
                            'current': {
                                'storage': 'sha256',
                                'version': 1,
                                'sha256': 'a' * 64,
                                'bytes': 512,
                                'media_type': 'image/png',
                            },
                            'baseline': 'inline_b64_fixture',
                            'previous': None,
                        },
                    },
                    ensure_ascii=False,
                ),
            ),
            ('s2', 'incident_recovered', 11.0, '{"incident_id": 7, "frame": 18, "reason": "returned_within_thresholds"}'),
        ]
        for idx, (session, kind, created, payload) in enumerate(rows, 1):
            db.execute('INSERT INTO events VALUES (?,?,?,?,?)', (idx, session, kind, created, payload))
        return db.execute('SELECT * FROM events ORDER BY id').fetchall()


def test_v2_to_v3_migration_preserves_events_tolerates_opaque_corrupt_and_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / 'legacy_v2.db'
    before_events = _v2_database_with_edge_payloads(path)

    original_migrations = sqlite_store.MIGRATIONS

    def fail_v3(db):
        original_migrations[2](db)
        db.execute("UPDATE events SET payload='{}' WHERE id=1")
        raise RuntimeError('injected v3 failure')

    monkeypatch.setattr(sqlite_store, 'MIGRATIONS', (*original_migrations[:2], fail_v3))
    with pytest.raises(RuntimeError, match='injected v3 failure'):
        EvidenceStore(path)

    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
        assert db.execute('SELECT * FROM events ORDER BY id').fetchall() == before_events
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (tables & set(PROJECTION_TABLE_COLUMNS))

    monkeypatch.setattr(sqlite_store, 'MIGRATIONS', original_migrations)
    with ThreadPoolExecutor(max_workers=4) as pool:
        stores = list(pool.map(lambda _: EvidenceStore(path), range(4)))
    store = stores[0]

    with store.connect() as db:
        assert db.execute('PRAGMA user_version').fetchone() == (sqlite_store.SCHEMA_VERSION,)
        assert db.execute('SELECT * FROM events ORDER BY id').fetchall() == before_events
        indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert set(PROJECTION_INDEXES) <= indexes
        statuses = dict(db.execute('SELECT event_id, parse_status FROM event_projection ORDER BY event_id').fetchall())

    assert statuses == {
        1: 'opaque',
        2: 'invalid',
        3: 'invalid',
        4: 'partial',
        5: 'ok',
        6: 'ok',
        7: 'ok',
        8: 'ok',
    }
    # Even non-object/corrupt/unknown events count toward session_projection totals.
    sessions = {row['session']: row for row in store.sessions()}
    assert sessions['s1']['count'] == 6
    assert sessions['s2']['count'] == 2

    # Out-of-range >64-bit JSON integers degrade to partial NULL instead of raising OverflowError.
    huge_id = store.append('s1', 'incident', 100.0, {
        'frame': 2**100,
        'incident_id': -(2**100),
        'baseline_generation': 2**80,
        'injected': 2**90,
        'source': 'synthetic',
        'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'optical'},
    })
    store.rebuild_projections()
    with store.connect() as db:
        proj_row = db.execute(
            'SELECT frame, baseline_generation, injected FROM incident_projection WHERE incident_id=?',
            (huge_id,),
        ).fetchone()
        status_row = db.execute(
            'SELECT parse_status FROM event_projection WHERE event_id=?',
            (huge_id,),
        ).fetchone()
    assert proj_row == (None, None, None)
    assert status_row == ('partial',)


def test_production_and_lab_databases_both_initialize_v3_projections(tmp_path):
    with TestClient(create_app(tmp_path / 'dual.db', serve_frontend=False)) as client:
        prod_store = client.app.state.station.monitor.store
        lab_store = client.app.state.lab.monitor.store
        assert prod_store.path != lab_store.path
        for current in (prod_store, lab_store):
            with current.connect() as db:
                assert db.execute('PRAGMA user_version').fetchone() == (sqlite_store.SCHEMA_VERSION,)
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                assert set(PROJECTION_TABLE_COLUMNS) <= tables


def test_incremental_append_matches_batched_rebuild_and_rolls_back_atomically(tmp_path, monkeypatch):
    store = EvidenceStore(tmp_path / 'incremental.db')
    drift_cases = ['none', 'optical', 'illumination', 'mechanical', 'product', 'custom_unmapped']
    incident_ids = []
    for idx, drift in enumerate(drift_cases, 1):
        inc_id = store.append(
            'alpha',
            'incident',
            float(idx * 10),
            {
                'frame': idx,
                'source': 'synthetic',
                'injected': bool(idx % 2),
                'baseline_generation': 1 if idx <= 3 else 2,
                'trigger': 'operator_bookmark' if idx == 1 else 'rule_transition',
                'rule_report': {'drift_type': drift},
                'inspection_source': {'producer': {'version': 'm' * 64}},
                'detection': {'metadata': {'producer': {'version': 'm' * 64 if idx == 1 else 'n' * 64}}},
            },
        )
        incident_ids.append(inc_id)
    store.append('alpha', 'frame', 65.0, {'frame': 7, 'note': '中文字符长度核验'})
    store.append('alpha', 'incident_updated', 66.0, {'incident_id': incident_ids[1], 'frame': 42})
    store.append('alpha', 'incident_assessment', 67.0, {'incident_id': incident_ids[1], 'outcome': 'false_alarm', 'note': '第一次'})
    store.append('alpha', 'incident_assessment', 68.0, {'incident_id': incident_ids[1], 'outcome': 'confirmed_change', 'note': '最新判定'})
    store.append('alpha', 'incident_closed', 69.0, {'incident_id': incident_ids[2], 'frame': 50, 'reason': 'baseline_reset'})
    store.append('alpha', 'incident_recovered', 70.0, {'incident_id': incident_ids[2], 'frame': 55, 'reason': 'returned_within_thresholds'})
    store.append('beta', 'incident', 80.0, {
        'frame': 1, 'source': 'camera', 'injected': False,
        'baseline_generation': 1, 'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'illumination'},
    })

    incremental_state = _projection_dump(store.path)
    counts = store.rebuild_projections(batch_size=3)
    assert counts == {'sessions': 2, 'events': 13, 'incidents': 7, 'attachment_references': 0}
    assert _projection_dump(store.path) == incremental_state
    # Second rebuild is strictly idempotent.
    store.rebuild_projections(batch_size=2)
    assert _projection_dump(store.path) == incremental_state

    # Projection failure during append_many must roll back the events insert too.
    before_events = store.all_events('beta')
    before_dump = _projection_dump(store.path)

    def boom(*args, **kwargs):
        raise RuntimeError('projection write failed')

    monkeypatch.setattr(storage, 'project_appended_event', boom)
    with pytest.raises(RuntimeError, match='projection write failed'):
        store.append('beta', 'incident', 99.0, {'frame': 9})
    assert store.all_events('beta') == before_events
    assert _projection_dump(store.path) == before_dump

    with store.connect() as db:
        db.execute("INSERT INTO model_tasks VALUES ('t1', 1.0, '{}')")
        with pytest.raises(RuntimeError, match='projection write failed'):
            store.append('beta', 'frame', 100.0, {'frame': 10}, connection=db)
        assert db.in_transaction
        assert db.execute("SELECT COUNT(*) FROM events WHERE session='beta'").fetchone() == (1,)
        db.rollback()


def test_queries_search_escaping_lifecycle_removal_preview_and_archive_cleanup(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / 'queries.db', serve_frontend=False)) as client:
        station = client.app.state.station
        store = station.monitor.store
        session = 'query-session'

        specs = [
            ('none', '未触发规则', False, 1),
            ('optical', '光学变化', True, 1),
            ('illumination', '光照变化', False, 2),
            ('mechanical', '位置／稳定性变化', True, 2),
            ('product', '检测结果变化', False, 2),
            ('mystery_%_type\\x', '原因待核验', False, 3),
        ]
        ids = []
        model_a = 'a' * 64
        model_b = 'b' * 64
        for idx, (drift, _label, injected, gen) in enumerate(specs, 1):
            ids.append(
                store.append(
                    session,
                    'incident',
                    float(idx),
                    {
                        'frame': idx * 10,
                        'source': 'synthetic',
                        'injected': injected,
                        'baseline_generation': gen,
                        'trigger': 'operator_bookmark' if idx == 1 else 'rule_transition',
                        'rule_report': {'drift_type': drift},
                        # First event hits BOTH producer version paths; must only count once!
                        'inspection_source': {'producer': {'version': model_a if idx in (1, 2) else model_b}},
                        'detection': {'metadata': {'producer': {'version': model_a if idx in (1, 3) else model_b}}},
                    },
                )
            )
        store.append(session, 'incident_updated', 20.0, {'incident_id': ids[1], 'frame': 777})
        store.append(session, 'incident_assessment', 21.0, {'incident_id': ids[0], 'outcome': 'insufficient_evidence', 'note': '待查'})
        store.append(session, 'incident_closed', 22.0, {'incident_id': ids[2], 'frame': 35, 'reason': 'source_changed'})
        store.append(session, 'incident_recovered', 23.0, {'incident_id': ids[3], 'frame': 45, 'reason': 'returned_within_thresholds'})
        last_nonframe = store.append(session, 'model_error', 24.0, {'incident_id': ids[1], 'error': 'timeout'})
        store.append(session, 'frame', 25.0, {'frame': 999, 'unicode': '汉字测试'})

        assert store.revision(session) == last_nonframe
        assert [i['id'] for i in store.incident_page(session, status='done')['items']] == [ids[0]]
        assert [i['id'] for i in store.incident_page(session, status='pending')['items']] == ids[1:][::-1]
        assert [i['id'] for i in store.incident_page(session, frame=20)['items']] == [ids[1]]
        assert [i['id'] for i in store.incident_page(session, frame=777)['items']] == [ids[1]]
        assert [i['id'] for i in store.incident_page(session, baseline_generation=2)['items']] == [ids[4], ids[3], ids[2]]

        for (_drift, label, _inj, _gen), expected_id in zip(specs, ids):
            found = store.incident_page(session, search=label)['items']
            assert [item['id'] for item in found] == [expected_id]

        # Literal %, _ and \ in search must be escaped rather than acting as wildcards.
        assert [i['id'] for i in store.incident_page(session, search='%')['items']] == [ids[5]]
        assert [i['id'] for i in store.incident_page(session, search='_type\\x')['items']] == [ids[5]]
        assert [i['id'] for i in store.incident_page(session, search=str(ids[3]))['items']] == [ids[3]]

        # retention_preview payload_bytes matches SQLite SUM(LENGTH(payload)) character semantics.
        with store.connect() as db:
            expected_chars = db.execute('SELECT SUM(LENGTH(payload)) FROM events WHERE session=?', (session,)).fetchone()[0]
        preview = retention_preview(store, station.monitor.session, before=1000.0, keep_latest=0)
        target_summary = next(item for item in preview['sessions'] if item['session'] == session)
        assert target_summary['payload_bytes'] == expected_chars

        # HistoryQueries.incidents() resolves terminal lifecycle from incident_projection without per-row all_events calls.
        queries = HistoryQueries(capture_history(station))
        monkeypatch.setattr(
            store,
            'all_events',
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError('incidents() must not call per-row all_events')),
        )
        listed = {item['id']: item for item in queries.incidents(session)}
        assert listed[ids[0]]['lifecycle'] == {'state': 'bookmark'}
        assert listed[ids[2]]['lifecycle']['state'] == 'closed'
        assert listed[ids[3]]['lifecycle']['state'] == 'recovered'
        assert listed[ids[4]]['lifecycle'] == {'state': 'unresolved'}
        monkeypatch.undo()

        # vision removal-preview deduplicates events matching both inspection_version and detection_version.
        monkeypatch.setattr(
            station.vision_catalog,
            'removal_preview',
            lambda mid: {'id': mid, 'token': '0' * 64},
        )
        preview_a = client.get(f'/api/vision/models/{model_a}/removal-preview').json()
        assert preview_a['historical_events'] == 3  # ids[0], ids[1], ids[2] — ids[0] counted once!

        # Archiving session populates projections in archive DB and cleans all active projection rows.
        result = archive_sessions(store, preview)
        archived_store = EvidenceStore(Path(result['archive']))
        assert len(archived_store.incident_page(session)['items']) == 6
        assert archived_store.revision(session) == last_nonframe
        with store.connect() as db:
            for table in ('events', *PROJECTION_TABLE_COLUMNS):
                if table == 'attachment_references':
                    continue
                remaining = db.execute(f'SELECT COUNT(*) FROM {table} WHERE session=?', (session,)).fetchone()[0]
                assert remaining == 0


def test_high_frequency_sql_paths_eliminate_json_extract_and_use_projection_indexes(tmp_path):
    for module in (storage, workspace, vision_router, query_projections):
        source = inspect.getsource(module)
        assert 'json_extract' not in source
        assert '未触发规则' not in source or module is query_projections

    store = EvidenceStore(tmp_path / 'plan.db')
    with store.connect() as db:
        plans = {
            'sessions': db.execute(
                'EXPLAIN QUERY PLAN SELECT session, started, last_event, event_count '
                'FROM session_projection ORDER BY last_event DESC, session LIMIT 30 OFFSET 0'
            ).fetchall(),
            'incident_page': db.execute(
                'EXPLAIN QUERY PLAN SELECT incident_id FROM incident_projection '
                'WHERE session=? AND latest_assessment_id IS NULL ORDER BY incident_id DESC LIMIT 51',
                ('s',),
            ).fetchall(),
            'pending': db.execute(
                'EXPLAIN QUERY PLAN SELECT incident_id FROM incident_projection '
                'WHERE latest_assessment_id IS NULL AND incident_id < ? ORDER BY incident_id DESC LIMIT 21',
                (9999,),
            ).fetchall(),
            'related': db.execute(
                'EXPLAIN QUERY PLAN SELECT e.id, e.payload FROM event_projection p '
                'JOIN events e ON e.id = p.event_id '
                'WHERE p.session=? AND p.kind=? AND p.incident_id=? ORDER BY p.event_id',
                ('s', 'incident_assessment', 1),
            ).fetchall(),
            'vision_versions': db.execute(
                'EXPLAIN QUERY PLAN SELECT COUNT(*) FROM ('
                'SELECT event_id FROM event_projection WHERE inspection_version=? '
                'UNION SELECT event_id FROM event_projection WHERE detection_version=?)',
                ('a' * 64, 'a' * 64),
            ).fetchall(),
        }
    rendered = {name: ' | '.join(str(row) for row in rows) for name, rows in plans.items()}
    assert 'session_projection_recent' in rendered['sessions']
    assert 'incident_projection_session_pending' in rendered['incident_page']
    assert 'incident_projection_pending' in rendered['pending']
    assert 'event_projection_related' in rendered['related']
    assert 'SCAN events' not in ' '.join(rendered.values())
    assert 'event_projection_inspection_version' in rendered['vision_versions']
    assert 'event_projection_detection_version' in rendered['vision_versions']
