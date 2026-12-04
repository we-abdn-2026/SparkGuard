"""Attachment-aware snapshots, workspace ZIPs, shared-digest archive GC and HTTP downloads (Slice 20)."""

import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
from zipfile import ZipFile

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from src import workspace
from src.api.app import create_app
from src.evidence_attachments import attachment_root_for
from src.storage import EvidenceStore, restore_evidence
from src.workspace import archive_sessions, backup_workspace, restore_workspace, retention_preview


def _make_png(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 256, size=(20, 28, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode('.png', image)
    assert ok
    return encoded.tobytes()


def _external_incident(ref_current, ref_baseline=None, *, frame: int = 1) -> dict:
    return {
        'frame': frame,
        'source': 'synthetic',
        'injected': False,
        'baseline_generation': 1,
        'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'optical'},
        'images': {
            'current': ref_current.to_payload(),
            'previous': None,
            'baseline': ref_baseline.to_payload() if ref_baseline else 'inline-baseline-b64',
        },
    }


def test_backup_uses_snapshot_closure_and_restore_rebinds_renamed_database(tmp_path):
    store = EvidenceStore(tmp_path / 'live.db')
    png_committed = _make_png(101)
    png_uncommitted = _make_png(202)
    ref_committed = store.attachments.put_png_bytes(png_committed)
    ref_uncommitted = store.attachments.put_png_bytes(png_uncommitted)

    inc_id = store.append('s1', 'incident', 10.0, _external_incident(ref_committed))
    expected_b64 = base64.b64encode(png_committed).decode('ascii')

    # Hold an uncommitted incident referencing ref_uncommitted during online backup:
    # backup(snapshot) must derive its manifest strictly from snapshot, NOT active directory!
    with store.connect() as writer:
        writer.execute('PRAGMA wal_autocheckpoint=0')
        store.append('s1', 'incident', 20.0, _external_incident(ref_uncommitted, frame=2), connection=writer)
        snapshot = tmp_path / 'snapshots' / 'point-in-time.sqlite'
        store.backup(snapshot)
        writer.rollback()

    snap_root = attachment_root_for(snapshot)
    manifest = json.loads((snap_root / 'manifest.json').read_bytes())
    assert manifest['schema_version'] == 1
    assert set(manifest['blobs'].keys()) == {ref_committed.sha256}
    assert ref_uncommitted.sha256 not in manifest['blobs']

    # Restore into a differently named database: attachments rebind to renamed.db-attachments without manifest.json.
    restored_path = tmp_path / 'restored-dir' / 'renamed.db'
    report = restore_evidence(snapshot, restored_path)
    assert report['events'] == 1 and report['attachments'] == 1
    restored_root = attachment_root_for(restored_path)
    assert restored_root.name == 'renamed.db-attachments'
    assert not (restored_root / 'manifest.json').exists()
    restored_store = EvidenceStore(restored_path)
    assert restored_store.event('s1', inc_id)['payload']['images']['current'] == expected_b64

    # Missing companion attachments directory must fail closed, never pretending inline-only!
    orphan_db = tmp_path / 'orphan-copy.sqlite'
    orphan_db.write_bytes(snapshot.read_bytes())
    with pytest.raises(ValueError, match='缺少伴随附件目录'):
        restore_evidence(orphan_db, tmp_path / 'should-not-exist.db')
    assert not (tmp_path / 'should-not-exist.db').exists()

    # Pre-existing companion directory or WAL collision is rejected without deleting existing files.
    collision_db = tmp_path / 'collision' / 'target.db'
    collision_att = attachment_root_for(collision_db)
    collision_att.mkdir(parents=True)
    sentinel = collision_att / 'keep.txt'
    sentinel.write_text('keep')
    with pytest.raises(ValueError, match='已存在'):
        restore_evidence(snapshot, collision_db)
    assert sentinel.read_text() == 'keep'


def test_shared_sha256_across_sessions_survives_partial_archive_until_unreferenced(tmp_path):
    store = EvidenceStore(tmp_path / 'shared.db')
    shared_png = _make_png(11)
    unique_old_png = _make_png(12)
    ref_shared = store.attachments.put_png_bytes(shared_png)
    ref_unique = store.attachments.put_png_bytes(unique_old_png)

    old_id = store.append('old-session', 'incident', 1.0, _external_incident(ref_unique, ref_shared, frame=1))
    kept_id = store.append('kept-session', 'incident', 5.0, _external_incident(ref_shared, frame=2))
    store.append('current-session', 'frame', 50.0, {'frame': 1})

    preview = retention_preview(store, 'current-session', before=3.0, keep_latest=0)
    assert [s['session'] for s in preview['sessions']] == ['old-session']

    archived = archive_sessions(store, preview)
    assert archived['archived_attachments'] == 2
    assert archived['attachment_gc']['removed_blobs'] == 1

    # Unique blob from old-session was pruned, while shared_png referenced by kept-session remains!
    assert not store.attachments.blob_path(ref_unique.sha256).exists()
    assert store.attachments.blob_path(ref_shared.sha256).is_file()
    assert store.event('kept-session', kept_id)['payload']['images']['current'] == (
        base64.b64encode(shared_png).decode('ascii')
    )

    # Archive DB owns independent copies of BOTH blobs and validates cleanly.
    archive_path = Path(archived['archive'])
    archive_meta = json.loads(archive_path.with_suffix('.json').read_bytes())
    assert set(archive_meta['attachments']['blobs']) == {ref_shared.sha256, ref_unique.sha256}
    archive_store = EvidenceStore(archive_path)
    assert archive_store.event('old-session', old_id)['payload']['images'] == {
        'current': base64.b64encode(unique_old_png).decode('ascii'),
        'previous': None,
        'baseline': base64.b64encode(shared_png).decode('ascii'),
    }

    # Archiving kept-session afterwards now prunes shared_png too.
    preview_second = retention_preview(store, 'current-session', before=10.0, keep_latest=0)
    archived_second = archive_sessions(store, preview_second)
    assert archived_second['attachment_gc']['removed_blobs'] == 1
    assert not store.attachments.blob_path(ref_shared.sha256).exists()


def test_in_flight_export_blocks_archive_gc_until_snapshot_finishes_reading(tmp_path):
    store = EvidenceStore(tmp_path / 'barrier.db')
    png_bytes = _make_png(77)
    ref = store.attachments.put_png_bytes(png_bytes)
    store.append('old', 'incident', 1.0, _external_incident(ref))
    store.append('current', 'frame', 20.0, {'frame': 1})

    # Start streaming export of 'old' and stop right after header chunk:
    # export_session holds lifecycle.shared() + SQLite read snapshot, BEFORE reading blob bytes!
    stream = store.export_session('old', {'station_id': 'local'})
    first_chunk = next(stream)

    preview = retention_preview(store, 'current', before=10.0, keep_latest=0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        archive_future = pool.submit(archive_sessions, store, preview)
        # Give archive_sessions time to copy, commit SQLite DELETE, and reach lifecycle.exclusive().
        threading.Event().wait(0.15)
        assert store.attachments.blob_path(ref.sha256).is_file()

        # Finish consuming stream: must hydrate the full PNG without FileNotFoundError!
        exported = json.loads(b''.join([first_chunk, *stream]))
        assert exported['events'][0]['payload']['images']['current'] == (
            base64.b64encode(png_bytes).decode('ascii')
        )

        result = archive_future.result(timeout=5)
    assert result['attachment_gc']['removed_blobs'] == 1
    assert not store.attachments.blob_path(ref.sha256).exists()


def test_in_flight_event_read_holds_shared_lock_across_select_and_hydration(tmp_path, monkeypatch):
    store = EvidenceStore(tmp_path / 'event_read_barrier.db')
    png_bytes = _make_png(78)
    ref = store.attachments.put_png_bytes(png_bytes)
    inc_id = store.append('old', 'incident', 1.0, _external_incident(ref))
    store.append('current', 'frame', 20.0, {'frame': 1})

    reached_hydrate = threading.Event()
    allow_hydrate = threading.Event()
    original_hydrate = store._hydrate_row

    def paused_hydrate(row):
        reached_hydrate.set()
        assert allow_hydrate.wait(5)
        return original_hydrate(row)

    monkeypatch.setattr(store, '_hydrate_row', paused_hydrate)
    preview = retention_preview(store, 'current', before=10.0, keep_latest=0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        read_future = pool.submit(store.event, 'old', inc_id)
        assert reached_hydrate.wait(5)
        # While store.event is paused BETWEEN SQLite SELECT and _hydrate_row,
        # exclusive GC lock must NOT be acquirable!
        with store.attachments.lifecycle.exclusive(blocking=False) as acquired:
            assert acquired is False
        archive_future = pool.submit(archive_sessions, store, preview)
        threading.Event().wait(0.1)
        assert store.attachments.blob_path(ref.sha256).is_file()
        allow_hydrate.set()
        hydrated = read_future.result(timeout=5)
        archived = archive_future.result(timeout=5)

    assert hydrated['payload']['images']['current'] == base64.b64encode(png_bytes).decode('ascii')
    assert archived['attachment_gc']['removed_blobs'] == 1
    assert not store.attachments.blob_path(ref.sha256).exists()


def test_archive_failure_injections_preserve_active_or_verified_archive_evidence(tmp_path, monkeypatch):
    store = EvidenceStore(tmp_path / 'failures' / 'evidence.db')
    png_bytes = _make_png(88)
    ref = store.attachments.put_png_bytes(png_bytes)
    store.append('old', 'incident', 1.0, _external_incident(ref))
    store.append('current', 'frame', 20.0, {'frame': 1})
    preview = retention_preview(store, 'current', before=10.0, keep_latest=0)

    # 1. Failure while copying attachments: unpublished archive + companion dir cleaned up, active intact.
    def fail_copy(*args, **kwargs):
        raise OSError('disk full during attachment copy')

    monkeypatch.setattr(workspace, 'copy_verified_attachments', fail_copy)
    with pytest.raises(OSError, match='disk full'):
        archive_sessions(store, preview)
    monkeypatch.undo()
    assert store.count('old') == 1
    assert store.attachments.blob_path(ref.sha256).is_file()
    assert list((store.path.parent / 'archives').iterdir()) == []

    # 2. Failure during active DELETE after archive JSON is published: BOTH archive & active remain valid!
    with store.connect() as db:
        db.execute(
            "CREATE TRIGGER block_delete BEFORE DELETE ON events "
            "BEGIN SELECT RAISE(ABORT, 'active delete blocked'); END"
        )
    with pytest.raises(Exception, match='active delete blocked'):
        archive_sessions(store, preview)
    with store.connect() as db:
        db.execute('DROP TRIGGER block_delete')
    assert store.count('old') == 1
    assert store.attachments.blob_path(ref.sha256).is_file()
    published = list((store.path.parent / 'archives').glob('*.sqlite'))
    assert len(published) == 1
    assert EvidenceStore(published[0]).count('old') == 1


def test_workspace_backup_excludes_lab_attachments_and_http_downloads_stay_self_contained(tmp_path):
    with TestClient(create_app(tmp_path / 'prod' / 'station.db', serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        prod_store = station.monitor.store
        lab_store = lab.monitor.store

        prod_active_png = _make_png(301)
        prod_arch_png = _make_png(302)
        lab_png = _make_png(303)

        ref_prod_active = prod_store.attachments.put_png_bytes(prod_active_png)
        ref_prod_arch = prod_store.attachments.put_png_bytes(prod_arch_png)
        ref_lab = lab_store.attachments.put_png_bytes(lab_png)

        arch_inc_id = prod_store.append('archived-s', 'incident', 1.0, _external_incident(ref_prod_arch))
        active_inc_id = prod_store.append(
            station.monitor.session, 'incident', 5000000000.0, _external_incident(ref_prod_active)
        )
        lab_store.append('lab-s', 'incident', 2.0, _external_incident(ref_lab))

        # Pause live capture, archive 'archived-s', then download self-contained backup, archive, and workspace ZIP.
        client.post('/api/capture', json={'action': 'pause'}).raise_for_status()
        preview = client.post(
            '/api/maintenance/retention-preview', json={'before': 100.0, 'keep_latest': 1}
        ).json()
        arch_resp = client.post(
            '/api/maintenance/archive',
            json={'before': 100.0, 'keep_latest': 1, 'token': preview['token']},
        )
        assert arch_resp.status_code == 200
        archive_entry = client.get('/api/maintenance/archives').json()[0]

        # 1. POST /api/maintenance/backup returns self-contained SQLite format 3 that restores standalone!
        backup_resp = client.post('/api/maintenance/backup')
        assert backup_resp.status_code == 200
        assert backup_resp.content.startswith(b'SQLite format 3')
        standalone_backup = tmp_path / 'downloaded-backup.sqlite'
        standalone_backup.write_bytes(backup_resp.content)
        standalone_restored = tmp_path / 'from-http-backup' / 'evidence.db'
        restore_evidence(standalone_backup, standalone_restored)
        assert not attachment_root_for(standalone_restored).exists()
        assert EvidenceStore(standalone_restored).event(
            station.monitor.session, active_inc_id
        )['payload']['images']['current'] == base64.b64encode(prod_active_png).decode('ascii')

        # 2. GET /api/maintenance/archives/{id} returns self-contained SQLite format 3 without mutating archive on disk!
        on_disk_archive = prod_store.path.parent / 'archives' / f"{archive_entry['id']}.sqlite"
        archive_bytes_before = on_disk_archive.read_bytes()
        arch_dl = client.get(f"/api/maintenance/archives/{archive_entry['id']}")
        assert arch_dl.status_code == 200
        assert arch_dl.content.startswith(b'SQLite format 3')
        assert on_disk_archive.read_bytes() == archive_bytes_before

        standalone_arch = tmp_path / 'downloaded-archive.sqlite'
        standalone_arch.write_bytes(arch_dl.content)
        arch_restored = tmp_path / 'from-http-archive' / 'arch.db'
        restore_evidence(standalone_arch, arch_restored)
        assert EvidenceStore(arch_restored).event(
            'archived-s', arch_inc_id
        )['payload']['images']['current'] == base64.b64encode(prod_arch_png).decode('ascii')

        # 3. Workspace ZIP includes prod snapshot attachments + archive attachments, EXCLUDES lab.db & lab attachments!
        ws_resp = client.post('/api/maintenance/workspace-backup')
        assert ws_resp.status_code == 200
        ws_zip = tmp_path / 'workspace.zip'
        ws_zip.write_bytes(ws_resp.content)
        with ZipFile(ws_zip) as zf:
            names = set(zf.namelist())
            assert any(n.startswith('workspace/station.db-attachments/sha256/') for n in names)
            assert 'workspace/station.db-attachments/manifest.json' in names
            assert any(f"{archive_entry['id']}.sqlite-attachments" in n for n in names)
            assert not any('lab.db' in n for n in names)
            assert not any(ref_lab.sha256 in n for n in names)

        restored_ws = tmp_path / 'restored-workspace'
        ws_result = restore_workspace(ws_zip, restored_ws)
        restored_prod = EvidenceStore(Path(ws_result['database']))
        assert not (attachment_root_for(Path(ws_result['database'])) / 'manifest.json').exists()
        assert restored_prod.event(
            station.monitor.session, active_inc_id
        )['payload']['images']['current'] == base64.b64encode(prod_active_png).decode('ascii')

        # 4. Corrupting archive blob on disk causes archive download & workspace restore to fail closed!
        arch_blob = AttachmentStore_blob = (
            attachment_root_for(on_disk_archive) / 'sha256' / ref_prod_arch.sha256[:2] / f'{ref_prod_arch.sha256}.png'
        )
        assert arch_blob.is_file()
        arch_blob.unlink()
        assert client.get(f"/api/maintenance/archives/{archive_entry['id']}").status_code == 503

        # Tampering ZIP to drop main attachment blob while updating outer manifest.json is caught by attachment closure check!
        incomplete_zip = tmp_path / 'incomplete-workspace.zip'
        with ZipFile(ws_zip) as src_zf, ZipFile(incomplete_zip, 'w') as dst_zf:
            outer = json.loads(src_zf.read('manifest.json'))
            dropped = [k for k in outer['files'] if k.startswith('station.db-attachments/')]
            for k in dropped:
                del outer['files'][k]
            dst_zf.writestr('manifest.json', json.dumps(outer))
            for name in src_zf.namelist():
                if name == 'manifest.json' or any(name == 'workspace/' + k for k in dropped):
                    continue
                dst_zf.writestr(name, src_zf.read(name))
        with pytest.raises(ValueError, match='缺少伴随附件目录'):
            restore_workspace(incomplete_zip, tmp_path / 'never-restored')
        assert not (tmp_path / 'never-restored').exists()
