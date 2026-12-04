"""Profile navigation, physical endpoint isolation and offline replay browser checks."""
import argparse
import json
from pathlib import Path
import socket
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.app_runtime import start, stop
from create_demo_dataset import create_demo
from test_delivery_ui import assert_panel_text_insets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=['chrome', 'chromium', 'firefox'], default='chrome')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    errors = []
    checks = []
    with tempfile.TemporaryDirectory(prefix='spark-profile-browser-') as temporary, sync_playwright() as pw:
        root = Path(temporary)
        browser = (pw.firefox.launch(headless=True) if args.browser == 'firefox' else
                   pw.chromium.launch(channel='chrome' if args.browser == 'chrome' else None, headless=True))
        try:
            for profile in ('edge', 'lab'):
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1', 0))
                    port = probe.getsockname()[1]
                receipt = root/profile/'controller.json'
                try:
                    running = start(receipt, port, root/profile/'db'/'evidence.db', profile=profile)
                    url = running['url']
                    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    missing = []
                    page.on('response', lambda response: missing.append((response.status, response.url))
                            if '/api/' in response.url and response.status in (404, 405) else None)
                    page.goto(url)
                    default_title = '监测工作台' if profile == 'edge' else '回放评估'
                    expect(page.get_by_role('heading', name=default_title, exact=True)).to_be_visible()
                    if profile == 'edge':
                        expect(page.get_by_role('button', name='回放评估', exact=True)).to_have_count(0)
                        page.goto(url+'/#evaluation')
                        expect(page).to_have_url(url+'/#monitor')
                        page.goto(url+'/#settings/data')
                        expect(page.get_by_role('heading', name='跨批次数据集编排', exact=True)).to_have_count(0)
                    else:
                        expect(page.get_by_role('button', name='监测工作台', exact=True)).to_have_count(0)
                        expect(page.get_by_role('button', name='本地模型', exact=True)).to_have_count(0)
                        for forbidden in ('monitor', 'models/runtime'):
                            page.goto(url+'/#'+forbidden)
                            expect(page).to_have_url(url+'/#evaluation')
                        page.goto(url+'/#settings/capture')
                        expect(page.get_by_role('tab', name='样本与回放', exact=True)).to_have_attribute('aria-selected', 'true')
                        expect(page.get_by_role('heading', name='采集预检与样本留存', exact=True)).to_have_count(0)
                        expect(page.get_by_role('tab')).to_have_count(1)
                        for absent in ('本地视觉检测', '环境与部署帮助', '证据存储与备份', '账号与操作记录'):
                            expect(page.get_by_role('heading', name=absent, exact=True)).to_have_count(0)
                        expect(page.get_by_role('link', name='配置视觉检测', exact=True)).to_have_count(0)
                        for unavailable_section in ('vision', 'maintenance'):
                            page.goto(url+'/#settings/'+unavailable_section)
                            expect(page).to_have_url(url+'/#settings/data')
                        manifest = create_demo(root/'demo')
                        page.get_by_label('数据集清单路径', exact=True).fill(str(manifest))
                        page.get_by_role('button', name='导入数据集', exact=True).click()
                        expect(page.get_by_role('heading', name='PCB 合成回放示例', exact=True)).to_be_visible()
                        page.get_by_role('button', name='建立回放', exact=True).click()
                        expect(page.get_by_test_id('replay-progress')).to_contain_text('0/30')
                        page.get_by_role('button', name='回放下一帧', exact=True).click()
                        expect(page.get_by_test_id('replay-progress')).to_contain_text('1/30')
                        expect(page.get_by_role('button', name='连续回放', exact=True)).to_have_count(0)
                    if profile == 'edge':
                        page.goto(url+'/#models/vision')
                        expect(page).to_have_url(url+'/#settings/vision')
                        expect(page.get_by_role('tab', name='视觉检测', exact=True)).to_have_attribute('aria-selected', 'true')
                        expect(page.get_by_role('tab')).to_have_count(5)
                    routes = [('baseline','基线与漂移'),('review','事件复核'),('settings/data','采集与维护')]
                    if profile == 'lab': routes += [('evaluation','回放评估')]
                    else: routes += [('monitor','监测工作台'),('models/runtime','本地模型'),('models/deployment','本地模型'),('models/maintenance','本地模型'),('settings/vision','采集与维护'),('settings/capture','采集与维护'),('settings/guide','采集与维护'),('settings/maintenance','采集与维护')]
                    for width in (1440, 390):
                        page.set_viewport_size({'width': width, 'height': 1000})
                        for route, title in routes:
                            page.goto(url+'/#'+route)
                            expect(page.get_by_role('heading', name=title, exact=True)).to_be_visible()
                            page.wait_for_timeout(500)
                            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (profile, route, width)
                            assert_panel_text_insets(page, (profile, route, width))
                            page.evaluate('document.fonts.ready')
                            page.screenshot(path=str(args.output/f'{profile}-{route.replace("/", "-")}-{width}.png'), full_page=True, animations='disabled')
                    page.wait_for_timeout(1200)
                    assert not missing, (profile, missing)
                    checks.append(f'{profile}: valid default, forbidden hash clamp, available panels at 1440/390px, no unavailable endpoint requests')
                    page.close()
                finally:
                    stop(receipt, port)
        finally:
            browser.close()
    assert not errors, errors
    report = {'browser': args.browser, 'checks': checks, 'page_errors': errors,
              'scope': 'Temporary Edge/Lab databases, synthetic offline replay; no camera, PLC or model service.'}
    (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
