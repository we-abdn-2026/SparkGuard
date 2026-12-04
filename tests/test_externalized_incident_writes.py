"""Externalized write-blobs-first incident persistence, stage fault injection and Lab isolation (Slice 21)."""

import base64
import json

from fastapi.testclient import TestClient
import pytest

from src.api.app import create_app
from src.evidence_attachments import EvidenceAttachmentError, attachment_root_for
from src.frame_evidence import encode_png_base64
from test_datasets import dataset_manifest


def test_automatic_and_bookmark_incidents_externalize_blobs_while_preserving_historical_inline(tmp_path):
    with TestClient(create_app(tmp_path / 'live_ext.db', serve_frontend=False)) as client:
        station = client.app.state.station
        store = station.monitor.store
        session = station.monitor.session

        # Seed a historical inline incident: S21 must never rewrite historical inline rows!
        legacy_id = store.append(session, 'incident', 1.0, {
            'frame': 0,
            'source': 'synthetic',
            'injected': False,
            'baseline_generation': 1,
            'trigger': 'operator_bookmark',
            'rule_report': {'drift_type': 'none'},
            'images': {'current': 'legacy-inline-b64', 'previous': None, 'baseline': 'legacy-base-b64'},
        })

        # Manual bookmark via POST /api/capture {"action": "bookmark"}
        client.post('/api/capture', json={'action': 'sample'}).raise_for_status()
        freeze_resp = client.post('/api/capture', json={'action': 'bookmark'})
        assert freeze_resp.status_code == 200
        bookmark_id = freeze_resp.json()['id']

        # Automatic incident via rule drift
        client.post('/api/scenario', json={'scenario': 'focus_change', 'intensity': 0.9}).raise_for_status()
        client.post('/api/capture', json={'action': 'sample'}).raise_for_status()
        incidents = store.events(session, kind='incident')
        auto_id = incidents[-1]['id']
        assert auto_id != bookmark_id

        with store.connect() as db:
            raw_legacy = db.execute('SELECT payload FROM events WHERE id=?', (legacy_id,)).fetchone()[0]
            raw_bookmark = json.loads(
                db.execute('SELECT payload FROM events WHERE id=?', (bookmark_id,)).fetchone()[0]
            )
            raw_auto = json.loads(
                db.execute('SELECT payload FROM events WHERE id=?', (auto_id,)).fetchone()[0]
            )
            ref_rows = db.execute(
                'SELECT event_id, slot FROM attachment_references ORDER BY event_id, slot'
            ).fetchall()

        assert json.loads(raw_legacy)['images']['current'] == 'legacy-inline-b64'
        for raw_ext in (raw_bookmark, raw_auto):
            for slot in ('current', 'previous', 'baseline'):
                assert isinstance(raw_ext['images'][slot], dict)
                assert raw_ext['images'][slot]['storage'] == 'sha256'
                assert store.attachments.blob_path(raw_ext['images'][slot]['sha256']).is_file()

        assert (bookmark_id, 'current') in ref_rows
        assert (auto_id, 'current') in ref_rows

        # API detail returns hydrated base64 strings matching direct PNG encoding!
        detail = client.get(f'/api/sessions/{session}/incidents/{auto_id}')
        assert detail.status_code == 200
        hydrated_imgs = detail.json()['event']['payload']['images']
        assert hydrated_imgs['current'] == encode_png_base64(station.monitor.last_frame)
        assert hydrated_imgs['baseline'] == encode_png_base64(station.monitor.baseline_frame)


@pytest.mark.parametrize('fail_call_number', [2, 3])
def test_second_or_third_blob_write_failure_rolls_back_monitor_replay_and_line_control(
    tmp_path, dataset_manifest, monkeypatch, fail_call_number
):
    with TestClient(create_app(tmp_path / 'blob_fail.db', serve_frontend=False)) as client:
        station = client.app.state.station
        monitor = station.monitor
        store = monitor.store

        # Enable line-control auto-stop with consecutive_frames=1 to verify failure never triggers stop!
        assert client.post(
            '/api/line-control/policy',
            json={
                'enabled': True,
                'consecutive_frames': 1,
                'rule_types': ['optical', 'illumination', 'mechanical', 'product'],
            },
        ).status_code == 200
        # Ensure previous_frame is populated so all 3 slots (current, previous, baseline) are non-None.
        assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
        assert monitor.last_frame is not None

        frame_before = monitor.frame_count
        frames_persisted_before = len(store.events(monitor.session, kind='frame'))
        original_put = store.attachments.put_png_bytes
        calls = {'n': 0}

        def injected_put(data):
            calls['n'] += 1
            if calls['n'] == fail_call_number:
                raise EvidenceAttachmentError(f'simulated failure on slot #{fail_call_number}')
            return original_put(data)

        monkeypatch.setattr(store.attachments, 'put_png_bytes', injected_put)
        assert client.post('/api/scenario', json={'scenario': 'focus_change', 'intensity': 0.9}).status_code == 200

        resp = client.post('/api/capture', json={'action': 'sample'})
        assert resp.status_code == 409
        assert calls['n'] == fail_call_number
        assert monitor.frame_count == frame_before
        assert not monitor.alerts.active
        assert not monitor.detector.consistency_tracker.records
        assert store.events(monitor.session, kind='incident') == []
        assert len(store.events(monitor.session, kind='frame')) == frames_persisted_before
        assert len(store.events(monitor.session, kind='capture_error')) == 1
        assert station.line_control.snapshot()['state'] == 'running'
        assert station.line_control.snapshot()['streak'] == 0
        with store.connect() as db:
            assert db.execute('SELECT COUNT(*) FROM incident_projection').fetchone()[0] == 0
            assert db.execute('SELECT COUNT(*) FROM attachment_references').fetchone()[0] == 0

        # Restore put_png_bytes: subsequent retry re-verifies any already-written first blob and commits incident!
        monkeypatch.setattr(store.attachments, 'put_png_bytes', original_put)
        retry = client.post('/api/capture', json={'action': 'sample'})
        assert retry.status_code == 200
        assert monitor.frame_count == frame_before + 1
        assert monitor.alerts.active
        assert len(store.events(monitor.session, kind='incident')) == 1
        # Because failure cleared consistency_tracker, warmup is active until window refills, then auto-stop fires:
        for _ in range(10):
            if station.line_control.snapshot()['state'] == 'stopped':
                break
            assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
        assert station.line_control.snapshot()['state'] == 'stopped'


@pytest.mark.parametrize('abort_kind', ['incident', 'frame'])
def test_db_abort_after_blobs_written_rolls_back_sqlite_and_subsequent_retry_reuses_blobs(
    tmp_path, dataset_manifest, abort_kind
):
    with TestClient(create_app(tmp_path / 'db_abort.db', serve_frontend=False)) as client:
        station = client.app.state.station
        dataset_id = client.post('/api/datasets/import', json={'path': str(dataset_manifest)}).json()['id']
        assert client.post('/api/replay', json={'dataset_id': dataset_id}).status_code == 200

        monitor = station.monitor
        store = monitor.store
        events_before = store.count(monitor.session)

        # Advance through evaluation samples until a sample triggers an incident, aborting that DB insert!
        trigger_when = (
            "NEW.kind = 'incident'"
            if abort_kind == 'incident'
            else "NEW.kind = 'frame' AND EXISTS (SELECT 1 FROM incident_projection)"
        )
        with store.connect() as db:
            db.execute(
                f"CREATE TRIGGER fail_{abort_kind} BEFORE INSERT ON events "
                f"WHEN {trigger_when} "
                f"BEGIN SELECT RAISE(ABORT, 'abort {abort_kind} after blob write'); END"
            )

        aborted = False
        for _ in range(15):
            r = client.post('/api/capture', json={'action': 'sample'})
            if r.status_code == 409:
                aborted = True
                break
        assert aborted
        pos_at_abort = station.replay_state()['position']

        # When abort_kind == 'frame', 'incident' had already written blobs AND inserted into events/projections
        # on the same connection — verify all SQLite tables rolled back while orphan PNG blobs stay valid!
        with store.connect() as db:
            assert db.execute('SELECT COUNT(*) FROM incident_projection').fetchone()[0] == 0
            assert db.execute('SELECT COUNT(*) FROM attachment_references').fetchone()[0] == 0
            db.execute(f'DROP TRIGGER fail_{abort_kind}')

        # Plant a stray .tmp-*.part file in sha256 bucket: must never be referenced or break reuse!
        sha_root = store.attachments.root / 'sha256'
        if sha_root.is_dir():
            first_bucket = next(sha_root.iterdir(), None)
            if first_bucket is not None:
                (first_bucket / '.tmp-orphan.part').write_bytes(b'partial')

        # Retry the exact same replay sample: verifies existing SHA-256 blobs and commits incident + frame!
        retry = client.post('/api/capture', json={'action': 'sample'})
        assert retry.status_code == 200
        assert station.replay_state()['position'] == pos_at_abort + 1
        assert store.count(monitor.session) >= events_before + 1
        incidents = store.events(monitor.session, kind='incident')
        assert len(incidents) == 1
        assert isinstance(incidents[0]['payload']['images']['current'], str)


def test_production_and_lab_externalized_replay_writes_stay_strictly_isolated(tmp_path, dataset_manifest):
    with TestClient(create_app(tmp_path / 'dual_ext.db', serve_frontend=False)) as client:
        dataset_id = client.post('/api/datasets/import', json={'path': str(dataset_manifest)}).json()['id']

        assert client.post('/api/replay', json={'dataset_id': dataset_id}).status_code == 200
        assert client.post('/api/lab/replay', json={'dataset_id': dataset_id}).status_code == 200

        while not client.app.state.station.replay_state()['completed']:
            assert client.post('/api/capture', json={'action': 'sample'}).status_code == 200
        while not client.app.state.lab.replay_state()['completed']:
            assert client.post('/api/lab/replay/step').status_code == 200

        prod_store = client.app.state.station.monitor.store
        lab_store = client.app.state.lab.monitor.store
        prod_session = client.app.state.station.monitor.session
        lab_session = client.app.state.lab.monitor.session

        assert prod_store.attachments.root != lab_store.attachments.root
        prod_inc = prod_store.events(prod_session, kind='incident')[0]
        lab_inc = lab_store.events(lab_session, kind='incident')[0]

        with prod_store.connect() as db:
            prod_sha = json.loads(
                db.execute('SELECT payload FROM events WHERE id=?', (prod_inc['id'],)).fetchone()[0]
            )['images']['current']['sha256']
        with lab_store.connect() as db:
            lab_sha = json.loads(
                db.execute('SELECT payload FROM events WHERE id=?', (lab_inc['id'],)).fetchone()[0]
            )['images']['current']['sha256']

        assert prod_sha == lab_sha
        prod_blob = prod_store.attachments.blob_path(prod_sha)
        lab_blob = lab_store.attachments.blob_path(lab_sha)
        assert prod_blob.stat().st_ino != lab_blob.stat().st_ino

        # Deleting Lab's blob breaks ONLY /api/lab/* detail, never Production /api/* detail (and vice versa)!
        lab_blob.unlink()
        assert client.get(f'/api/lab/sessions/{lab_session}/incidents/{lab_inc["id"]}').status_code == 503
        assert client.get(f'/api/sessions/{prod_session}/incidents/{prod_inc["id"]}').status_code == 200
