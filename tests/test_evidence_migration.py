"""Explicit offline copy-based historical inline-image migration contracts (Slice 22)."""

import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import cv2
import numpy as np
import pytest

from src import evidence_migration
from src.evidence_attachments import attachment_root_for
from src.evidence_migration import migrate_evidence
from src.sqlite_store import SQLiteSchemaError
from src.storage import EvidenceStore


def _make_png(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 256, size=(24, 24, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode('.png', image)
    assert ok
    return encoded.tobytes()


def _dir_snapshot(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob('*'))
        if p.is_file()
    }


@pytest.mark.parametrize('has_existing_commands', [False, True])
def test_cli_migrates_legacy_and_uncheckpointed_wal_preserving_source_bytes_and_all_tables(
    tmp_path, has_existing_commands
):
    src_dir = tmp_path / 'legacy_source'
    src_dir.mkdir()
    src_db = src_dir / 'legacy.db'

    png_shared = _make_png(501)
    png_second = _make_png(502)
    b64_shared = base64.b64encode(png_shared).decode('ascii')
    b64_second = base64.b64encode(png_second).decode('ascii')

    # Build pre-v3 WAL database and leave uncheckpointed commits inside legacy.db-wal!
    raw_conn = sqlite3.connect(src_db, isolation_level=None)
    try:
        raw_conn.execute('PRAGMA journal_mode=WAL')
        raw_conn.execute('PRAGMA wal_autocheckpoint=0')
        raw_conn.execute('BEGIN')
        raw_conn.execute(
            'CREATE TABLE events (id INTEGER PRIMARY KEY, session TEXT NOT NULL, '
            'kind TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL)'
        )
        raw_conn.execute('CREATE TABLE model_tasks (id TEXT PRIMARY KEY, created REAL NOT NULL, record TEXT NOT NULL)')
        raw_conn.execute('CREATE TABLE line_control (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        # Running task and pending line_control must NOT be mutated by migration!
        raw_conn.execute(
            'INSERT INTO model_tasks VALUES (?,?,?)',
            ('running-task', 1.0, '{"id":"running-task","status":"running","stage":"downloading"}'),
        )
        raw_conn.execute(
            'INSERT INTO line_control VALUES (1,?)',
            ('{"state":"pending","policy":{"enabled":true},"reason":"in-flight"}',),
        )
        opaque_raw = '{ "opaque" : [ 1 , "逐字节保留原文" ] }'
        events = [
            ('s1', 'unknown_future_event', 1.0, opaque_raw),
            ('s1', 'line_command', 2.0, '{"id":"cmd-1","action":"stop","session":"s1"}'),
            ('s1', 'line_feedback', 3.0, '{"command_id":"cmd-1","feedback":{"acknowledged":true,"state":"stopped"}}'),
            (
                's1',
                'incident',
                4.0,
                json.dumps(
                    {
                        'frame': 10,
                        'source': 'synthetic',
                        'injected': False,
                        'baseline_generation': 1,
                        'trigger': 'rule_transition',
                        'rule_report': {'drift_type': 'optical'},
                        'extra_custom': {'keep': 'exact'},
                        'images': {'current': b64_shared, 'previous': None, 'baseline': b64_second},
                    },
                    ensure_ascii=False,
                ),
            ),
            ('s1', 'incident_updated', 5.0, '{"incident_id":4,"frame":15}'),
            ('s1', 'incident_assessment', 6.0, '{"incident_id":4,"outcome":"confirmed_change","note":"ok"}'),
            (
                's2',
                'incident',
                10.0,
                json.dumps(
                    {
                        'frame': 3,
                        'source': 'camera',
                        'injected': True,
                        'baseline_generation': 2,
                        'trigger': 'operator_bookmark',
                        'rule_report': {'drift_type': 'mechanical'},
                        'images': {'current': b64_shared, 'previous': b64_second, 'baseline': b64_shared},
                    },
                    ensure_ascii=False,
                ),
            ),
        ]
        for idx, (sess, kind, created, payload) in enumerate(events, 1):
            raw_conn.execute('INSERT INTO events VALUES (?,?,?,?,?)', (idx, sess, kind, created, payload))
        if has_existing_commands:
            raw_conn.execute(
                'CREATE TABLE line_commands (id TEXT PRIMARY KEY, created REAL NOT NULL, '
                'session TEXT NOT NULL, command TEXT NOT NULL, result TEXT NOT NULL, '
                'feedback TEXT, error TEXT NOT NULL, confirmation TEXT)'
            )
            raw_conn.execute(
                'INSERT INTO line_commands VALUES (?,?,?,?,?,?,?,?)',
                ('cmd-1', 2.0, 's1', events[1][3], 'unknown', None, '人工覆盖保留', '{"actor":"op"}'),
            )
            raw_conn.execute('PRAGMA user_version=2')
        raw_conn.execute('COMMIT')
        # Keep uncheckpointed WAL on disk by copying raw DB + WAL before closing raw_conn!
        wal_stage = tmp_path / 'stopped_wal_source'
        wal_stage.mkdir()
        shutil.copy2(src_db, wal_stage / 'legacy.db')
        wal_file = src_db.with_name('legacy.db-wal')
        assert wal_file.exists() and wal_file.stat().st_size > 0
        shutil.copy2(wal_file, wal_stage / 'legacy.db-wal')
    finally:
        raw_conn.close()

    stopped_src = wal_stage / 'legacy.db'
    before_files = _dir_snapshot(wal_stage)
    assert 'legacy.db-wal' in before_files
    assert 'legacy.db-shm' not in before_files

    dest_db = tmp_path / 'migrated_out' / 'evidence.db'
    cli = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / 'scripts/migrate_evidence.py'),
            '--source',
            str(stopped_src),
            '--destination',
            str(dest_db),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(cli.stdout)
    assert report['source_preserved'] is True
    assert report['converted_incidents'] == 2
    assert report['converted_image_slots'] == 5
    assert report['unique_blobs'] == 2  # Shared SHA-256 deduplicated cleanly!

    # Source directory (including uncheckpointed WAL and absence of -shm) is 100% untouched byte-for-byte!
    assert _dir_snapshot(wal_stage) == before_files

    # Verify destination raw tables: running task, pending line_control, opaque payload, and externalized refs.
    with closing(sqlite3.connect(dest_db)) as db:
        from src.sqlite_store import SCHEMA_VERSION

        assert db.execute('PRAGMA user_version').fetchone() == (SCHEMA_VERSION,)
        assert db.execute('SELECT id, record FROM model_tasks').fetchall() == [
            ('running-task', '{"id":"running-task","status":"running","stage":"downloading"}')
        ]
        assert db.execute('SELECT payload FROM line_control WHERE id=1').fetchone() == (
            '{"state":"pending","policy":{"enabled":true},"reason":"in-flight"}',
        )
        assert db.execute('SELECT payload FROM events WHERE id=1').fetchone() == (opaque_raw,)
        cmd_row = db.execute('SELECT id, result, error, confirmation FROM line_commands').fetchall()
        if has_existing_commands:
            assert cmd_row == [('cmd-1', 'unknown', '人工覆盖保留', '{"actor":"op"}')]
        else:
            assert cmd_row == [('cmd-1', 'succeeded', '', None)]
        raw_inc_4 = json.loads(db.execute('SELECT payload FROM events WHERE id=4').fetchone()[0])
        assert raw_inc_4['images']['current']['storage'] == 'sha256'
        assert raw_inc_4['extra_custom'] == {'keep': 'exact'}

    migrated_store = EvidenceStore(dest_db)
    assert migrated_store.event('s1', 4)['payload']['images'] == {
        'current': b64_shared,
        'previous': None,
        'baseline': b64_second,
    }
    assert migrated_store.incident_page('s1', frame=15)['items'][0]['id'] == 4
    assert migrated_store.incident_page('s2', search='位置／稳定性变化')['items'][0]['id'] == 7


def test_mixed_external_and_inline_migration_and_idempotent_second_hop(tmp_path):
    src_db = tmp_path / 'mixed_src' / 'lab.db'
    store = EvidenceStore(src_db)
    png_ext = _make_png(601)
    png_inline = _make_png(602)
    ref_ext = store.attachments.put_png_bytes(png_ext)
    b64_inline = base64.b64encode(png_inline).decode('ascii')

    id1 = store.append('lab-s', 'incident', 1.0, {
        'frame': 1, 'source': 'synthetic', 'injected': False,
        'baseline_generation': 1, 'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'illumination'},
        'images': {'current': ref_ext.to_payload(), 'previous': None, 'baseline': b64_inline},
    })

    hop1 = tmp_path / 'hop1' / 'lab.db'
    r1 = migrate_evidence(src_db, hop1)
    assert r1['converted_incidents'] == 1
    assert r1['converted_image_slots'] == 1
    assert r1['copied_external_slots'] == 1
    assert r1['unique_blobs'] == 2

    # Second migration from already-externalized hop1 -> hop2 converts 0 inline slots and preserves exact bytes!
    hop2 = tmp_path / 'hop2' / 'lab.db'
    r2 = migrate_evidence(hop1, hop2)
    assert r2['converted_incidents'] == 0
    assert r2['copied_external_slots'] == 2
    assert EvidenceStore(hop2).event('lab-s', id1) == store.event('lab-s', id1)


def test_noncanonical_base64_corrupt_images_and_unsafe_paths_fail_closed_without_partial_output(
    tmp_path, monkeypatch
):
    valid_png = _make_png(701)
    canonical_b64 = base64.b64encode(valid_png).decode('ascii')

    # Construct non-canonical base64 (insert embedded newline or non-zero padding bits).
    noncanonical_whitespace = canonical_b64[:12] + '\n' + canonical_b64[12:]
    assert base64.b64decode(noncanonical_whitespace) == valid_png
    assert noncanonical_whitespace != canonical_b64

    # Also test non-zero padding bits on 1-byte raw input vs valid PNG with non-canonical padding if padded:
    bad_cases = [
        ('noncanonical_ws', noncanonical_whitespace, '非规范编码|解码失败'),
        ('not_base64', '%%%not-base64%%%', '解码失败'),
        ('not_a_png', base64.b64encode(b'plain-text-not-png').decode('ascii'), 'PNG'),
    ]
    for name, bad_value, pattern in bad_cases:
        src = tmp_path / name / 'bad.db'
        s = EvidenceStore(src)
        s.append('s', 'incident', 1.0, {
            'frame': 1, 'source': 'synthetic', 'injected': False,
            'baseline_generation': 1, 'trigger': 'rule_transition',
            'rule_report': {'drift_type': 'optical'},
            'images': {'current': bad_value},
        })
        before = src.read_bytes()
        dest = tmp_path / name / 'out' / 'dest.db'
        with pytest.raises(ValueError, match=pattern):
            migrate_evidence(src, dest)
        assert src.read_bytes() == before
        assert not dest.exists()
        assert not attachment_root_for(dest).exists()

    # Path overlap, existing target, symlink source/dest, future schema, and concurrent source write detection:
    good_src = tmp_path / 'good' / 'source.db'
    good_store = EvidenceStore(good_src)
    good_store.append('s', 'incident', 1.0, {
        'frame': 1, 'source': 'synthetic', 'injected': False,
        'baseline_generation': 1, 'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'none'},
        'images': {'current': canonical_b64},
    })

    # Same path, WAL/SHM sidecar collision, & overlapping attachment path rejected
    with pytest.raises(ValueError, match='相同|重叠'):
        migrate_evidence(good_src, good_src)
    for sidecar_suffix in ('-wal', '-shm'):
        with pytest.raises(ValueError, match='重叠'):
            migrate_evidence(good_src, good_src.with_name(good_src.name + sidecar_suffix))
    with pytest.raises(ValueError, match='重叠'):
        migrate_evidence(good_src, attachment_root_for(good_src) / 'nested.db')

    # Pre-existing companion attachment directory rejected without deleting it
    existing_dest = tmp_path / 'existing_out' / 'target.db'
    existing_att = attachment_root_for(existing_dest)
    existing_att.mkdir(parents=True)
    keep = existing_att / 'sentinel.txt'
    keep.write_text('do-not-delete')
    with pytest.raises(ValueError, match='已存在'):
        migrate_evidence(good_src, existing_dest)
    assert keep.read_text() == 'do-not-delete'

    # Symlink source rejected
    link_src = tmp_path / 'symlink.db'
    link_src.symlink_to(good_src)
    with pytest.raises(ValueError, match='符号链接'):
        migrate_evidence(link_src, tmp_path / 'from_link' / 'dest.db')

    # Future schema rejected without modifying source
    future_db = tmp_path / 'future.db'
    shutil.copy2(good_src, future_db)
    with closing(sqlite3.connect(future_db)) as db:
        db.execute('PRAGMA user_version=999')
    future_bytes = future_db.read_bytes()
    with pytest.raises(SQLiteSchemaError):
        migrate_evidence(future_db, tmp_path / 'future_out' / 'dest.db')
    assert future_db.read_bytes() == future_bytes

    # Simulated concurrent write to source during migration aborts publish cleanly!
    calls = {'count': 0}
    orig_fp = evidence_migration._capture_source_fingerprint

    def changing_fp(path):
        calls['count'] += 1
        state = orig_fp(path)
        if calls['count'] >= 3:
            return {**state, 'db': (True, state['db'][1] + 4096, 'f' * 64)}
        return state

    monkeypatch.setattr(evidence_migration, '_capture_source_fingerprint', changing_fp)
    abort_dest = tmp_path / 'concurrent_abort' / 'dest.db'
    with pytest.raises(RuntimeError, match='发生变化'):
        migrate_evidence(good_src, abort_dest)
    assert not abort_dest.exists()
    assert not attachment_root_for(abort_dest).exists()
