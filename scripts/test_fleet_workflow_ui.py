"""Isolated native fleet lifecycle and browser workflow regression."""
import argparse
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.fleet_demo import operate, prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='spark-fleet-workflow-') as temporary:
        directory = Path(temporary) / 'demo'
        sockets = [socket.socket() for _ in range(3)]
        try:
            for listener in sockets: listener.bind(('127.0.0.1', 0))
            ports = tuple(listener.getsockname()[1] for listener in sockets)
        finally:
            for listener in sockets: listener.close()
        password = secrets.token_urlsafe(24)
        prepare(directory, password, ports)
        errors = []
        try:
            result = operate(directory, 'start')
            assert all(p['status'] == 'running' and p['managed'] for p in result['profiles'])
            assert operate(directory, 'start') == result  # Idempotent, same authenticated controllers.
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome', headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(result['url'])
                page.get_by_label('账号名称', exact=True).fill('admin')
                page.get_by_label('登录密码', exact=True).fill(password)
                page.get_by_role('button', name='登录工作空间', exact=True).click()
                expect(page.get_by_text('边缘已连接', exact=True)).to_have_count(2)
                page.get_by_role('button', name='部署与操作引导', exact=True).click()
                expect(page.get_by_role('heading', name='多工位使用引导', exact=True)).to_be_visible()
                for width, label in ((1440, 'desktop'), (390, 'mobile')):
                    page.set_viewport_size({'width': width, 'height': 1000})
                    page.locator('.fleet-guide details').evaluate('e=>e.open=true')
                    page.evaluate('document.fonts.ready')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert page.locator('.fleet-guide-steps').evaluate('e=>e.getBoundingClientRect().left-e.closest(".panel").getBoundingClientRect().left >= 16')
                    page.screenshot(path=str(args.output / f'guide-{label}.png'), full_page=True)
                page.get_by_role('link', name='进入首个工位', exact=True).click()
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                assert '/stations/demo-a/' in page.url
                browser.close()
            with httpx.Client(base_url=result['url'], trust_env=False) as client:
                assert client.post('/api/access/login', json={'username': 'admin', 'password': password}).status_code == 200
                for name in ('demo-a', 'demo-b'):
                    state = client.get(f'/stations/{name}/api/state').json()
                    assert not state['running'] and not state['model']['owned'] and not state['model']['policy']['autostart']
            restarted = operate(directory, 'restart')
            assert all(p['status'] == 'running' for p in restarted['profiles'])
        finally:
            operate(directory, 'stop')
        assert all(p['status'] == 'offline' for p in operate(directory, 'status')['profiles'])
        assert not errors, errors
        (args.output / 'checks.json').write_text(json.dumps({'checks': 'native prepare/start/idempotency/guide/station routing/restart/stop', 'browser_errors': errors}, ensure_ascii=False, indent=2))
    print('Fleet workflow browser and lifecycle checks passed.')


if __name__ == '__main__': main()
