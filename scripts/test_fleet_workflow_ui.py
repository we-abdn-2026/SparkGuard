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
                def capture(filename):
                    page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
                    page.evaluate('document.fonts.ready'); page.wait_for_timeout(300)
                    page.screenshot(path=str(args.output/filename),full_page=True)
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
                    capture(f'guide-{label}.png')
                page.get_by_role('link', name='进入首个工位', exact=True).click()
                expect(page.get_by_role('heading', name='监测工作台', exact=True)).to_be_visible()
                assert '/stations/demo-a/' in page.url
                url=result['url']
                # Create explicit operator-bookmarked evidence through the real API.
                for _ in range(22):
                    assert page.request.post(url+'/stations/demo-a/api/capture', data={'action':'sample'}).ok
                    assert page.request.post(url+'/stations/demo-a/api/capture', data={'action':'bookmark'}).ok
                page.goto(url)
                page.get_by_role('button',name='集中异常与待办',exact=True).click()
                expect(page.get_by_role('heading',name='集中异常与待办',exact=True).last).to_be_visible()
                expect(page.get_by_text('22 条待复核',exact=True)).to_be_visible()
                expect(page.get_by_role('link',name='查看原始证据',exact=True)).to_have_count(20)
                page.get_by_role('button',name='加载更早待办',exact=True).click()
                expect(page.get_by_role('link',name='查看原始证据',exact=True)).to_have_count(22)
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    capture(f'inbox-{label}.png')
                target=page.get_by_role('link',name='查看原始证据',exact=True).last
                destination=target.get_attribute('href')
                target.click()
                expect(page.get_by_role('heading',name='事件复核',exact=True)).to_be_visible()
                expect(page.locator('.saved-assessment')).not_to_be_visible()
                from urllib.parse import parse_qs
                event_id=parse_qs(destination.split('?')[1])['event'][0]
                expect(page.get_by_text(f'EVENT #{event_id}',exact=True)).to_be_visible()
                page.get_by_label('复核记录',exact=True).fill('集中待办直达原始证据，人工核对后保留证据不足。')
                page.get_by_role('button',name='记录人工复核',exact=True).click()
                expect(page.locator('.saved-assessment')).to_be_visible()
                page.goto(url)
                page.get_by_role('button',name='集中异常与待办',exact=True).click()
                expect(page.get_by_text('21 条待复核',exact=True)).to_be_visible()
                # HTTP status and direct identity checked even when the event is outside first queue page.
                state=page.request.get(url+'/stations/demo-a/api/state').json()
                assert page.request.get(url+f'/stations/demo-a/api/sessions/{state["session"]}/incidents/{event_id}').ok
                page.get_by_role('button',name='集中运维',exact=True).click()
                expect(page.get_by_role('heading',name='集中运维备份与恢复',exact=True)).to_be_visible()
                expect(page.get_by_role('button',name='创建运维备份',exact=True)).to_be_disabled()
                page.get_by_label('我会将含密钥和账号摘要的运维备份保存在受保护目录',exact=True).check()
                package=Path(temporary)/'snapshot.zip'
                page.get_by_label('备份文件路径',exact=True).fill(str(package))
                page.get_by_role('button',name='创建运维备份',exact=True).click()
                expect(page.get_by_role('status')).to_contain_text('备份包含')
                assert package.exists()
                page.get_by_label('运维备份路径',exact=True).fill(str(package))
                page.get_by_label('新的恢复目录',exact=True).fill(str(Path(temporary)/'restored'))
                page.get_by_role('button',name='核验并恢复到新目录',exact=True).click()
                expect(page.get_by_role('status')).to_contain_text('全部工位停用')
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    capture(f'operations-{label}.png')
                page.get_by_role('button',name='模型分批发布',exact=True).click()
                expect(page.get_by_role('heading',name='模型分批发布',exact=True).last).to_be_visible()
                page.get_by_label('发布名称',exact=True).fill('双工位候选发布')
                page.get_by_label('演示工位 A',exact=True).check()
                page.get_by_label('演示工位 B',exact=True).check()
                page.get_by_role('button',name='检查并保存发布计划',exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('预检未通过')
                # Presentation fixture only; real model dispatch is tested via HTTP transport fixtures.
                fixture={'id':'f'*32,'name':'显示夹具：PCB 工位候选发布','kind':'language','target':'spark-drift:4b-q4','pilot':'demo-a','stations':['demo-a','demo-b'],'batch_size':1,'status':'awaiting_pilot','message':'显示夹具：试运行任务成功，等待人工核对。','checks':{'demo-a':{'previous':'spark-drift:1.7b-q4'},'demo-b':{'previous':'spark-drift:1.7b-q4'}},'stages':[{'kind':'pilot','stations':['demo-a'],'jobs':['a'*32],'statuses':['succeeded']}]}
                def release_fixture(route):
                    if route.request.method=='GET': route.fulfill(json={'items':[fixture],'next_cursor':None})
                    elif route.request.url.endswith('/approve'):
                        fixture['status']='ready';fixture['message']='显示夹具：人工确认已记录，等待显式推进。';route.fulfill(json=fixture)
                    else: route.fulfill(status=409,json={'detail':'显示夹具不发送模型任务'})
                page.route('**/api/fleet/releases**',release_fixture)
                page.get_by_role('button',name='刷新发布列表',exact=True).click()
                expect(page.get_by_role('heading',name=fixture['name'],exact=True)).to_be_visible()
                page.get_by_label('试运行核对说明',exact=True).fill('显示夹具：核对任务反馈和原模型身份')
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    capture(f'releases-{label}.png')
                page.get_by_role('button',name='记录确认并放行后续批次',exact=True).click()
                expect(page.get_by_role('button',name='明确推进下一批',exact=True)).to_be_visible()
                page.unroute('**/api/fleet/releases**',release_fixture)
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
