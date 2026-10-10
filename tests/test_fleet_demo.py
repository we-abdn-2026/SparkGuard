import json
from pathlib import Path

import pytest

from src import fleet_demo


def test_prepare_isolated_credentials_paths_and_no_overwrite(tmp_path):
    root = tmp_path / 'demo'
    report = fleet_demo.prepare(root, 'a-secure-password', (8706, 8707, 8705))
    assert 'a-secure-password' not in json.dumps(report)
    directory, rows = fleet_demo.profiles(root)
    assert len(rows) == 3 and rows[-1]['config']['accounts'] == str(root / 'accounts.sqlite')
    for index, row in enumerate(rows[:2]):
        config = json.loads(row['database'].with_name('evidence.db-model.json').read_text())
        assert not config['policy']['autostart'] and not config['policy']['auto_restart']
        assert config['endpoint'] == f'http://127.0.0.1:{11436+index}'
    assert len({(root / f'{row["id"]}.key').read_text() for row in rows}) == 3
    before = (root / 'accounts.sqlite').read_bytes()
    with pytest.raises(ValueError): fleet_demo.prepare(root, 'another-password')
    assert (root / 'accounts.sqlite').read_bytes() == before


@pytest.mark.parametrize('ports', [(8501, 8707, 8705), (8706, 8706, 8705), (80, 8707, 8705), (11435, 8707, 8705)])
def test_rejects_invalid_or_daily_ports(tmp_path, ports):
    with pytest.raises(ValueError): fleet_demo.prepare(tmp_path / 'demo', 'a-secure-password', ports)
    assert not (tmp_path / 'demo').exists()


def test_no_operation_if_other_service_or_mismatched_controller(tmp_path, monkeypatch):
    root = tmp_path / 'demo'
    fleet_demo.prepare(root, 'a-secure-password')
    actions = []
    monkeypatch.setattr(fleet_demo, 'stop', lambda *a: actions.append(a))
    monkeypatch.setattr(fleet_demo, 'status', lambda *a: {'managed': False, 'status': 'unmanaged'})
    with pytest.raises(RuntimeError): fleet_demo.operate(root, 'restart')
    assert not actions
    monkeypatch.setattr(fleet_demo, 'status', lambda *a: {'managed': True, 'status': 'running', 'remote_config': {}})
    with pytest.raises(ValueError): fleet_demo.operate(root, 'stop')
    assert not actions


def test_failed_start_only_stops_controllers_created_in_invocation(tmp_path, monkeypatch):
    root = tmp_path / 'demo'
    fleet_demo.prepare(root, 'a-secure-password')
    _, rows = fleet_demo.profiles(root)
    stopped = []
    def state(receipt, port):
        if port == rows[0]['port']:
            return {'managed': True, 'status': 'running', 'remote_config': rows[0]['config']}
        return {'managed': False, 'status': 'offline'}
    def begin(receipt, port, *a, **kw):
        if port == rows[2]['port']: raise RuntimeError('gateway failed')
    monkeypatch.setattr(fleet_demo, 'status', state)
    monkeypatch.setattr(fleet_demo, 'start', begin)
    monkeypatch.setattr(fleet_demo, 'port_open', lambda p: False)
    monkeypatch.setattr(fleet_demo, 'stop', lambda receipt, port: stopped.append(port))
    with pytest.raises(RuntimeError): fleet_demo.operate(root, 'start')
    assert stopped == [rows[2]['port'], rows[1]['port']]


def test_rejects_non_loopback_plan(tmp_path):
    root = tmp_path / 'demo'
    fleet_demo.prepare(root, 'a-secure-password')
    path = root / 'plan.json'
    plan = json.loads(path.read_text())
    plan['profiles'][0]['origin'] = 'http://remote:8506'
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError): fleet_demo.profiles(root)
