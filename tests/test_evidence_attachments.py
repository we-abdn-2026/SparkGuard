"""Content-addressed PNG attachments and strict dual-format hydration (Slice 19)."""

import base64
import hashlib
import json
from pathlib import Path

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from src.api.app import create_app
from src.evidence_attachments import (
    AttachmentStore,
    EvidenceAttachmentError,
    attachment_root_for,
    verify_png_bytes,
)
from src.pipeline import Monitor
from src.storage import EvidenceStore


def _make_png(seed: int = 1) -> bytes:
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 256, size=(24, 32, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode('.png', image)
    assert ok
    return encoded.tobytes()


def test_attachment_roots_stay_isolated_per_database_without_cross_db_fallback(tmp_path):
    png_bytes = _make_png(7)
    store_a = EvidenceStore(tmp_path / 'alpha.db')
    store_b = EvidenceStore(tmp_path / 'beta.db')
    assert store_a.attachments.root == tmp_path.resolve() / 'alpha.db-attachments'
    assert store_b.attachments.root == tmp_path.resolve() / 'beta.db-attachments'

    ref_a = store_a.attachments.put_png_bytes(png_bytes)
    ref_b = store_b.attachments.put_png_bytes(png_bytes)
    assert ref_a == ref_b

    blob_a = store_a.attachments.blob_path(ref_a.sha256)
    blob_b = store_b.attachments.blob_path(ref_b.sha256)
    assert blob_a != blob_b
    assert blob_a.stat().st_ino != blob_b.stat().st_ino

    event_id_a = store_a.append('sa', 'incident', 1.0, {
        'frame': 1, 'source': 'synthetic', 'injected': False,
        'baseline_generation': 1, 'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'optical'},
        'images': {'current': ref_a.to_payload(), 'previous': None, 'baseline': None},
    })
    event_id_b = store_b.append('sb', 'incident', 1.0, {
        'frame': 1, 'source': 'synthetic', 'injected': False,
        'baseline_generation': 1, 'trigger': 'rule_transition',
        'rule_report': {'drift_type': 'optical'},
        'images': {'current': ref_b.to_payload(), 'previous': None, 'baseline': None},
    })

    expected_b64 = base64.b64encode(png_bytes).decode('ascii')
    assert store_a.event('sa', event_id_a)['payload']['images']['current'] == expected_b64
    assert store_b.event('sb', event_id_b)['payload']['images']['current'] == expected_b64

    # Deleting alpha's blob must fail alpha reads even though beta in the same directory still has it!
    blob_a.unlink()
    with pytest.raises(EvidenceAttachmentError, match='缺失'):
        store_a.event('sa', event_id_a)
    assert store_b.event('sb', event_id_b)['payload']['images']['current'] == expected_b64


def test_mixed_inline_and_externalized_hydration_across_all_read_surfaces(tmp_path):
    with TestClient(create_app(tmp_path / 'mixed.db', serve_frontend=False)) as client:
        station = client.app.state.station
        lab = client.app.state.lab
        assert station.monitor.store.attachments.root != lab.monitor.store.attachments.root

        store = station.monitor.store
        session = station.monitor.session
        current_png = _make_png(11)
        baseline_png = _make_png(22)
        current_b64 = base64.b64encode(current_png).decode('ascii')
        baseline_b64 = base64.b64encode(baseline_png).decode('ascii')

        ref = store.attachments.put_png_bytes(current_png)
        incident_id = store.append(session, 'incident', 100.0, {
            'frame': 5,
            'source': 'synthetic',
            'injected': True,
            'baseline_generation': 1,
            'trigger': 'operator_bookmark',
            'rule_report': {'drift_type': 'illumination'},
            'images': {
                'current': ref.to_payload(),
                'previous': None,
                'baseline': baseline_b64,
            },
        })
        opaque_id = store.append(session, 'unknown_future_event', 101.0, {'images': ['opaque', 123]})

        # Raw SQLite row stores the reference dict, not inline base64, for current.
        with store.connect() as db:
            raw = json.loads(db.execute('SELECT payload FROM events WHERE id=?', (incident_id,)).fetchone()[0])
            refs = db.execute(
                'SELECT slot, format_version, sha256, byte_count, media_type '
                'FROM attachment_references WHERE event_id=?',
                (incident_id,),
            ).fetchall()
        assert raw['images']['current'] == ref.to_payload()
        assert refs == [('current', 1, ref.sha256, len(current_png), 'image/png')]

        expected_images = {
            'current': current_b64,
            'previous': None,
            'baseline': baseline_b64,
        }
        assert store.event(session, incident_id)['payload']['images'] == expected_images
        assert store.events(session, kind='incident')[-1]['payload']['images'] == expected_images
        assert store.all_events(session, kind='incident')[-1]['payload']['images'] == expected_images
        assert store.event(session, opaque_id)['payload'] == {'images': ['opaque', 123]}

        detail = client.get(f'/api/sessions/{session}/incidents/{incident_id}')
        assert detail.status_code == 200
        assert detail.json()['event']['payload']['images'] == expected_images

        exported = client.get('/api/export')
        assert exported.status_code == 200
        exported_events = {e['id']: e for e in exported.json()['events']}
        assert exported_events[incident_id]['payload']['images'] == expected_images
        assert exported_events[opaque_id]['payload'] == {'images': ['opaque', 123]}


def test_corrupt_missing_malformed_and_symlink_attachments_fail_closed_with_503(tmp_path):
    with TestClient(create_app(tmp_path / 'guard.db', serve_frontend=False)) as client:
        store = client.app.state.station.monitor.store
        session = client.app.state.station.monitor.session
        png_bytes = _make_png(33)
        ref = store.attachments.put_png_bytes(png_bytes)
        blob_path = store.attachments.blob_path(ref.sha256)

        incident_id = store.append(session, 'incident', 50.0, {
            'frame': 3,
            'source': 'synthetic',
            'injected': False,
            'baseline_generation': 1,
            'trigger': 'rule_transition',
            'rule_report': {'drift_type': 'mechanical'},
            'images': {'current': ref.to_payload(), 'previous': None, 'baseline': None},
        })

        # 1. Corrupt 1 byte on disk: listing & projection rebuild still work, detail & export fail with 503 (never 404!).
        corrupted = bytearray(png_bytes)
        corrupted[-6] ^= 0xFF
        blob_path.write_bytes(bytes(corrupted))

        assert store.rebuild_projections()['attachment_references'] == 1
        listed = client.get(f'/api/sessions/{session}/incidents')
        assert listed.status_code == 200
        assert any(item['id'] == incident_id for item in listed.json())

        detail_corrupt = client.get(f'/api/sessions/{session}/incidents/{incident_id}')
        assert detail_corrupt.status_code == 503
        assert 'SHA-256' in detail_corrupt.json()['detail']

        export_corrupt = client.get('/api/export')
        assert export_corrupt.status_code == 503

        # put_png_bytes must refuse to overwrite an existing corrupted blob!
        with pytest.raises(EvidenceAttachmentError):
            store.attachments.put_png_bytes(png_bytes)

        # 2. Restore valid bytes, then test byte-length mismatch.
        blob_path.write_bytes(png_bytes + b'extra')
        with pytest.raises(EvidenceAttachmentError, match='长度'):
            store.event(session, incident_id)

        # 3. Non-PNG content whose SHA-256 & byte length match a crafted reference is still rejected!
        not_png = b'not-a-valid-png-payload'
        not_png_sha = hashlib.sha256(not_png).hexdigest()
        fake_bucket = store.attachments.root / 'sha256' / not_png_sha[:2]
        fake_bucket.mkdir(parents=True, exist_ok=True)
        (fake_bucket / f'{not_png_sha}.png').write_bytes(not_png)
        bad_png_id = store.append(session, 'incident', 51.0, {
            'frame': 4, 'source': 'synthetic', 'injected': False,
            'baseline_generation': 1, 'trigger': 'rule_transition',
            'rule_report': {'drift_type': 'product'},
            'images': {
                'current': {
                    'storage': 'sha256', 'version': 1,
                    'sha256': not_png_sha, 'bytes': len(not_png), 'media_type': 'image/png',
                },
            },
        })
        with pytest.raises(EvidenceAttachmentError, match='PNG'):
            store.event(session, bad_png_id)

        # 4. Symlinked blob file AND symlinked directory are rejected!
        outside = tmp_path / 'outside.png'
        outside.write_bytes(png_bytes)
        blob_path.unlink()
        blob_path.symlink_to(outside)
        with pytest.raises(EvidenceAttachmentError, match='符号链接'):
            store.event(session, incident_id)
        blob_path.unlink()
        blob_path.write_bytes(png_bytes)
        assert store.event(session, incident_id)['payload']['images']['current'] == base64.b64encode(png_bytes).decode('ascii')

        bucket = blob_path.parent
        backup_bucket = tmp_path / 'real_bucket'
        bucket.rename(backup_bucket)
        bucket.symlink_to(backup_bucket, target_is_directory=True)
        with pytest.raises(EvidenceAttachmentError, match='符号链接'):
            store.event(session, incident_id)
        bucket.unlink()
        backup_bucket.rename(bucket)

        # 5. Malformed reference schemas (extra path/url keys, wrong version, uppercase hex) fail closed.
        for bad_ref in (
            {**ref.to_payload(), 'path': str(outside)},
            {**ref.to_payload(), 'url': 'http://127.0.0.1/img.png'},
            {**ref.to_payload(), 'version': 2},
            {**ref.to_payload(), 'storage': 'inline'},
            {**ref.to_payload(), 'sha256': ref.sha256.upper()},
            {**ref.to_payload(), 'media_type': 'image/jpeg'},
        ):
            bad_id = store.append(session, 'incident', 60.0, {'images': {'current': bad_ref}})
            with pytest.raises(EvidenceAttachmentError):
                store.event(session, bad_id)


def test_png_verifier_rejects_broken_crc_duplicate_ihdr_bad_idat_and_trailing_bytes():
    import struct
    import zlib
    from src.evidence_attachments import PNG_SIGNATURE

    def _chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xFFFFFFFF)

    valid = _make_png(44)
    verify_png_bytes(valid)
    tampered = bytearray(valid)
    tampered[16] ^= 0x01  # Flip IHDR payload byte without updating CRC.
    with pytest.raises(EvidenceAttachmentError, match='CRC'):
        verify_png_bytes(bytes(tampered))
    with pytest.raises(EvidenceAttachmentError):
        verify_png_bytes(valid + b'\x00')

    ihdr = _chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
    dup_ihdr = PNG_SIGNATURE + ihdr + ihdr + _chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00')) + _chunk(b'IEND', b'')
    bad_idat = PNG_SIGNATURE + ihdr + _chunk(b'IDAT', b'not-a-zlib-stream') + _chunk(b'IEND', b'')
    bad_depth = PNG_SIGNATURE + _chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 3, 2, 0, 0, 0)) + _chunk(b'IDAT', zlib.compress(bytes(4))) + _chunk(b'IEND', b'')
    for crafted in (dup_ihdr, bad_idat, bad_depth):
        with pytest.raises(EvidenceAttachmentError):
            verify_png_bytes(crafted)


def test_inline_fallback_helper_and_live_externalized_capture_coexist(tmp_path):
    from src.frame_evidence import incident_payload
    db_path = tmp_path / 'coexist.db'
    monitor = Monitor(db_path)
    try:
        monitor.open_source('synthetic')
        monitor.calibrate()
        monitor.process(monitor.read())
        inline = incident_payload(monitor, externalize=False)
        assert isinstance(inline['images']['current'], str)
        assert not attachment_root_for(db_path).exists()

        monitor.process(monitor.read(), 'focus_change', 0.8)
        assert attachment_root_for(db_path).is_dir()
        with monitor.store.connect() as db:
            raw_incident = json.loads(
                db.execute("SELECT payload FROM events WHERE kind='incident'").fetchone()[0]
            )
            ref_count = db.execute('SELECT COUNT(*) FROM attachment_references').fetchone()[0]
        assert raw_incident['images']['current']['storage'] == 'sha256'
        assert raw_incident['images']['baseline']['storage'] == 'sha256'
        assert ref_count >= 2
    finally:
        monitor.close()
