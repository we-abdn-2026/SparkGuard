"""Real HTTP and browser checks on two isolated authenticated edge processes."""
import argparse
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    processes = []
    checks = []
    errors = []
    with tempfile.TemporaryDirectory(prefix='spark-fleet-http-') as temporary:
        root = Path(temporary)
        urls = {name: f'http://127.0.0.1:{port()}' for name in ('a', 'b', 'gateway')}
        keys = {name: secrets.token_urlsafe(48) for name in urls}
        for name, key in keys.items(): (root/f'{name}.key').write_text(key)
        config = {'stations': [{'id': name, 'name': f'工位 {name.upper()}', 'endpoint': urls[name],
                               'token_file': str(root/f'{name}.key')} for name in ('a', 'b')]}
        (root/'fleet.json').write_text(json.dumps(config))

        def launch(name):
            command = [sys.executable, str(ROOT/'scripts/serve_remote.py'),
                       'fleet' if name == 'gateway' else 'edge', '--origin', urls[name],
                       '--port', urls[name].split(':')[-1], '--token-file', str(root/f'{name}.key')]
            command += (['--config', str(root/'fleet.json')] if name == 'gateway' else
                        ['--station-id', name, '--database', str(root/name/'evidence.db')])
            log = (root/f'{name}.log').open('w')
            process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=log)
            log.close(); processes.append(process)
            deadline = time.monotonic()+30
            while time.monotonic()<deadline:
                if process.poll() is not None:
                    raise RuntimeError((root/f'{name}.log').read_text())
                try:
                    if httpx.get(urls[name]+'/api/access', timeout=1, trust_env=False).status_code == 200: return
                except httpx.HTTPError: pass
                time.sleep(.1)
            raise RuntimeError(f'{name} did not start')

        try:
            for name in urls: launch(name)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome', headless=True)
                page = browser.new_page(viewport={'width':1440,'height':1000})
                page.on('pageerror',lambda error:errors.append(str(error)))
                url=urls['gateway']
                page.goto(url)
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                page.screenshot(path=str(args.output/'login-desktop.png'),full_page=True)
                page.get_by_label('访问密钥',exact=True).fill('wrong')
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('访问密钥不正确')
                page.get_by_label('访问密钥',exact=True).fill(keys['gateway'])
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('heading',name='工位总览',exact=True)).to_be_visible()
                expect(page.get_by_text('边缘已连接',exact=True)).to_have_count(2)
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    page.wait_for_timeout(300)
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(args.output/f'fleet-{label}.png'),full_page=True)
                page.set_viewport_size({'width':1440,'height':1000})
                page.get_by_role('link',name='进入工位',exact=True).first.click()
                expect(page.get_by_role('heading',name='监测工作台',exact=True)).to_be_visible()
                assert page.url.startswith(url+'/stations/a/')
                before=page.request.get(url+'/stations/a/api/state').json()
                other=page.request.get(url+'/stations/b/api/state').json()
                page.get_by_role('button',name='采样一帧',exact=True).click()
                expect(page.get_by_test_id('frame-count')).to_have_text(str(before['frame_count']+1))
                assert page.request.get(url+'/stations/b/api/state').json()['frame_count']==other['frame_count']
                expect(page.locator('img').first).to_be_visible()
                assert page.locator('img').first.evaluate('image=>image.complete && image.naturalWidth>0')
                page.goto(url+'/stations/a/#settings/capture')
                page.get_by_label('新批次名称',exact=True).fill('工位 A 独立草稿')
                page.goto(url+'/stations/b/#settings/capture')
                expect(page.get_by_label('新批次名称',exact=True)).to_have_value('')
                page.goto(url+'/stations/a/#monitor')
                expect(page.get_by_role('heading',name='监测工作台',exact=True)).to_be_visible()
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    page.wait_for_timeout(300)
                    if width == 390:
                        expect(page.locator('.sidebar')).not_to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(args.output/f'monitor-{label}.png'),full_page=True,animations='disabled')
                checks.append('Real authenticated HTTP proxy: station identity, independent frame counts, images, station-scoped drafts and desktop/mobile layouts')
                page.set_viewport_size({'width':1440,'height':1000})
                page.goto(url+'/stations/a/#settings/maintenance')
                with page.expect_download() as download:
                    page.get_by_role('link',name='导出会话证据',exact=True).click()
                download.value.save_as(root/'export.json')
                assert json.loads((root/'export.json').read_text())['session']==before['session']
                processes[0].terminate(); processes[0].wait(timeout=15)
                page.goto(url)
                page.get_by_role('button',name='刷新工位',exact=True).click()
                expect(page.get_by_text('边缘不可用',exact=True)).to_have_count(1)
                expect(page.get_by_text('边缘已连接',exact=True)).to_have_count(1)
                page.screenshot(path=str(args.output/'fleet-offline-desktop.png'),full_page=True)
                page.get_by_role('button',name='退出登录',exact=True).click()
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                assert page.request.get(url+'/stations/b/api/state').status==401
                checks.append('Edge offline preserves unknown state, other edge remains available; export belongs to selected edge; logout revokes browser session')
                assert not errors,errors
                browser.close()
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=15)
                    except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        (args.output/'report.json').write_text(json.dumps({'scope':'Two temporary synthetic edge processes, real HTTP and Chrome; no model or camera',
                                                         'checks':checks,'page_errors':errors},ensure_ascii=False,indent=2))


if __name__=='__main__': main()
