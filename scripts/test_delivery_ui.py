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



def assert_panel_text_insets(page, context):
    violations = page.locator('.panel').evaluate_all('''panels => panels.flatMap(panel => {
        if (!panel.getClientRects().length) return [];
        const box = panel.getBoundingClientRect();
        const walker = document.createTreeWalker(panel, NodeFilter.SHOW_TEXT);
        const errors = [];
        while (walker.nextNode()) {
            const text = walker.currentNode;
            if (!text.textContent.trim() || text.parentElement.closest('pre, svg, [hidden], .table-scroll, .evaluation-table-wrap')) continue;
            const range = document.createRange(); range.selectNodeContents(text);
            for (const r of range.getClientRects()) {
                if (r.width && (r.left-box.left < 12 || box.right-r.right < 12)) {
                    errors.push({panel:panel.querySelector('h2')?.textContent,text:text.textContent.trim().slice(0,70),left:r.left-box.left,right:box.right-r.right});
                }
            }
        }
        return errors;
    })''')
    assert not violations, (context, violations)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--screenshots', choices=['monitor', 'all', 'none'], default='monitor')
    parser.add_argument('--browser', choices=['chrome', 'chromium', 'firefox'], default='chrome')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    errors = []; checks = []
    def capture(page, **options):
        name = Path(options['path']).name
        if args.screenshots == 'all' or (args.screenshots == 'monitor' and name in ('monitor.png', 'monitor-mobile.png')):
            # Let viewport changes reach Chrome's compositor before full-page capture.
            page.evaluate('document.fonts.ready')
            page.wait_for_timeout(300)
            page.screenshot(**options)
    with tempfile.TemporaryDirectory(prefix='spark-delivery-') as temporary:
        receipt = Path(temporary)/'controller.json'
        try:
            running = start(receipt, port, Path(temporary)/'evidence.db')
            url = running['url']
            with sync_playwright() as pw:
                browser = (pw.firefox.launch(headless=True) if args.browser == 'firefox' else
                           pw.chromium.launch(channel='chrome' if args.browser == 'chrome' else None, headless=True))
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
                event = next(x for x in exported['events'] if x['kind'] == 'incident')
                deep_link = f"#review?event={event['id']}&session={exported['session']}"
                page.goto(url+'/'+deep_link)
                expect(page.get_by_role('heading',name='人工结论',exact=True)).to_be_visible()
                page.get_by_label('复核记录',exact=True).fill('深链接刷新保留的独立复核草稿')
                page.reload()
                expect(page).to_have_url(url+'/'+deep_link)
                expect(page.get_by_label('复核记录',exact=True)).to_have_value('深链接刷新保留的独立复核草稿')
                page.goto(url+'/#settings/guide')
                checks.append('Guide navigation, human review without model, complete export and no invented model result')
                page.get_by_role('tab', name='操作引导', exact=True).click()
                page.route('**/api/workflow', lambda route: route.abort())
                page.reload()
                expect(page.get_by_role('alert').filter(has_text='读取操作引导失败')).to_be_visible()
                page.unroute('**/api/workflow')
                page.get_by_role('button', name='重试引导', exact=True).click()
                expect(guide.get_by_role('list', name='完整操作流程')).to_be_visible()
                checks.append('Guide failure visible and retry recovers')
                page.get_by_role('tab', name='采集准备', exact=True).click()
                page.get_by_label('新批次名称', exact=True).fill('分区切换保留草稿')
                page.get_by_role('tab', name='样本与回放', exact=True).click()
                expect(page.get_by_role('heading', name='样本管理与回放', exact=True)).to_be_visible()
                page.get_by_role('tab', name='采集准备', exact=True).click()
                expect(page.get_by_label('新批次名称', exact=True)).to_have_value('分区切换保留草稿')
                page.get_by_role('tab', name='采集准备', exact=True).focus()
                page.keyboard.press('ArrowRight')
                expect(page.get_by_role('tab', name='视觉检测', exact=True)).to_be_focused()
                expect(page.get_by_role('tab', name='视觉检测', exact=True)).to_have_attribute('aria-selected', 'true')
                page.keyboard.press('ArrowRight')
                expect(page.get_by_role('tab', name='样本与回放', exact=True)).to_be_focused()
                expect(page.get_by_role('tab', name='样本与回放', exact=True)).to_have_attribute('aria-selected', 'true')
                assert page.url.endswith('#settings/data')
                page.go_back()
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                page.go_back()
                expect(page.get_by_role('tab',name='采集准备',exact=True)).to_have_attribute('aria-selected','true')
                expect(page.get_by_label('新批次名称',exact=True)).to_have_value('分区切换保留草稿')
                page.go_forward()
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                page.go_forward()
                expect(page.get_by_role('tab',name='样本与回放',exact=True)).to_have_attribute('aria-selected','true')
                page.reload()
                expect(page.get_by_role('heading',name='样本管理与回放',exact=True)).to_be_visible()
                page.goto(url+'/#evaluation')
                page.get_by_role('link',name='进入样本管理',exact=True).click()
                expect(page.get_by_role('tab',name='样本与回放',exact=True)).to_have_attribute('aria-selected','true')
                assert page.url.endswith('#settings/data')
                page.goto(url+'/#settings/guide')
                guide.get_by_role('button',name='前往准备数据与取景',exact=True).click()
                expect(page.get_by_role('tab',name='采集准备',exact=True)).to_have_attribute('aria-selected','true')
                page.locator('summary').filter(has_text='软件扰动演示').click()
                page.get_by_label('演示场景',exact=True).select_option('focus_change')
                page.get_by_role('tab',name='样本与回放',exact=True).click()
                page.get_by_role('tab',name='采集准备',exact=True).click()
                expect(page.get_by_label('演示场景',exact=True)).to_have_value('focus_change')
                page.get_by_label('演示场景',exact=True).select_option('none')
                page.locator('summary').filter(has_text='软件扰动演示').click()
                checks.append('Explicit section routes survive reload/back/forward; evaluation and guide open their intended tasks; demo draft retained without applying changes')
                checks.append('Settings tabs retain form draft and support keyboard selection')
                page.goto(url+'/#monitor')
                page.get_by_label('趋势显示窗口').select_option('30')
                page.get_by_label('趋势纵轴范围').select_option('local')
                expect(page.get_by_text('局部纵轴放大变化；请结合数值判断，视觉幅度不代表异常程度。')).to_be_visible()
                frame = page.request.get(url+'/api/state').json()['frame_count']
                page.get_by_label('查看趋势采样帧').select_option(str(frame))
                expect(page.locator('.chart-footer')).to_contain_text(f'帧 {frame}')
                expect(page.get_by_label('当前查看范围')).to_contain_text(f'历史测量 · 帧 {frame}')
                expect(page.get_by_role('button',name='标记待复核',exact=True)).to_be_disabled()
                expect(page.get_by_role('group',name='选中帧留存位置对照，放大后使用方向键移动')).to_be_visible()
                frozen_source = page.get_by_role('group',name='选中帧留存位置对照，放大后使用方向键移动').locator('img').get_attribute('src')
                assert frozen_source.startswith('data:image/png;base64,')
                page.request.post(url+'/api/capture',data={'action':'sample'})
                page.wait_for_timeout(1200)
                assert page.get_by_role('group',name='选中帧留存位置对照，放大后使用方向键移动').locator('img').get_attribute('src') == frozen_source
                expect(page.get_by_test_id('frame-count')).to_have_text(str(frame))
                newer = page.request.get(url+'/api/state').json()['frame_count']
                page.get_by_label('查看趋势采样帧').select_option(str(newer))
                expect(page.get_by_text('此帧未留存图像。历史测量仍可查看。',exact=True)).to_be_visible()
                assert not page.locator('.monitor-main .image-view img').count()
                page.get_by_role('button',name='返回当前采样',exact=True).click()
                expect(page.get_by_role('button',name='标记待复核',exact=True)).to_be_enabled()
                page.route('**/api/sessions/*/incidents?frame=*', lambda route: route.abort())
                page.get_by_label('查看趋势采样帧').select_option(str(frame))
                expect(page.get_by_role('alert').filter(has_text='关联查询失败')).to_be_visible()
                page.unroute('**/api/sessions/*/incidents?frame=*')
                page.get_by_role('button',name='重试关联查询',exact=True).click()
                expect(page.get_by_role('group',name='选中帧留存位置对照，放大后使用方向键移动')).to_be_visible()
                linked_events = page.request.get(url+f'/api/sessions/{exported["session"]}/incidents?frame={frame}').json()
                event_id = linked_events[0]['id']
                page.get_by_role('button',name='返回当前采样',exact=True).click()
                page.route(f'**/api/sessions/*/incidents/{event_id}',lambda route:route.abort())
                page.get_by_label('查看趋势采样帧').select_option(str(frame))
                expect(page.get_by_role('alert').filter(has_text='读取事件证据失败')).to_be_visible()
                page.unroute(f'**/api/sessions/*/incidents/{event_id}')
                page.get_by_role('button',name='重试事件证据',exact=True).click()
                expect(page.get_by_role('group',name='选中帧留存位置对照，放大后使用方向键移动')).to_be_visible()
                assert_panel_text_insets(page, 'selected frame')
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                capture(page, path=str(args.output/'monitor-selected-desktop.png'),full_page=True,animations='disabled')
                page.set_viewport_size({'width':390,'height':1000})
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                assert_panel_text_insets(page, 'selected frame mobile')
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                capture(page, path=str(args.output/'monitor-selected-mobile.png'),full_page=True,animations='disabled')
                page.set_viewport_size({'width':1440,'height':1000})
                page.get_by_role('button',name='进入事件复核',exact=True).click()
                expect(page.get_by_role('heading',name='测量事实',exact=True)).to_be_visible()
                page.goto(url+'/#monitor')
                checks.append('Historical event lookup and detail failures stay visible and retry; selected evidence opens the exact review')
                checks.append('Selected frame synchronizes metrics and frozen event image; later sampling preserves selection, unsaved frames show no substitute image; return to current restores bookmark')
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
                                         ('evaluation', '回放评估'), ('models', '本地模型'), ('settings', '采集与维护')]:
                        page.goto(url+'/#'+route)
                        expect(page.get_by_role('heading', name=title, exact=True)).to_be_visible()
                        page.wait_for_timeout(500)
                        page.evaluate('window.scrollTo(0,0)')
                        assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size, route)
                        if route == 'evaluation':
                            page.locator('summary').filter(has_text='复核实验与人工评分').click()
                            expect(page.get_by_role('heading',name='模型复核评估',exact=True)).to_be_visible()
                            assert_panel_text_insets(page, (size,'expanded review experiment'))
                            page.locator('summary').filter(has_text='复核实验与人工评分').click()
                        if route == 'baseline' and size == 'mobile':
                            table = page.get_by_role('region',name='基线与最新测量对照表',exact=True)
                            expect(table).to_be_visible()
                            assert table.evaluate('node => node.scrollWidth > node.clientWidth')
                            table.focus(); page.keyboard.press('ArrowRight'); page.wait_for_timeout(300)
                            assert table.evaluate('node => node.scrollLeft > 0')
                            table.evaluate('node => node.scrollLeft = 0')
                        if route == 'models':
                            expect(page.get_by_role('tab')).to_have_count(3)
                            expect(page.get_by_role('heading', name='环境与部署帮助', exact=True)).to_have_count(0)
                            expect(page.locator('#models-panel-vision')).to_have_count(0)
                            expect(page.get_by_role('button',name='重启服务',exact=True)).to_be_disabled()
                            expect(page.get_by_role('button',name='停止本地服务',exact=True)).to_be_disabled()
                            for model_tab, model_section in [('日常运行','runtime'),('模型部署','deployment'),('维护诊断','maintenance')]:
                                page.get_by_role('tab',name=model_tab,exact=True).click()
                                assert page.url.endswith('#models/'+model_section)
                                page.reload()
                                expect(page.get_by_role('tab',name=model_tab,exact=True)).to_have_attribute('aria-selected','true')
                                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size,model_tab)
                                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                                assert_panel_text_insets(page, (size,model_tab))
                                inset_errors = page.locator('.model-content .panel, .model-device .panel').evaluate_all('''panels => panels.flatMap(panel => {
                                    if (!panel.getClientRects().length) return [];
                                    const box = panel.getBoundingClientRect();
                                    const nodes = panel.querySelectorAll(':scope > p, :scope > details, :scope > label, :scope > button, :scope > a, :scope > .badge, :scope > .actions');
                                    return [...nodes].filter(node => node.getClientRects().length).flatMap(node => {
                                        const r = node.getBoundingClientRect();
                                        return r.left - box.left < 16 || box.right - r.right < 16
                                            ? [{text: node.textContent.slice(0,80), insetLeft:r.left-box.left,insetRight:box.right-r.right}] : [];
                                    });
                                })''')
                                assert not inset_errors, (size,model_tab,inset_errors)
                                capture(page, path=str(args.output/f'models-{model_tab}-{size}.png'), full_page=True, animations='disabled')
                            page.go_back()
                            expect(page.get_by_role('tab',name='模型部署',exact=True)).to_have_attribute('aria-selected','true')
                            page.go_forward()
                            expect(page.get_by_role('tab',name='维护诊断',exact=True)).to_have_attribute('aria-selected','true')
                            page.goto(url+'/#models')
                            expect(page.get_by_role('tab',name='维护诊断',exact=True)).to_have_attribute('aria-selected','true')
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
                        assert_panel_text_insets(page, (size,route))
                        page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                        capture(page, path=str(args.output/f'{route}-{size}.png'), full_page=True, animations='disabled')
                        if route in ('monitor','baseline','settings'):
                            boundary = page.locator('.runtime-boundary > details')
                            expect(boundary).not_to_have_attribute('open','')
                            boundary.locator('summary').click()
                            expect(boundary).to_contain_text('模型假设不能替代现场核验')
                            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size,route,'boundary')
                            capture(page, path=str(args.output/f'{route}-boundary-{size}.png'), full_page=True, animations='disabled')
                            boundary.locator('summary').click()
                        if route == 'settings':
                            expect(page.get_by_role('tab')).to_have_count(5)
                            for tab in ['操作引导','采集准备','视觉检测','样本与回放','证据与维护']:
                                page.get_by_role('tab', name=tab, exact=True).click()
                                page.wait_for_timeout(300)
                                assert_panel_text_insets(page, (size,tab))
                                page.evaluate('window.scrollTo(0,0)')
                                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size,tab)
                                capture(page, path=str(args.output/f'settings-{tab}-{size}.png'), full_page=True, animations='disabled')
                                if tab == '视觉检测':
                                    expect(page.get_by_role('heading', name='视觉接入与基线', exact=True)).to_be_visible()
                                    expect(page.get_by_text('当前检测源类型', exact=True)).to_be_visible()
                                    expect(page.get_by_text('当前参考基线', exact=True)).to_be_visible()
                                    page.get_by_role('button', name='前往基线与漂移', exact=True).click()
                                    expect(page.locator('.baseline-layout > div')).to_be_visible()
                                    expect(page.get_by_role('heading', name='告警周期', exact=True)).to_have_count(0)
                                    expect(page.locator('.baseline-alert-status')).to_contain_text('当前告警周期')
                                    page.get_by_role('link', name='配置视觉检测', exact=True).click()
                                    expect(page).to_have_url(url+'/#settings/vision')
                                if tab == '证据与维护':
                                    expect(page.get_by_role('heading', name='环境与部署帮助', exact=True)).to_be_visible()
                                else:
                                    expect(page.get_by_role('heading', name='环境与部署帮助', exact=True)).not_to_be_visible()
                                if tab == '采集准备':
                                    expect(page.locator('.demo-drawer')).not_to_have_attribute('open', '')
                                    page.get_by_role('button',name='采集预览帧',exact=True).click()
                                    expect(page.get_by_role('button',name='放大取景预览',exact=True)).to_be_visible()
                                    page.locator('summary').filter(has_text='软件扰动演示').click()
                                    assert_panel_text_insets(page, (size,'expanded demo'))
                                    page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                                    capture(page, path=str(args.output/f'settings-采集预览-{size}.png'),full_page=True,animations='disabled')
                                    page.locator('summary').filter(has_text='软件扰动演示').click()
                                if tab == '样本与回放':
                                    page.locator('.data-workspace > details > summary').click()
                                    assert_panel_text_insets(page, (size,'expanded composition'))
                                    capture(page, path=str(args.output/f'settings-数据编排-{size}.png'),full_page=True,animations='disabled')
                                    page.locator('.data-workspace > details > summary').click()

                # Published legacy bookmarks replace the current entry, including initial loads.
                page.goto(url+'/#models/vision')
                expect(page).to_have_url(url+'/#settings/vision')
                expect(page.get_by_role('tab', name='视觉检测', exact=True)).to_have_attribute('aria-selected','true')
                page.reload()
                expect(page.get_by_role('tab', name='视觉检测', exact=True)).to_have_attribute('aria-selected','true')
                page.goto(url+'/#models/maintenance')
                page.evaluate('history.replaceState({slice12: true}, "", location.href)')
                page.evaluate('location.hash = "models/vision"')
                expect(page).to_have_url(url+'/#settings/vision')
                page.go_back()
                expect(page).to_have_url(url+'/#models/maintenance')
                assert page.evaluate('history.state.slice12') is True
                checks.append('Three model tabs, five settings tabs, visual/baseline links, diagnostics ownership and legacy bookmark replace/history')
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
                checks.append('All model sections: direct text, disclosures, links and action rows have at least 16px panel insets at desktop/mobile widths')
                checks.append('Display fixtures: busy progress and cancel remain visible across tabs; failure stays visible during deployment')
                checks.append('Model task tabs preserve draft selection, separate configured and candidate identity, and keep unsafe service actions disabled')
                checks.append('Six pages and all task sections at desktop and 390px: no document overflow and no panel text within 12px of the edge; preview/demo/composition inspected expanded')
                checks.append('Model asset titles inset and aligned, cards separated, badges do not overlap, source disclosure works at both widths')
                page.set_viewport_size({'width': 1440, 'height': 1000})
                page.request.post(url+'/api/scenario', data={'scenario': 'focus_change', 'intensity': .8})
                page.request.post(url+'/api/capture', data={'action': 'sample'})
                page.goto(url+'/#monitor')
                page.get_by_role('button', name='重置对照', exact=True).click()
                page.get_by_label('趋势纵轴范围').select_option('zero')
                expect(page.locator('.observation-status')).to_have_text('光学变化')
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                capture(page, path=str(args.output/'monitor.png'), animations='disabled')
                page.goto(url+'/#review')
                page.locator('.event-card').first.click()
                expect(page.get_by_role('heading',name='测量事实',exact=True)).to_be_visible()
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                capture(page, path=str(args.output/'review.png'), animations='disabled')
                assert page.request.post(url+'/api/scenario',data={'scenario':'light_fade','intensity':.8}).ok
                page.request.post(url+'/api/capture',data={'action':'sample'})
                updated = page.request.get(url+'/api/state').json()
                updated_frame = updated['frame_count']
                correlated = page.request.get(url+f'/api/sessions/{updated["session"]}/incidents?frame={updated_frame}&baseline_generation={updated["baseline_generation"]}').json()
                assert correlated and all(event['frame'] != updated_frame for event in correlated), correlated
                page.goto(url+'/#monitor')
                page.get_by_label('查看趋势采样帧').select_option(str(updated_frame))
                expect(page.get_by_text('不能代表当前选中帧', exact=False)).to_be_visible()
                assert not page.locator('.monitor-main .image-view img').count()
                capture(page, path=str(args.output/'monitor-update-desktop.png'),full_page=True,animations='disabled')
                page.get_by_role('button',name='返回当前采样',exact=True).click()
                checks.append('Real synthetic episode update links to its initial incident; earlier frozen pixels are not shown as the selected later frame')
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
              'browser': args.browser, 'browser_version': browser_version,
              'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'working_tree_dirty': subprocess.run(['git','diff','--quiet'],cwd=ROOT).returncode != 0,
              'checks': checks, 'page_errors': errors, 'frontend_files': files, 'screenshots': screenshots,
              'scope': 'Isolated synthetic browser and lifecycle checks; no real model, camera or effect evaluation.'}
    (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False))
    return 1 if errors else 0


if __name__ == '__main__': raise SystemExit(main())
