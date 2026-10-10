"""Capture a small PPT image set from two isolated, authenticated synthetic stations."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

from PIL import Image
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.fleet_demo import operate, prepare
from scripts.test_delivery_ui import assert_panel_text_insets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--review-output', type=Path, required=True,
                        help='Temporary full-page and narrow-screen images for visual inspection.')
    parser.add_argument('--model-endpoint', help='Optional existing loopback service; never started or stopped here.')
    parser.add_argument('--model-name', default='spark-drift:1.7b-q4')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    args.review_output.mkdir(parents=True, exist_ok=False)
    errors, captures, checks = [], {}, []
    real_model = None
    with tempfile.TemporaryDirectory(prefix='spark-presentation-') as temporary:
        directory = Path(temporary) / 'fleet'
        listeners = [socket.socket() for _ in range(3)]
        try:
            for listener in listeners:
                listener.bind(('127.0.0.1', 0))
            ports = tuple(listener.getsockname()[1] for listener in listeners)
        finally:
            for listener in listeners:
                listener.close()
        password = secrets.token_urlsafe(24)
        prepare(directory, password, ports)
        try:
            result = operate(directory, 'start')
            assert all(item['managed'] and item['status'] == 'running'
                       for item in result['profiles'])
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome', headless=True)
                page = browser.new_page(viewport={'width': 1600, 'height': 900},
                                        device_scale_factor=1.5, locale='zh-CN',
                                        timezone_id='Asia/Shanghai')
                page.on('pageerror', lambda error: errors.append(str(error)))
                url = result['url']
                station_url = url + '/stations/demo-a'
                page.goto(url)
                page.get_by_label('账号名称', exact=True).fill('admin')
                page.get_by_label('登录密码', exact=True).fill(password)
                page.get_by_role('button', name='登录工作空间', exact=True).click()
                expect(page.get_by_text('边缘已连接', exact=True)).to_have_count(2)

                def post(station, path, data):
                    response = page.request.post(url + '/stations/' + station + '/api/' + path, data=data)
                    assert response.ok, (station, path, response.status, response.text())
                    return response.json()

                def settle():
                    page.evaluate('document.fonts.ready')
                    page.evaluate('document.activeElement?.blur()')
                    expect(page.locator('.toast')).to_have_count(0, timeout=10000)
                    page.wait_for_timeout(500)

                def capture(name, title, route, selector=None, trim_children=False):
                    settle()
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), name
                    assert_panel_text_insets(page, name)
                    target = page.locator(selector) if selector else page
                    if trim_children:
                        box = target.evaluate('''element => {
                            const r = element.getBoundingClientRect();
                            const bottom = Math.max(...[...element.children].filter(child => child.getClientRects().length)
                                .map(child => child.getBoundingClientRect().bottom));
                            return {x:r.left+scrollX, y:r.top+scrollY, width:r.width, height:bottom-r.top};
                        }''')
                        page.screenshot(path=str(args.output / name), clip=box, full_page=True, animations='disabled')
                    else:
                        target.screenshot(path=str(args.output / name), animations='disabled')
                    page.screenshot(path=str(args.review_output / ('full-' + name)),
                                    full_page=True, animations='disabled')
                    captures[name] = {'title': title, 'route': route,
                                      'capture': selector or 'viewport',
                                      'source': 'synthetic', 'model_answer': False,
                                      'viewport': page.viewport_size,
                                      'trim_children': trim_children}
                    page.set_viewport_size({'width': 390, 'height': 1000})
                    settle()
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), name
                    assert_panel_text_insets(page, 'narrow-' + name)
                    page.screenshot(path=str(args.review_output / ('narrow-' + name)),
                                    full_page=True, animations='disabled')
                    page.set_viewport_size({'width': 1600, 'height': 900})
                    page.evaluate('window.scrollTo(0,0)')
                    checks.append(name + ': desktop and 390px layout checks')

                # Real API actions and measured pixels; no injected browser responses.
                for station in ('demo-a', 'demo-b'):
                    post(station, 'scenario', {'scenario': 'none', 'intensity': .8})
                    post(station, 'baseline', {'count': 20, 'note': 'PPT 素材：合成 PCB 正常参考'})
                    for _ in range(20):
                        post(station, 'capture', {'action': 'sample'})
                post('demo-a', 'scenario', {'scenario': 'focus_change', 'intensity': .8})
                for _ in range(8):
                    post('demo-a', 'capture', {'action': 'sample'})
                post('demo-a', 'capture', {'action': 'bookmark'})
                post('demo-b', 'scenario', {'scenario': 'light_fade', 'intensity': .5})
                for _ in range(5):
                    post('demo-b', 'capture', {'action': 'sample'})
                post('demo-b', 'capture', {'action': 'bookmark'})

                page.goto(station_url + '/#monitor')
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                expect(page.locator('.observation-status')).to_have_text('光学变化')
                page.set_viewport_size({'width': 1600, 'height': 1100})
                capture('01-monitor.png', '监测工作台', 'demo-a/#monitor')
                page.goto(station_url + '/#baseline')
                expect(page.get_by_role('heading', name='基线与漂移', exact=True)).to_be_visible()
                capture('02-baseline.png', '基线与漂移', 'demo-a/#baseline', '.baseline-layout > div', trim_children=True)

                page.goto(station_url + '/#review')
                expect(page.get_by_role('heading', name='测量事实', exact=True)).to_be_visible()
                page.get_by_label('复核记录', exact=True).fill(
                    '合成 PCB 软件失焦演示；已核对冻结图像与清晰度变化。现场根因与产品缺陷仍需独立证据。')
                page.get_by_role('button', name='记录人工复核', exact=True).click()
                expect(page.get_by_text('已记录：证据不足', exact=True)).to_be_visible()
                page.evaluate('window.scrollTo(0,0)')
                capture('03-review-evidence.png', '冻结事件与测量事实', 'demo-a/#review', '.review-evidence')
                expect(page.get_by_role('button', name='请求模型复核', exact=True)).to_be_disabled()
                capture('04-review-decision.png', '原因假设与人工结论', 'demo-a/#review', '.review-bottom')

                page.goto(station_url + '/#models')
                expect(page.get_by_role('heading', name='本地模型', exact=True)).to_be_visible()
                page.get_by_role('tab', name='模型部署', exact=True).click()
                expect(page.locator('.model-asset')).to_have_count(2)
                capture('05-model-deployment.png', '本地模型部署与设备', 'demo-a/#models → 模型部署', '.model-layout')

                # Stop is produced by three valid optical-change observations, not by a model.
                post('demo-a', 'line-control/policy', {
                    'enabled': True, 'consecutive_frames': 3, 'rule_types': ['optical']})
                for _ in range(3):
                    post('demo-a', 'capture', {'action': 'sample'})
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    state = page.request.get(station_url + '/api/state').json()
                    if state['line_control']['state'] == 'stopped':
                        break
                    page.wait_for_timeout(100)
                assert state['line_control']['state'] == 'stopped'
                page.goto(station_url + '/#monitor')
                expect(page.get_by_text('模拟已停线', exact=True)).to_be_visible()
                page.locator('.line-control-actions details').filter(has_text='最近命令与反馈').evaluate(
                    'element => element.open = true')
                capture('06-line-control.png', '模拟自动停线与人工复位', 'demo-a/#monitor',
                        '.panel:has(.line-control-body)')

                page.goto(url)
                expect(page.get_by_role('heading', name='工位总览', exact=True)).to_be_visible()
                expect(page.get_by_text('边缘已连接', exact=True)).to_have_count(2)
                capture('07-fleet-overview.png', '独立双工位总览', 'fleet/工位总览', '.fleet-grid')
                page.get_by_role('button', name='集中异常与待办', exact=True).click()
                expect(page.get_by_role('link', name='查看原始证据', exact=True).first).to_be_visible()
                capture('08-fleet-inbox.png', '跨工位集中待办', 'fleet/集中异常与待办', '.fleet-inbox-grid')
                page.get_by_role('link', name='查看原始证据', exact=True).first.click()
                expect(page.get_by_role('heading', name='事件复核', exact=True)).to_be_visible()
                expect(page.get_by_role('heading', name='测量事实', exact=True)).to_be_visible()
                checks.append('Fleet inbox links to actual station/session/event evidence')
                state = page.request.get(station_url + '/api/state').json()
                assert not state['model']['connected'] and not state['model']['owned']
                assert not state['model']['policy']['autostart']
                assert not state['running']
                if args.model_endpoint:
                    post('demo-a', 'model/connect', {'name': args.model_name, 'endpoint': args.model_endpoint})
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        state = page.request.get(station_url + '/api/state').json()
                        if state['model']['connected'] and not state['model']['operation']:
                            break
                        page.wait_for_timeout(200)
                    assert state['model']['connected'] and not state['model']['owned']
                    page.goto(station_url + '/#review')
                    expect(page.get_by_role('heading', name='测量事实', exact=True)).to_be_visible()
                    page.get_by_role('button', name='请求模型复核', exact=True).click()
                    page.wait_for_function('''() => {
                        const panel = document.querySelector('.review-bottom');
                        return panel && (panel.textContent.includes('竞争解释与验证')
                            || panel.querySelector('.notice.danger'));
                    }''', timeout=180000)
                    event_id = page.locator('.detail-heading .eyebrow').inner_text().split('#')[-1]
                    bundle = page.request.get(station_url + f'/api/sessions/{state["session"]}/incidents/{event_id}').json()
                    if bundle['reviews']:
                        review = bundle['reviews'][-1]['payload']
                        assert review['provenance'] == 'local_official_model'
                        assert review['snapshot'] == bundle['event']['payload']['snapshot']
                        assert review['inference']['runtime']['weight_sha256']
                        real_model = {'status': 'succeeded', 'model': args.model_name, 'event_id': int(event_id),
                                      'provenance': review['provenance'],
                                      'runtime': review['inference']['runtime'],
                                      'analysis': review['analysis'],
                                      'evidence_warnings': review['evidence_warnings']}
                    else:
                        real_model = {'status': 'failed', 'model': args.model_name, 'event_id': int(event_id),
                                      'visible_error': page.locator('.review-bottom .notice.danger').inner_text()}
                    capture('04-review-decision.png', '本地模型复核与人工结论',
                            'demo-a/#review', '.review-bottom')
                    captures['04-review-decision.png']['model_answer'] = real_model['status'] == 'succeeded'
                    checks.append('Optional model call preserves success or failure without retry; no runtime ownership taken')
                browser_version = browser.version
                browser.close()
        finally:
            operate(directory, 'stop')
        assert all(item['status'] == 'offline' for item in operate(directory, 'status')['profiles'])
    assert not errors, errors
    for name, capture in captures.items():
        path = args.output / name
        with Image.open(path) as image:
            capture['pixels'] = list(image.size)
        capture['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    inputs = [path for folder in ('frontend/src', 'frontend/public', 'frontend/dist')
              for path in (ROOT / folder).rglob('*') if path.is_file()]
    inputs.extend(ROOT / name for name in ('frontend/package.json', 'frontend/package-lock.json',
                  'scripts/capture_presentation_ui.py', 'src/api/app.py', 'src/fleet_demo.py'))
    report = {
        'format': 'spark-presentation-ui-v1',
        'captured_at': datetime.now(timezone.utc).isoformat(),
        'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'working_tree_dirty': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip()),
        'platform': platform.platform(), 'browser': 'Chrome', 'browser_version': browser_version,
        'viewport': {'width': 1600, 'height': 900, 'device_scale_factor': 1.5},
        'screenshots': captures, 'checks': checks, 'page_errors': errors,
        'real_model': real_model,
        'input_files': {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in sorted(inputs)},
        'scope': 'Actual React pages and real API operations on two same-host isolated synthetic stations. '
                 'No injected responses, camera, physical PLC or effect evaluation. '
                 'Optional real text inference is identified separately; stop feedback comes only from the software adapter.'}
    (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'screenshots': list(captures), 'page_errors': errors,
                      'controllers': 'all stopped'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
