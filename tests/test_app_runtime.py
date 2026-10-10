import json
from pathlib import Path
import socket

import pytest

from src.app_runtime import controller_request, start, status, stop, write_receipt
from scripts.prepare_workstation import node_version, prepare
from argparse import Namespace


def test_stale_pid_does_not_grant_ownership(tmp_path):
    receipt = tmp_path/'app.json'
    write_receipt(receipt, {'app_pid': 1, 'status': 'running'})
    assert status(receipt, 1)['managed'] is False
    with pytest.raises(ValueError): controller_request(json.loads(receipt.read_text()))
    receipt.write_text('null')
    assert status(receipt, 1)['managed'] is False


def test_nonlocal_controller_is_rejected():
    with pytest.raises(ValueError):
        controller_request({'format': 'spark-app-controller-v1', 'controller': 'http://example.org:8501'})


def test_unmanaged_port_is_never_stopped(tmp_path):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0)); listener.listen()
        port = listener.getsockname()[1]
        receipt = tmp_path/'app.json'
        assert status(receipt, port)['status'] == 'unmanaged'
        with pytest.raises(RuntimeError, match='未受'): stop(receipt, port)
        assert listener.fileno() >= 0


def test_offline_preparation_requires_explicit_caches(tmp_path, monkeypatch):
    monkeypatch.setattr('scripts.prepare_workstation.environment', lambda _: {'python_supported': True, 'node_supported': True, 'npm': 'npm'})
    args = Namespace(offline=True, wheelhouse=None, npm_cache=None, vision=False)
    with pytest.raises(ValueError, match='离线准备必须指定'): prepare(args, tmp_path)
    assert not (tmp_path/'.venv').exists()
    assert node_version('v22.12.0') == (22, 12, 0)


def test_real_controller_start_idempotency_restart_and_shutdown(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    root = Path(__file__).resolve().parents[1]
    receipt = tmp_path/'app.json'; database = tmp_path/'evidence.db'
    try:
        first = start(receipt, port, database, root, api_only=True)
        assert first['status'] == 'running' and first['process_alive']
        assert 'token' not in first
        assert start(receipt, port, database, root, api_only=True)['instance'] == first['instance']
        with pytest.raises(ValueError, match='另一数据库'):
            start(receipt, port, tmp_path/'different.db', root, api_only=True)
        record = json.loads(receipt.read_text())
        wrong = {**record, 'token': 'wrong'}
        with pytest.raises(OSError): controller_request(wrong, 'stop')
        assert status(receipt, port)['status'] == 'running'
        assert stop(receipt, port)['status'] == 'offline'
        assert json.loads(receipt.read_text())['status'] == 'stopped'
        second = start(receipt, port, database, root, api_only=True)
        assert second['instance'] != first['instance']
        assert database.is_file()
    finally: stop(receipt, port)
