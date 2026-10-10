"""Isolated operation guide and six-page browser checks; no model inference or camera."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import sys
import tempfile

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
                guide = page.locator('.workflow-panel')
                expect(guide.get_by_role('list', name='完整操作流程')).to_be_visible()
                expect(guide.get_by_text('本地模型复核（可选）', exact=True)).to_be_visible()
                expect(guide).to_contain_text('模型未连接')
                guide.get_by_role('button', name='前往监测变化与留存事件').click()
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                page.get_by_role('button', name='标记待复核', exact=True).click()
                page.goto(url+'/#settings')
                expect(guide).to_contain_text('本会话已留存 1 个事件')
                guide.get_by_role('button', name='前往记录人工核验').click()
                expect(page.get_by_role('heading', name='人工结论', exact=True)).to_be_visible()
                page.get_by_label('复核记录', exact=True).fill('合成流程检查：尚无真实工位证据。')
                page.get_by_role('button', name='记录人工复核', exact=True).click()
                expect(page.get_by_text('已记录：证据不足', exact=True)).to_be_visible()
                page.goto(url+'/#settings')
                expect(guide).to_contain_text('当前事件均已有人工记录')
                with page.expect_download() as event:
                    page.get_by_role('link', name='导出会话证据', exact=True).click()
                event.value.save_as(args.output/'session.json')
                exported = json.loads((args.output/'session.json').read_bytes())
                assert not exported['truncated']
                assert any(x['kind']=='incident_assessment' for x in exported['events'])
                assert not any(x['kind']=='model_review' for x in exported['events'])
                checks.append('Guide navigation, human review without model, complete export and no invented model result')
                page.route('**/api/workflow', lambda route: route.abort())
                page.reload()
                expect(page.get_by_role('alert').filter(has_text='读取操作引导失败')).to_be_visible()
                page.unroute('**/api/workflow')
                page.get_by_role('button', name='重试引导', exact=True).click()
                expect(guide.get_by_role('list', name='完整操作流程')).to_be_visible()
                checks.append('Guide failure visible and retry recovers')
                for width, size in [(1440, 'desktop'), (390, 'mobile')]:
                    page.set_viewport_size({'width': width, 'height': 1000})
                    for route, title in [('monitor', '监测工作台'), ('review', '事件复核'), ('baseline', '基线与漂移'),
                                         ('evaluation', '回放评估'), ('models', '本地模型'), ('settings', '设置与演示')]:
                        page.goto(url+'/#'+route)
                        expect(page.get_by_role('heading', name=title, exact=True)).to_be_visible()
                        page.wait_for_timeout(500)
                        page.evaluate('window.scrollTo(0,0)')
                        assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), (size, route)
                        page.screenshot(path=str(args.output/f'{route}-{size}.png'), full_page=True, animations='disabled')
                checks.append('Six pages at desktop and 390px without document overflow')
                browser.close()
        finally: stop(receipt, port)
    files = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/'frontend/src').glob('*')) if p.is_file()}
    report = {'checks': checks, 'page_errors': errors, 'frontend_files': files,
              'scope': 'Isolated synthetic browser and lifecycle checks; no real model, camera or effect evaluation.'}
    (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False))
    return 1 if errors else 0


if __name__ == '__main__': raise SystemExit(main())
