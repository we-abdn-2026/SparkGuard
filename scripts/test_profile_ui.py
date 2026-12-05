"""Single-port Production/Lab isolation, scoped requests, RBAC and layout checks."""
import argparse
import json
from pathlib import Path
import socket
import sys
import tempfile

from ui_browser import BROWSERS, launch_browser

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.app_runtime import start, stop
from src.remote_identity import IdentityStore, UserDraft
from create_demo_dataset import create_demo
from test_delivery_ui import assert_panel_text_insets


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=BROWSERS, default='chrome')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    errors, checks = [], []
    with tempfile.TemporaryDirectory(prefix='spark-workspace-browser-') as temporary, sync_playwright() as pw:
        root = Path(temporary)
        browser = launch_browser(pw, args.browser)
        port = free_port()
        receipt = root/'controller.json'
        try:
            url = start(receipt, port, root/'evidence.db')['url']
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.on('pageerror', lambda error: errors.append(str(error)))
            failures = []
            page.on('response', lambda response: failures.append((response.status, response.url))
                    if '/api/' in response.url and response.status in (404, 405) else None)
            page.goto(url)
            expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
            assert page.request.get(url+'/api/access').json()['capabilities']['lab']
            page.get_by_role('button', name='研发实验台', exact=True).click()
            expect(page).to_have_url(url+'/#lab/datasets')
            before = page.request.get(url+'/api/state').json()
            assert page.request.post(url+'/api/capture', data={'action': 'start'}).ok
            manifest = create_demo(root/'demo')
            page.get_by_label('数据集清单路径', exact=True).fill(str(manifest))
            page.get_by_role('button', name='导入数据集', exact=True).click()
            expect(page.get_by_role('heading', name='PCB 合成回放示例', exact=True)).to_be_visible()
            page.get_by_role('button', name='建立回放', exact=True).click()
            expect(page.get_by_test_id('replay-progress')).to_contain_text('0/30')
            page.get_by_role('button', name='回放下一帧', exact=True).click()
            expect(page.get_by_test_id('replay-progress')).to_contain_text('1/30')
            page.get_by_role('button', name='连续回放', exact=True).click()
            expect(page.get_by_role('button', name='暂停回放', exact=True)).to_be_visible()
            page.get_by_role('button', name='暂停回放', exact=True).click()
            expect(page.get_by_role('button', name='连续回放', exact=True)).to_be_visible()
            for _ in range(15):
                assert page.request.post(url+'/api/lab/replay/step').ok
            after = page.request.get(url+'/api/state').json()
            assert after['running'] and after['frame_count'] >= before['frame_count']
            assert (after['source'], after['session'], after['baseline']) == (before['source'], before['session'], before['baseline'])
            assert page.request.post(url+'/api/capture', data={'action': 'pause'}).ok
            assert (root/'evidence-lab'/'lab.db').is_file()
            with page.expect_download() as exported:
                page.get_by_role('link', name='导出回放结果', exact=True).click()
            assert '/api/lab/replay/export' in exported.value.url
            # Configure streaming forecasting & live upstream inspection stream through UI forms.
            page.goto(url+'/#monitor')
            expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
            page.get_by_role('button', name='配置预测', exact=True).click()
            expect(page.get_by_label('预测时间桶宽', exact=True)).to_be_visible()
            for width in (1440, 390):
                page.set_viewport_size({'width': width, 'height': 1000})
                page.wait_for_timeout(200)
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), ('forecast-config', width)
                assert_panel_text_insets(page, ('forecast-config', width))
                page.screenshot(path=str(args.output/f'monitor-forecast-config-{width}.png'), full_page=True, animations='disabled')
            page.set_viewport_size({'width': 1440, 'height': 1000})
            page.get_by_label('预测时间桶宽', exact=True).select_option('30')
            page.get_by_label('预测引擎', exact=True).select_option('plugin')
            page.get_by_label('预测插件超时', exact=True).fill('1.5')
            page.get_by_label('启用残差偏差适配', exact=True).uncheck()
            page.get_by_label('启用滚动保形校准', exact=True).uncheck()
            page.get_by_role('button', name='保存预测配置', exact=True).click()
            expect(page.locator('.forecast-config-disclosure > summary')).to_contain_text('桶宽 30s · 插件 kalman_holt_subprocess_v1 · 适配关 / 保形关')
            fc_saved = page.request.get(url+'/api/forecasting').json()['config']
            assert fc_saved['bucket_seconds'] == 30
            assert fc_saved['forecaster'] == 'plugin'
            assert fc_saved['plugin_id'] == 'kalman_holt_subprocess_v1'
            assert fc_saved['enable_adaptation'] is False
            assert fc_saved['enable_conformal'] is False

            page.goto(url+'/#settings/vision')
            expect(page.get_by_role('button', name='连接实时流', exact=True)).to_be_disabled()
            page.get_by_label('实时流标识', exact=True).fill('line-a-aoi-01')
            page.get_by_label('实时流产生器名称', exact=True).fill('AOI-Upstream')
            page.get_by_label('实时流产生器版本', exact=True).fill('1.2.0')
            page.get_by_label('实时流分数语义', exact=True).select_option('anomaly_score')
            page.get_by_label('实时流异常判定阈值', exact=True).fill('0.65')
            page.get_by_label('实时流队列容量', exact=True).fill('128')
            page.get_by_label('实时流结果有效期', exact=True).fill('6')
            page.get_by_label('实时流单帧等待时限', exact=True).fill('1.2')
            for width in (1440, 390):
                page.set_viewport_size({'width': width, 'height': 1000})
                page.wait_for_timeout(200)
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), ('stream-config', width)
                assert_panel_text_insets(page, ('stream-config', width))
                page.screenshot(path=str(args.output/f'settings-stream-config-{width}.png'), full_page=True, animations='disabled')
            page.set_viewport_size({'width': 1440, 'height': 1000})
            page.get_by_role('button', name='保存实时流配置', exact=True).click()
            expect(page.get_by_text('待显式连接', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='连接实时流', exact=True)).to_be_enabled()
            expect(page.get_by_text('AOI-Upstream · v1.2.0 · 异常分数 > 0.65', exact=True)).to_be_visible()
            st_saved = page.request.get(url+'/api/inspection-stream').json()
            assert st_saved['stream_id'] == 'line-a-aoi-01'
            assert st_saved['config']['queue_capacity'] == 128
            assert st_saved['config']['result_ttl_seconds'] == 6.0
            assert st_saved['config']['frame_wait_seconds'] == 1.2
            page.goto(url+'/#lab/baseline')
            expect(page.get_by_role('heading', name='实验基线', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='建立新基线', exact=True)).to_have_count(0)
            page.goto(url+'/#lab/review')
            expect(page.get_by_role('heading', name='实验事件', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='记录人工复核', exact=True)).to_have_count(0)
            expect(page.get_by_role('button', name='请求模型复核', exact=True)).to_have_count(0)
            for old, new in [('evaluation', 'lab/evaluation'), ('settings/data', 'lab/datasets'), ('models/vision', 'settings/vision')]:
                page.goto(url+'/#'+old)
                expect(page).to_have_url(url+'/#'+new)
            routes = [('monitor', '监测工作台'), ('review', '事件复核'), ('baseline', '基线与漂移')]
            routes += [(f'models/{section}', '本地模型') for section in ('runtime', 'deployment', 'maintenance')]
            routes += [(f'settings/{section}', '采集与维护') for section in ('guide', 'capture', 'vision', 'stream', 'maintenance')]
            routes += [('lab/datasets', '样本与回放'), ('lab/composition', '数据集编排'),
                       ('lab/evaluation', '回放评估'), ('lab/evaluation/forecasting', '回放评估'),
                       ('lab/study', '复核研究'), ('lab/baseline', '实验基线'), ('lab/review', '实验事件')]
            for width in (1440, 390):
                page.set_viewport_size({'width': width, 'height': 1000})
                for route, title in routes:
                    page.goto(url+'/#'+route)
                    expect(page.get_by_role('heading', name=title, exact=True)).to_be_visible()
                    page.wait_for_timeout(350)
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (route, width)
                    assert_panel_text_insets(page, (route, width))
                    expect(page.locator('.app-footer, .eyebrow, .runtime-boundary, .page-heading p')).to_have_count(0)
                    page.evaluate('document.fonts.ready')
                    page.screenshot(path=str(args.output/f'{route.replace("/", "-")}-{width}.png'), full_page=True, animations='disabled')
            assert not failures, failures
            checks.append('One listener: shared datasets, independent live capture and replay, scoped images/export, read-only Lab baseline/events, legacy hashes and all sections at 1440/390px')
        finally:
            stop(receipt, port)
        # Direct remote accounts must enforce the same restriction before routing.
        port = free_port()
        receipt = root/'remote-controller.json'
        accounts = root/'accounts.db'
        identity = IdentityStore(accounts)
        password = 'workspace-browser-password'
        for role in ('admin', 'viewer', 'operator'):
            identity.save_user(UserDraft(username=role, password=password, role=role))
        key = root/'key'
        key.write_text('k'*48)
        remote = {'mode': 'edge', 'host': '127.0.0.1', 'origin': f'http://127.0.0.1:{port}',
                  'token_file': str(key), 'station_id': 'fixture', 'accounts': str(accounts)}
        try:
            url = start(receipt, port, root/'remote'/'evidence.db', profile='edge', remote_config=remote)['url']
            for role in ('admin', 'viewer', 'operator'):
                page.context.clear_cookies()
                page.set_viewport_size({'width': 390, 'height': 1000})
                page.goto(url)
                page.get_by_label('账号名称', exact=True).fill(role)
                page.get_by_label('登录密码', exact=True).fill(password)
                page.get_by_role('button', name='登录工作空间', exact=True).click()
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                assert page.request.get(url+'/api/access').json()['capabilities']['lab'] is (role == 'admin')
                page.goto(url+'/#lab/datasets')
                if role == 'admin':
                    expect(page.get_by_role('heading', name='样本与回放', exact=True)).to_be_visible()
                    assert page.request.get(url+'/api/lab/state').ok
                else:
                    expect(page).to_have_url(url+'/#monitor')
                    expect(page.get_by_role('button', name='研发实验台', exact=True)).to_have_count(0)
                    assert page.request.get(url+'/api/lab/state').status == 403
                    assert page.request.post(url+'/api/lab/replay', data={}).status == 403
                    page.get_by_role('button', name='时序预测', exact=True).click()
                    page.locator('.forecast-config-disclosure > summary').click()
                    expect(page.get_by_role('button', name='保存预测配置', exact=True)).to_be_disabled()
                    page.goto(url+'/#settings/vision')
                    expect(page.get_by_role('button', name='保存实时流配置', exact=True)).to_be_disabled()
                    page.goto(url+'/#monitor')
                assert_panel_text_insets(page, ('remote', role))
                page.screenshot(path=str(args.output/f'remote-{role}-390.png'), full_page=True)
            checks.append('Direct remote admin can enter Lab; viewer/operator hash replacement, missing switch and HTTP 403')
        finally:
            stop(receipt, port)
            browser.close()
    assert not errors, errors
    report = {'browser': args.browser, 'checks': checks, 'page_errors': errors,
              'scope': 'Temporary databases and synthetic pixels; no camera, PLC or model service.'}
    (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
