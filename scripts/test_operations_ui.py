"""Isolated synthetic browser checks for model operation UX; no model calls or camera."""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    errors = []
    with tempfile.TemporaryDirectory(prefix='spark-operations-ui-') as temporary:
        with (args.output / 'api.log').open('wb') as log:
            server = subprocess.Popen([sys.executable, '-c',
                'import sys; from pathlib import Path; import uvicorn; from src.api.app import create_app; '
                'uvicorn.run(create_app(Path(sys.argv[1])),host="127.0.0.1",port=int(sys.argv[2]),log_level="warning",access_log=False)',
                str(Path(temporary) / 'evidence.db'), str(port)], cwd=ROOT, stdout=log, stderr=log)
            try:
                with httpx.Client(trust_env=False, timeout=1) as client:
                    for _ in range(150):
                        if server.poll() is not None: raise RuntimeError('Isolated API exited')
                        try:
                            if client.get(url + '/api/health').is_success: break
                        except httpx.HTTPError: pass
                        time.sleep(.2)
                    else: raise RuntimeError('Isolated API did not start')
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel='chrome', headless=True)
                    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(url + '/#models')
                    expect(page.get_by_role('heading', name='本地模型', exact=True)).to_be_visible()
                    expect(page.get_by_label('模型状态概览')).to_be_visible()
                    expect(page.get_by_text('最近文件检查', exact=True)).to_be_visible()
                    expect(page.get_by_text('周期连接探测', exact=True)).to_be_visible()
                    expect(page.get_by_role('button', name='重启服务', exact=True)).to_be_disabled()
                    page.get_by_text('连接与运行时设置', exact=True).click()
                    page.get_by_label('本地服务', exact=True).fill('http://example.org:11435')
                    page.get_by_role('button', name='保存模型选择', exact=True).click()
                    expect(page.get_by_role('alert').filter(has_text='服务地址须为本机 HTTP 地址')).to_be_visible()
                    page.get_by_label('本地服务', exact=True).fill('http://127.0.0.1:11435')
                    page.get_by_role('button', name='关闭错误', exact=True).click()
                    page.get_by_role('button', name='检查部署条件', exact=True).click()
                    page.get_by_text('最近操作记录', exact=True).click()
                    expect(page.locator('.operation-record').first).to_contain_text('部署检查')
                    expect(page.locator('.operation-record').first).to_contain_text('已完成', timeout=30000)
                    page.reload()
                    page.get_by_text('最近操作记录', exact=True).click()
                    expect(page.locator('.operation-record').first).to_contain_text('已完成')
                    for width, label in [(1440, 'desktop'), (390, 'mobile')]:
                        page.set_viewport_size({'width': width, 'height': 1000})
                        page.wait_for_timeout(300)
                        assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                        page.screenshot(path=str(args.output / f'model-{label}.png'), full_page=True)
                    page.set_viewport_size({'width': 1440, 'height': 1000})
                    page.goto(url + '/#settings')
                    expect(page.get_by_role('heading', name='证据存储与备份', exact=True)).to_be_visible()
                    with page.expect_download() as download:
                        page.get_by_role('button', name='下载会话证据备份', exact=True).click()
                    download.value.save_as(args.output / 'evidence.sqlite')
                    assert (args.output / 'evidence.sqlite').read_bytes().startswith(b'SQLite format 3')
                    page.route('**/api/state*', lambda route: route.abort())
                    expect(page.get_by_role('alert').filter(has_text='当前数据显示可能已过期')).to_be_visible(timeout=15000)
                    page.unroute('**/api/state*')
                    expect(page.get_by_role('alert').filter(has_text='当前数据显示可能已过期')).to_have_count(0, timeout=15000)
                    browser.close()
                assert not errors, errors
                (args.output / 'report.json').write_text(json.dumps({'data': 'synthetic',
                    'model_calls': False, 'page_errors': errors, 'checks': ['status provenance',
                    'external service controls disabled', 'invalid configuration preserved',
                    'desktop and 390px layout', 'operation result survives reload', 'SQLite backup download',
                    'offline and recovery with incremental polling']}, ensure_ascii=False, indent=2))
                print('Model operation browser checks passed')
            finally:
                server.terminate()
                try: server.wait(40)
                except subprocess.TimeoutExpired: server.kill(); server.wait(10)


if __name__ == '__main__': main()
