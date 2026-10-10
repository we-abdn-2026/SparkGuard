"""Isolated operation guide and six-page browser checks; no model inference or camera."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import platform
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.app_runtime import start, stop
from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    errors = []; checks = []
    with tempfile.TemporaryDirectory(prefix='spark-delivery-') as temporary:
        receipt = Path(temporary)/'controller.json'
        try:
            running = start(receipt, port, Path(temporary)/'evidence.db')
            url = running['url']
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome', headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url+'/#settings')
                page.get_by_role('tab', name='操作引导', exact=True).click()
                guide = page.locator('.workflow-panel')
                expect(guide.get_by_role('list', name='完整操作流程')).to_be_visible()
                expect(guide.get_by_text('本地模型复核（可选）', exact=True)).to_be_visible()
                expect(guide).to_contain_text('模型未连接')
                guide.get_by_role('button', name='前往监测变化与留存事件').click()
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                page.get_by_role('button', name='标记待复核', exact=True).click()
                page.goto(url+'/#settings')
                page.get_by_role('tab', name='操作引导', exact=True).click()
                expect(guide).to_contain_text('本会话已留存 1 个事件')
                guide.get_by_role('button', name='前往记录人工核验').click()
                expect(page.get_by_role('heading', name='人工结论', exact=True)).to_be_visible()
                page.get_by_label('复核记录', exact=True).fill('合成流程检查：尚无真实工位证据。')
                page.get_by_role('button', name='记录人工复核', exact=True).click()
                expect(page.get_by_text('已记录：证据不足', exact=True)).to_be_visible()
                page.goto(url+'/#settings')
                page.get_by_role('tab', name='操作引导', exact=True).click()
                expect(guide).to_contain_text('当前事件均已有人工记录')
                guide.get_by_role('button', name='前往导出与备份证据').click()
                expect(page.get_by_role('tab', name='证据与维护')).to_have_attribute('aria-selected', 'true')
                with page.expect_download() as event:
                    page.get_by_role('link', name='导出会话证据', exact=True).click()
                event.value.save_as(args.output/'session.json')
                exported = json.loads((args.output/'session.json').read_bytes())
                assert not exported['truncated']
                assert any(x['kind']=='incident_assessment' for x in exported['events'])
                assert not any(x['kind']=='model_review' for x in exported['events'])
                checks.append('Guide navigation, human review without model, complete export and no invented model result')
                page.get_by_role('tab', name='操作引导', exact=True).click()
                page.route('**/api/workflow', lambda route: route.abort())
                page.reload()
                expect(page.get_by_role('alert').filter(has_text='读取操作引导失败')).to_be_visible()
                page.unroute('**/api/workflow')
                page.get_by_role('button', name='重试引导', exact=True).click()
                expect(guide.get_by_role('list', name='完整操作流程')).to_be_visible()
                checks.append('Guide failure visible and retry recovers')
                page.get_by_role('tab', name='采集与演示', exact=True).click()
                page.get_by_label('新批次名称', exact=True).fill('分区切换保留草稿')
                page.get_by_role('tab', name='样本与回放', exact=True).click()
                expect(page.get_by_role('heading', name='样本管理与回放', exact=True)).to_be_visible()
                page.get_by_role('tab', name='采集与演示', exact=True).click()
                expect(page.get_by_label('新批次名称', exact=True)).to_have_value('分区切换保留草稿')
                page.get_by_role('tab', name='采集与演示', exact=True).focus()
                page.keyboard.press('ArrowRight')
                expect(page.get_by_role('tab', name='样本与回放', exact=True)).to_be_focused()
                expect(page.get_by_role('tab', name='样本与回放', exact=True)).to_have_attribute('aria-selected', 'true')
                checks.append('Settings tabs retain form draft and support keyboard selection')
                page.goto(url+'/#monitor')
                page.get_by_label('趋势显示窗口').select_option('30')
                page.get_by_label('趋势纵轴范围').select_option('local')
                expect(page.get_by_text('局部纵轴放大变化；请结合数值判断，视觉幅度不代表异常程度。')).to_be_visible()
                frame = page.request.get(url+'/api/state').json()['frame_count']
                page.get_by_label('查看趋势采样帧').select_option(str(frame))
                expect(page.locator('.chart-footer')).to_contain_text(f'帧 {frame}')
                page.get_by_label('同步缩放', exact=True).fill('2')
                group = page.get_by_role('group', name='当前画面位置对照，放大后使用方向键移动')
                group.focus(); page.keyboard.press('ArrowRight')
                assert '55%' in group.locator('img').get_attribute('style')
                page.get_by_role('button', name='放大当前画面', exact=True).click()
                modal = page.get_by_role('dialog')
                expect(modal).to_be_visible()
                image = modal.locator('img').get_attribute('src')
                assert image.startswith('data:image/png;base64,')
                page.request.post(url+'/api/capture', data={'action':'sample'})
                page.wait_for_timeout(1200)
                assert modal.locator('img').get_attribute('src') == image
                page.keyboard.press('Tab')
                expect(modal.get_by_role('link', name='保存当前显示图像')).to_be_focused()
                page.keyboard.press('Tab')
                expect(modal.get_by_role('button', name='关闭图像')).to_be_focused()
                page.keyboard.press('Escape')
                expect(page.get_by_role('button', name='放大当前画面')).to_be_focused()
                checks.append('Trend window, local scale, keyboard frame selection and frozen image modal with focus containment')
                for width, size in [(1440, 'desktop'), (390, 'mobile')]:
                    page.set_viewport_size({'width': width, 'height': 1000})
                    for route, title in [('monitor', '监测工作台'), ('review', '事件复核'), ('baseline', '基线与漂移'),
                                         ('evaluation', '回放评估'), ('models', '本地模型'), ('settings', '设置与演示')]:
                        page.goto(url+'/#'+route)
                        expect(page.get_by_role('heading', name=title, exact=True)).to_be_visible()
                        page.wait_for_timeout(500)
                        page.evaluate('window.scrollTo(0,0)')
                        assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size, route)
                        if route == 'models':
                            expect(page.get_by_role('button',name='重启服务',exact=True)).to_be_disabled()
                            expect(page.get_by_role('button',name='停止本地服务',exact=True)).to_be_disabled()
                            for model_tab in ['日常运行','模型部署','视觉检测','维护诊断']:
                                page.get_by_role('tab',name=model_tab,exact=True).click()
                                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size,model_tab)
                                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                                page.screenshot(path=str(args.output/f'models-{model_tab}-{size}.png'), full_page=True, animations='disabled')
                            page.get_by_role('tab',name='模型部署',exact=True).click()
                            cards = page.locator('.model-asset')
                            expect(cards).to_have_count(2)
                            bounds = cards.evaluate_all('''cards => cards.map(card => {
                                const box = card.getBoundingClientRect();
                                const title = card.querySelector('h3').getBoundingClientRect();
                                const badge = card.querySelector('.badge').getBoundingClientRect();
                                return {left: box.left, top: box.top, bottom: box.bottom,
                                        titleLeft: title.left, titleRight: title.right,
                                        titleTop: title.top, titleBottom: title.bottom,
                                        badgeLeft: badge.left, badgeTop: badge.top};
                            })''')
                            assert all(x['titleLeft']-x['left'] >= 15 for x in bounds), (size,bounds)
                            assert bounds[1]['top']-bounds[0]['bottom'] >= 11, (size,bounds)
                            assert abs(bounds[0]['titleLeft']-bounds[1]['titleLeft']) < 1, (size,bounds)
                            assert all(x['badgeLeft'] >= x['titleRight']+7
                                       or x['badgeTop'] >= x['titleBottom'] for x in bounds), (size,bounds)
                            expect(cards.first.get_by_text('当前配置',exact=True)).to_be_visible()
                            cards.first.locator('summary').click()
                            expect(cards.first.locator('.model-path')).to_be_visible()
                            cards.first.locator('summary').click()
                            cards.nth(1).get_by_role('button',name='选择此模型',exact=True).click()
                            expect(cards.nth(1).get_by_role('button',name='已选为准备对象',exact=True)).to_have_attribute('aria-pressed','true')
                            expect(cards.first.get_by_text('当前配置',exact=True)).to_be_visible()
                            page.get_by_role('button',name='前往日常运行 · 保存与启动',exact=True).click()
                            expect(page.get_by_label('模型名称',exact=True)).to_have_value('spark-drift:4b-q4')
                            expect(page.get_by_role('button',name='启动本地服务',exact=True)).to_be_disabled()
                            page.get_by_label('模型名称',exact=True).select_option('spark-drift:1.7b-q4')
                        page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                        page.screenshot(path=str(args.output/f'{route}-{size}.png'), full_page=True, animations='disabled')
                        if route == 'settings':
                            for tab in ['操作引导','采集与演示','样本与回放','证据与维护']:
                                page.get_by_role('tab', name=tab, exact=True).click()
                                page.wait_for_timeout(300)
                                page.evaluate('window.scrollTo(0,0)')
                                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size,tab)
                                page.screenshot(path=str(args.output/f'settings-{tab}-{size}.png'), full_page=True, animations='disabled')
                page.set_viewport_size({'width': 1440, 'height': 1000})
                def model_fixture(route, request):
                    response = route.fetch(); data = response.json()
                    data['model'].update(operation='prepare', pending=False,
                        progress={'phase':'布局验证下载进度','completed_bytes':50,'total_bytes':100})
                    route.fulfill(response=response, json=data)
                page.route('**/api/state*', model_fixture)
                page.goto(url+'/#models')
                expect(page.get_by_text('布局验证下载进度 · 50%', exact=True)).to_be_visible()
                expect(page.get_by_role('button',name='取消操作',exact=True)).to_be_visible()
                expect(page.get_by_label('模型名称',exact=True)).to_be_disabled()
                page.get_by_role('tab',name='维护诊断',exact=True).click()
                expect(page.get_by_text('布局验证下载进度 · 50%', exact=True)).to_be_visible()
                page.unroute('**/api/state*',model_fixture)
                def failed_fixture(route, request):
                    response = route.fetch(); data = response.json()
                    data['model'].update(operation=None, connected=False,
                        fault={'message':'布局验证服务故障','remedy':'请核验连接','impact':'复核不可用','detail':'fixture'})
                    route.fulfill(response=response, json=data)
                page.route('**/api/state*',failed_fixture)
                page.reload()
                expect(page.get_by_role('alert').filter(has_text='布局验证服务故障')).to_be_visible()
                page.get_by_role('tab',name='模型部署',exact=True).click()
                expect(page.get_by_role('alert').filter(has_text='布局验证服务故障')).to_be_visible()
                page.unroute('**/api/state*',failed_fixture)
                page.reload()
                page.get_by_role('tab',name='日常运行',exact=True).click()
                checks.append('Display fixtures: busy progress and cancel remain visible across tabs; failure stays visible during deployment')
                checks.append('Model task tabs preserve draft selection, separate configured and candidate identity, and keep unsafe service actions disabled')
                checks.append('Six pages at desktop and 390px without document overflow')
                checks.append('Model asset titles inset and aligned, cards separated, badges do not overlap, source disclosure works at both widths')
                page.set_viewport_size({'width': 1440, 'height': 1000})
                page.request.post(url+'/api/scenario', data={'scenario': 'focus_change', 'intensity': .8})
                page.request.post(url+'/api/capture', data={'action': 'sample'})
                page.goto(url+'/#monitor')
                page.get_by_role('button', name='重置对照', exact=True).click()
                page.get_by_label('趋势纵轴范围').select_option('zero')
                expect(page.locator('.observation-status')).to_have_text('光学变化')
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                page.screenshot(path=str(args.output/'monitor.png'), animations='disabled')
                page.goto(url+'/#review')
                page.locator('.event-card').first.click()
                expect(page.get_by_role('heading',name='测量事实',exact=True)).to_be_visible()
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                page.screenshot(path=str(args.output/'review.png'), animations='disabled')
                checks.append('Current React documentation captures use measured synthetic blur, without a model answer')
                browser_version = browser.version
                browser.close()
        finally: stop(receipt, port)
    inputs = [p for folder in ('frontend/src', 'frontend/public')
              for p in (ROOT/folder).rglob('*') if p.is_file()]
    inputs.extend(ROOT/name for name in ('frontend/package.json', 'frontend/package-lock.json',
                  'frontend/index.html', 'frontend/tsconfig.json', 'frontend/vite.config.ts'))
    files = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(inputs) if p.is_file() and p.suffix != '.tsbuildinfo'}
    screenshots = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(args.output.glob('*.png'))}
    report = {'format': 'spark-delivery-ui-v1', 'observed': time.time(), 'platform': platform.platform(),
              'browser': 'Chrome', 'browser_version': browser_version,
              'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'working_tree_dirty': subprocess.run(['git','diff','--quiet'],cwd=ROOT).returncode != 0,
              'checks': checks, 'page_errors': errors, 'frontend_files': files, 'screenshots': screenshots,
              'scope': 'Isolated synthetic browser and lifecycle checks; no real model, camera or effect evaluation.'}
    (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False))
    return 1 if errors else 0


if __name__ == '__main__': raise SystemExit(main())
