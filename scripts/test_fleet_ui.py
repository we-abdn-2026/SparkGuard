"""Real HTTP and browser checks on two isolated authenticated edge processes."""
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import platform

import httpx
from ui_browser import BROWSERS, launch_browser

from playwright.sync_api import sync_playwright, expect

from test_delivery_ui import assert_panel_text_insets

ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=BROWSERS, default='chrome')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    processes = []
    checks = []
    errors = []
    def capture(page, **options):
        page.evaluate('document.activeElement?.blur(); window.scrollTo(0,0)')
        page.evaluate('document.fonts.ready')
        page.wait_for_timeout(300)
        page.screenshot(**options)
    inputs = [p for directory in ('frontend/src','frontend/public') for p in (ROOT/directory).rglob('*') if p.is_file()]
    inputs.extend(ROOT/name for name in ('frontend/package.json','frontend/package-lock.json','frontend/index.html','frontend/tsconfig.json','frontend/vite.config.ts'))
    source_files = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(inputs)}
    with tempfile.TemporaryDirectory(prefix='spark-fleet-http-') as temporary:
        root = Path(temporary).resolve()
        urls = {name: f'http://127.0.0.1:{port()}' for name in ('a', 'b', 'gateway')}
        keys = {name: secrets.token_urlsafe(48) for name in urls}
        for name, key in keys.items(): (root/f'{name}.key').write_text(key)
        config = {'stations': [{'id': name, 'name': f'工位 {name.upper()}', 'endpoint': urls[name],
                               'token_file': str(root/f'{name}.key')} for name in ('a', 'b')]}
        (root/'fleet.json').write_text(json.dumps(config))
        sys.path.insert(0,str(ROOT))
        from src.remote_identity import IdentityStore, UserDraft
        store = IdentityStore(root/'accounts.sqlite')
        password = secrets.token_urlsafe(24)
        for username,role in (('admin','admin'),('viewer','viewer'),('operator','operator')):
            store.save_user(UserDraft(username=username,password=password,role=role))

        edge_store = IdentityStore(root/'edge-accounts.sqlite')
        edge_store.save_user(UserDraft(username='admin', password=password, role='admin'))

        def launch(name):
            command = [sys.executable, str(ROOT/'scripts/serve_remote.py'),
                       'fleet' if name == 'gateway' else 'edge', '--origin', urls[name],
                       '--port', urls[name].split(':')[-1], '--token-file', str(root/f'{name}.key')]
            command += (['--config', str(root/'fleet.json'), '--accounts', str(root/'accounts.sqlite')] if name == 'gateway' else
                        ['--station-id', name, '--database', str(root/name/'evidence.db')])
            if name == 'b': command += ['--accounts', str(root/'edge-accounts.sqlite')]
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
            imports = root/'a/imports'; imports.mkdir()
            filename = '受管视频路径换行检查_' + '工位边界' * 8 + '.mp4'
            (imports/filename).write_bytes(b'Path browser fixture; never opened as video')
            (imports/'outside-link').symlink_to(root, target_is_directory=True)
            with sync_playwright() as pw:
                browser = launch_browser(pw, args.browser)
                page = browser.new_page(viewport={'width':1440,'height':1000})
                page.on('pageerror',lambda error:errors.append(str(error)))
                url=urls['gateway']
                page.goto(url)
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                capture(page, path=str(args.output/'login-desktop.png'),full_page=True)
                page.get_by_label('账号名称',exact=True).fill('admin')
                page.get_by_label('登录密码',exact=True).fill('wrong')
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('账号或密码不正确')
                page.get_by_label('登录密码',exact=True).fill(password)
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('heading',name='工位总览',exact=True)).to_be_visible()
                expect(page.get_by_text('边缘已连接',exact=True)).to_have_count(2)
                def check_path_browser(target, base, mode):
                    target.goto(base+'/#settings/capture')
                    target.get_by_label('采集源',exact=True).select_option('video')
                    field = target.locator('.path-input').filter(has=target.get_by_label('本地视频路径',exact=True))
                    target.get_by_label('本地视频路径',exact=True).fill('/etc/outside.mp4')
                    expect(field.get_by_role('alert')).to_contain_text('超出受管')
                    for width,label in ((1440,'desktop'),(390,'mobile')):
                        target.set_viewport_size({'width':width,'height':1000})
                        assert target.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        capture(target,path=str(args.output/f'paths-{mode}-error-{label}.png'),full_page=True)
                    field.get_by_role('button',name='浏览受管文件',exact=True).click()
                    expect(field.locator('.path-location')).to_have_text(str(imports))
                    expect(field.get_by_role('button',name='上一级',exact=True)).to_be_disabled()
                    expect(field.get_by_role('button',name='▸ outside-link',exact=True)).to_have_count(0)
                    for width,label in ((1440,'desktop'),(390,'mobile')):
                        target.set_viewport_size({'width':width,'height':1000})
                        assert target.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        capture(target,path=str(args.output/f'paths-{mode}-browser-{label}.png'),full_page=True)
                    field.get_by_role('button',name=filename,exact=True).click()
                    expect(target.get_by_label('本地视频路径',exact=True)).to_have_value(str(imports/filename))
                    expect(field.get_by_role('alert')).to_have_count(0)
                    target.get_by_label('采集源',exact=True).select_option('synthetic')
                    target.set_viewport_size({'width':1440,'height':1000})

                assert page.request.get(url+'/stations/a/api/access').json()['capabilities']['lab']
                production = page.request.get(url+'/stations/a/api/state').json()
                page.goto(url+'/stations/a/#lab/datasets')
                expect(page.get_by_role('heading',name='样本与回放',exact=True)).to_be_visible()
                lab_state = page.request.get(url+'/stations/a/api/lab/state')
                assert lab_state.ok and lab_state.json()['source'] == 'offline'
                assert page.request.get(url+'/stations/a/api/lab/datasets').ok
                assert page.request.get(url+'/stations/a/api/state').json()['session'] == production['session']
                checks.append('Fleet admin Lab namespace forwards to the isolated engine; access capabilities reflect the personal role')
                check_path_browser(page,url+'/stations/a','fleet')
                direct_browser = launch_browser(pw, args.browser)
                direct_context = direct_browser.new_context()
                direct = direct_context.new_page()
                direct.on('pageerror',lambda error:errors.append(str(error)))
                assert direct.request.post(urls['a']+'/api/access/login',data={'key':keys['a']}).ok
                check_path_browser(direct,urls['a'],'edge')
                direct_context.close()
                direct_browser.close()
                account_browser = launch_browser(pw, args.browser)
                account_context = account_browser.new_context()
                account = account_context.new_page()
                account.on('pageerror',lambda error:errors.append(str(error)))
                account.goto(urls['b'])
                account.get_by_label('账号名称',exact=True).fill('admin')
                account.get_by_label('登录密码',exact=True).fill(password)
                account.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(account.get_by_role('heading',name='监测工作台',exact=True)).to_be_visible()
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    account.set_viewport_size({'width':width,'height':1000})
                    for section in ('guide','capture','vision','maintenance'):
                        account.goto(urls['b']+'/#settings/'+section)
                        admin_panel = account.get_by_role('heading',name='账号与操作记录',exact=True)
                        diagnostics = account.get_by_role('heading',name='环境与部署帮助',exact=True)
                        if section == 'maintenance':
                            expect(admin_panel).to_be_visible()
                            expect(diagnostics).to_be_visible()
                            expect(account.locator('#settings-panel-maintenance .remote-admin')).to_have_count(1)
                        else:
                            expect(admin_panel).not_to_be_visible()
                            expect(diagnostics).not_to_be_visible()
                        assert_panel_text_insets(account, ('account-edge',section,width))
                        assert account.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        capture(account,path=str(args.output/f'account-edge-{section}-{label}.png'),full_page=True)
                account_context.close()
                account_browser.close()
                checks.append('Independent edge personal admin: account audit and workstation diagnostics appear only in settings/maintenance at 1440/390px')
                checks.append('Edge and Fleet path boundaries, escape feedback, root navigation lock and hidden symlinks at desktop/mobile widths; no video capture')
                page.goto(url)
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    page.wait_for_timeout(300)
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page, path=str(args.output/f'fleet-{label}.png'),full_page=True)
                page.set_viewport_size({'width':1440,'height':1000})
                page.get_by_role('button',name='编辑工位',exact=True).first.click()
                expect(page.get_by_label('工位标识',exact=True)).to_be_disabled()
                page.get_by_label('工位名称',exact=True).fill('工位 A · 精密 PCB 检测与成像监测')
                page.get_by_role('button',name='连接预检',exact=True).click()
                expect(page.get_by_role('status')).to_contain_text('核验通过')
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'fleet-editor-{label}.png'),full_page=True)
                page.get_by_role('button',name='保存工位',exact=True).click()
                expect(page.get_by_role('heading',name='编辑工位',exact=True)).not_to_be_visible()
                page.get_by_label('搜索工位',exact=True).fill('PCB')
                expect(page.locator('.fleet-grid > section')).to_have_count(1)
                page.get_by_label('搜索工位',exact=True).fill('')
                page.get_by_role('button',name='编辑工位',exact=True).first.click()
                page.get_by_label('允许集中入口访问',exact=True).uncheck()
                page.get_by_role('button',name='保存工位',exact=True).click()
                expect(page.get_by_text('已停用',exact=True)).to_have_count(2)
                assert page.request.post(url+'/stations/a/api/capture',data={'action':'sample'}).status==409
                page.get_by_role('button',name='编辑工位',exact=True).first.click()
                page.get_by_label('允许集中入口访问',exact=True).check()
                page.get_by_role('button',name='保存工位',exact=True).click()
                expect(page.get_by_text('边缘已连接',exact=True)).to_have_count(2)
                for fleet_hash, fleet_title in [('inbox','集中异常与待办'),('accounts','账号与操作记录'),('models','集中模型维护'),('guide','部署与操作引导'),('stations','工位总览')]:
                    page.goto(url+'/#'+fleet_hash)
                    expect(page.get_by_role('heading',name=fleet_title,exact=True,level=1)).to_be_visible()
                    page.reload()
                    expect(page.get_by_role('heading',name=fleet_title,exact=True,level=1)).to_be_visible()
                page.get_by_role('button',name='部署与操作引导',exact=True).click()
                page.get_by_role('button',name='集中异常与待办',exact=True).click()
                page.go_back()
                expect(page.get_by_role('heading',name='部署与操作引导',exact=True,level=1)).to_be_visible()
                page.go_forward()
                expect(page.get_by_role('heading',name='集中异常与待办',exact=True,level=1)).to_be_visible()
                page.goto(url+'/#stations')
                checks.append('All five Fleet hashes survive refresh; browser back/forward restores top-level tabs')
                checks.append('Persistent station editing, preflight, search and disable/re-enable; disabled routes reject actions without stopping edge')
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
                for section,title in [('runtime','日常运行'),('deployment','模型部署'),('maintenance','维护诊断')]:
                    page.goto(url+'/stations/a/#models/'+section)
                    page.reload()
                    expect(page.get_by_role('tab',name=title,exact=True)).to_have_attribute('aria-selected','true')
                    assert '/stations/a/#models/'+section in page.url
                expect(page.get_by_role('tab')).to_have_count(3)
                page.goto(url+'/stations/a/#models/vision')
                expect(page).to_have_url(url+'/stations/a/#settings/vision')
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                page.reload()
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert_panel_text_insets(page, ('fleet-vision',width))
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'station-vision-{label}.png'),full_page=True)
                page.set_viewport_size({'width':1440,'height':1000})
                expect(page.get_by_role('link',name='返回集中总览',exact=True)).to_have_attribute('href','/#stations')
                page.goto(url+'/stations/a/#monitor')
                expect(page.get_by_role('heading',name='监测工作台',exact=True)).to_be_visible()
                page.get_by_role('tab',name='模拟产线控制',exact=True).click()
                line = page.locator('section').filter(has=page.get_by_role('heading',name='模拟产线控制',exact=True))
                line.locator('summary').filter(has_text='自动停线规则').click()
                line.get_by_label('启用模拟自动停线',exact=True).check()
                line.get_by_role('button',name='保存模拟规则',exact=True).click()
                expect(line.get_by_text('已启用',exact=True)).to_be_visible()
                line.locator('summary').filter(has_text='自动停线规则').click()
                assert page.request.post(url+'/stations/a/api/scenario',data={'scenario':'focus_change','intensity':.8}).ok
                for index in range(3):
                    page.get_by_role('button',name='采样一帧',exact=True).click()
                    page.get_by_role('tab',name='实时观测与趋势',exact=True).click()
                    expect(page.get_by_test_id('frame-count')).to_have_text(str(before['frame_count']+index+2))
                    page.get_by_role('tab',name='模拟产线控制',exact=True).click()
                expect(line.get_by_text('模拟已停线',exact=True)).to_be_visible()
                assert page.request.get(url+'/stations/b/api/state').json()['line_control']['state']=='running'
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    page.wait_for_timeout(300)
                    if width == 390:
                        expect(page.locator('.sidebar')).not_to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page, path=str(args.output/f'monitor-{label}.png'),full_page=True,animations='disabled')
                page.set_viewport_size({'width':1440,'height':1000})
                assert page.request.post(url+'/stations/a/api/scenario',data={'scenario':'none','intensity':0}).ok
                for _ in range(4): assert page.request.post(url+'/stations/a/api/capture',data={'action':'sample'}).ok
                expect(line.get_by_text('模拟已停线',exact=True)).to_be_visible()
                line.get_by_label('人工复位说明',exact=True).fill('人工确认模拟工位后复位')
                line.get_by_role('button',name='人工复位模拟产线',exact=True).click()
                expect(line.get_by_text('模拟运行中',exact=True)).to_be_visible()
                expect(line.get_by_text('已关闭',exact=True)).to_be_visible()
                checks.append('Simulated automatic stop after three eligible frames; latch survives clear frames; manual reset disarms policy; other station remains running')
                def unknown_feedback(route):
                    response = route.fetch()
                    data = response.json()
                    data['line_control'].update(state='unknown', error='显示夹具：模拟反馈未确认',
                                                reason='执行结果待确认', last_feedback=None)
                    data['line_control']['policy']['enabled'] = False
                    route.fulfill(response=response, json=data)
                page.route('**/stations/a/api/state*', unknown_feedback)
                page.reload()
                expect(line.get_by_text('执行结果待确认', exact=True).first).to_be_visible()
                expect(line.get_by_role('alert')).to_contain_text('显示夹具：模拟反馈未确认')
                line.locator('summary').filter(has_text='自动停线规则').click()
                expect(line.get_by_label('启用模拟自动停线', exact=True)).to_be_disabled()
                line.get_by_label('人工复位说明', exact=True).fill('显示夹具：人工确认')
                expect(line.get_by_role('button', name='人工复位模拟产线', exact=True)).to_be_enabled()
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    page.wait_for_timeout(300)
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page, path=str(args.output/f'control-unknown-{label}.png'), full_page=True, animations='disabled')
                page.unroute('**/stations/a/api/state*', unknown_feedback)
                page.reload()
                expect(line.get_by_text('模拟运行中',exact=True)).to_be_visible()
                expect(line.locator('.demo-drawer')).not_to_have_attribute('open','')
                line.locator('summary').filter(has_text='模拟反馈场景').click()
                line.get_by_label('反馈场景',exact=True).select_option('disconnected')
                line.get_by_role('button',name='保存模拟反馈场景',exact=True).click()
                expect(line.get_by_label('反馈场景',exact=True)).to_have_value('disconnected')
                line.get_by_role('button',name='测试模拟停线',exact=True).click()
                expect(line.get_by_text('执行结果待确认',exact=True).first).to_be_visible()
                line.get_by_label('人工复位说明',exact=True).fill('真实 HTTP 软件模拟：已人工核对运行状态')
                line.get_by_label('人工确认模拟状态',exact=True).select_option('running')
                line.get_by_role('button',name='记录人工状态确认',exact=True).click()
                expect(line.get_by_text('模拟运行中',exact=True)).to_be_visible()
                line.locator('summary').filter(has_text='命令与反馈历史').click()
                expect(line.get_by_text('原始结果未确认',exact=True)).to_be_visible()
                expect(line.get_by_text('gateway:admin',exact=False).first).to_be_visible()
                line.get_by_label('反馈场景',exact=True).select_option('delayed')
                line.get_by_label('模拟延迟（秒）',exact=True).fill('3')
                line.get_by_label('等待反馈上限（秒）',exact=True).fill('4')
                line.get_by_role('button',name='保存模拟反馈场景',exact=True).click()
                line.get_by_role('button',name='测试模拟停线',exact=True).click()
                expect(line.get_by_text('命令待反馈',exact=True)).to_be_visible()
                sample=page.request.post(url+'/stations/a/api/capture',data={'action':'sample'})
                assert sample.ok
                expect(line.get_by_text('模拟已停线',exact=True)).to_be_visible(timeout=8000)
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'control-history-{label}.png'),full_page=True)
                expect(line.locator('.demo-drawer')).to_have_attribute('open','')
                line.get_by_label('反馈场景',exact=True).select_option('normal')
                line.get_by_role('button',name='保存模拟反馈场景',exact=True).click()
                expect(line.locator('.demo-drawer')).not_to_have_attribute('open','')
                checks.append('Native simulated disconnect preserves unknown, explicit human confirmation retains failed history and actor; delayed feedback runs outside capture lock')

                checks.append('Display fixture: unknown feedback stays visible, automatic enable is blocked, reset requires operator note; expanded rules at desktop/mobile')
                checks.append('Real authenticated HTTP proxy: station identity, independent frame counts, images, station-scoped drafts and desktop/mobile layouts')
                page.set_viewport_size({'width':1440,'height':1000})
                page.goto(url+'/stations/a/#settings/maintenance')
                expect(page.get_by_role('heading',name='环境与部署帮助',exact=True)).to_be_visible()
                expect(page.locator('.remote-admin')).to_have_count(0)
                with page.expect_download() as download:
                    page.get_by_role('link',name='导出会话证据',exact=True).click()
                download.value.save_as(root/'export.json')
                assert json.loads((root/'export.json').read_text())['session']==before['session']
                assert json.loads((root/'export.json').read_text())['station_id']=='a'
                processes[0].terminate(); processes[0].wait(timeout=15)
                page.goto(url)
                page.get_by_role('button',name='刷新工位',exact=True).click()
                expect(page.get_by_text('边缘不可用',exact=True)).to_have_count(1)
                offline_card = page.locator('.fleet-grid .panel').filter(has=page.get_by_role('heading', name='工位 A · 精密 PCB 检测与成像监测', exact=True))
                expect(offline_card.locator('.fact-list > div').filter(has=page.get_by_text('模拟产线', exact=True))).to_contain_text('未知')
                expect(page.get_by_text('边缘已连接',exact=True)).to_have_count(1)
                capture(page, path=str(args.output/'fleet-offline-desktop.png'),full_page=True)
                page.get_by_role('button',name='集中模型维护',exact=True).click()
                expect(page.get_by_role('heading',name='逐工位模型维护',exact=True)).to_be_visible()
                page.get_by_label('工位 B',exact=False).check()
                page.get_by_label('维护操作',exact=True).select_option('stop')
                page.get_by_role('button',name='提交到 1 个工位',exact=True).click()
                expect(page.get_by_text('失败',exact=True)).to_be_visible()
                page.get_by_text('登记待分发视觉配方',exact=True).click()
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'fleet-models-{label}.png'),full_page=True)
                page.set_viewport_size({'width':1440,'height':1000})
                checks.append('Central model action creates independent durable job; stop on edge without owned service fails visibly and does not touch external runtime')
                page.get_by_role('button',name='账号与操作记录',exact=True).click()
                expect(page.get_by_role('heading',name='账号与操作记录',exact=True,level=1)).to_be_visible()
                expect(page.locator('.remote-audit-list article').first).to_be_visible()
                page.get_by_role('button',name='新增账号',exact=True).click()
                page.get_by_label('账号名称',exact=True).fill('new-viewer')
                page.get_by_label('登录密码',exact=True).fill(password)
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'accounts-{label}.png'),full_page=True)
                page.get_by_role('button',name='保存账号',exact=True).click()
                expect(page.get_by_role('button',name='编辑账号 new-viewer',exact=True)).to_be_visible()
                page.get_by_role('button',name='退出登录',exact=True).click()
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                page.get_by_label('账号名称',exact=True).fill('viewer')
                page.get_by_label('登录密码',exact=True).fill(password)
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('heading',name='工位总览',exact=True)).to_be_visible()
                expect(page.get_by_role('button',name='登记工位',exact=True)).not_to_be_visible()
                assert page.request.post(url+'/stations/b/api/capture',data={'action':'sample'}).status==403
                assert page.request.get(url+'/stations/b/api/local/paths').status==403
                page.goto(url+'/stations/b/#monitor')
                page.set_viewport_size({'width':1440,'height':1000})
                expect(page.get_by_role('button',name='采样一帧',exact=True)).to_be_disabled()
                page.get_by_label('趋势显示窗口',exact=True).select_option('30')
                expect(page.get_by_role('button',name='开始监测',exact=True)).to_be_disabled()
                page.get_by_role('tab',name='模拟产线控制',exact=True).click()
                expect(page.get_by_role('button',name='测试模拟停线',exact=True)).to_be_disabled()
                page.get_by_role('tab',name='实时观测与趋势',exact=True).click()
                page.get_by_role('button',name='放大当前画面',exact=True).click()
                expect(page.get_by_role('dialog')).to_be_visible()
                page.keyboard.press('Escape')
                page.get_by_role('button',name='事件复核',exact=True).click()
                expect(page.get_by_label('搜索事件',exact=True)).to_be_enabled()
                page.get_by_label('搜索事件',exact=True).fill('只读筛选')
                page.get_by_label('搜索事件',exact=True).fill('')
                page.goto(url+'/stations/b/#monitor')
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    capture(page,path=str(args.output/f'viewer-{label}.png'),full_page=True)
                for restricted in ('models','accounts'):
                    page.goto(url+'/#'+restricted)
                    expect(page.get_by_role('heading',name='工位总览',exact=True)).to_be_visible()
                    expect(page).to_have_url(url+'/#stations')
                page.goto(url+'/stations/b/#models/runtime')
                for title in ('模型部署','维护诊断','日常运行'):
                    page.get_by_role('tab',name=title,exact=True).click()
                    expect(page.get_by_role('tab',name=title,exact=True)).to_have_attribute('aria-selected','true')
                expect(page.get_by_label('模型名称',exact=True)).to_be_disabled()
                expect(page.get_by_role('button',name='核验连接',exact=True)).to_be_disabled()
                page.goto(url+'/stations/b/#settings/vision')
                expect(page.get_by_role('button',name='连接／重载视觉模型',exact=True)).to_be_disabled()
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                page.goto(url+'/stations/b/#settings/guide')
                page.get_by_role('button',name='前往准备数据与取景',exact=True).click()
                expect(page.get_by_role('tab',name='采集准备',exact=True)).to_have_attribute('aria-selected','true')
                expect(page.get_by_role('button',name='采集预览帧',exact=True)).to_be_disabled()
                expect(page.get_by_label('新批次名称',exact=True)).to_be_disabled()
                page.goto(url+'/stations/b/#lab/datasets')
                expect(page).to_have_url(url+'/stations/b/#monitor')
                expect(page.get_by_role('button',name='研发实验台',exact=True)).to_have_count(0)
                assert not page.request.get(url+'/stations/b/api/access').json()['capabilities']['lab']
                assert page.request.get(url+'/stations/b/api/lab/state').status == 403
                assert page.request.post(url+'/stations/b/api/lab/replay',data={}).status == 403
                page.goto(url)
                page.get_by_role('button',name='退出登录',exact=True).click()
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                page.get_by_label('账号名称',exact=True).fill('operator')
                page.get_by_label('登录密码',exact=True).fill(password)
                page.get_by_role('button',name='登录工作空间',exact=True).click()
                expect(page.get_by_role('heading',name='工位总览',exact=True)).to_be_visible()
                assert page.request.get(url+'/stations/b/api/local/paths').status==403
                page.goto(url+'/stations/b/#monitor')
                expect(page.get_by_role('button',name='采样一帧',exact=True)).to_be_enabled()
                page.get_by_role('tab',name='模拟产线控制',exact=True).click()
                expect(page.get_by_role('button',name='测试模拟停线',exact=True)).to_be_enabled()
                page.get_by_role('tab',name='实时观测与趋势',exact=True).click()
                page.goto(url+'/stations/b/#settings/guide')
                page.get_by_role('button',name='前往准备数据与取景',exact=True).click()
                expect(page.get_by_role('button',name='采集预览帧',exact=True)).to_be_enabled()
                expect(page.get_by_label('采集源',exact=True)).to_be_disabled()
                page.get_by_label('新批次名称',exact=True).fill('操作员预检留存')
                page.get_by_role('button',name='创建采集批次',exact=True).click()
                page.get_by_role('button',name='采集预览帧',exact=True).click()
                page.get_by_role('button',name='留存预览样本',exact=True).click()
                expect(page.get_by_label('已留存样本',exact=True)).to_be_visible()
                page.get_by_label('标注依据',exact=True).fill('合成权限回归，不表示真实工位验收')
                page.get_by_role('button',name='保存样本标注',exact=True).click()
                expect(page.get_by_role('status').filter(has_text='独立核验标注已保存')).to_be_visible()
                for width,label in ((1440,'desktop'),(390,'mobile')):
                    page.set_viewport_size({'width':width,'height':1000})
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                    assert_panel_text_insets(page, ('operator capture',label))
                    capture(page,path=str(args.output/f'operator-capture-{label}.png'),full_page=True)
                page.goto(url+'/stations/b/#models/runtime')
                for title in ('模型部署','维护诊断','日常运行'):
                    page.get_by_role('tab',name=title,exact=True).click()
                expect(page.get_by_label('模型名称',exact=True)).to_be_disabled()
                expect(page.get_by_role('button',name='核验连接',exact=True)).to_be_disabled()
                page.goto(url+'/stations/b/#settings/vision')
                expect(page.get_by_role('button',name='连接／重载视觉模型',exact=True)).to_be_disabled()
                expect(page.get_by_role('tab',name='视觉检测',exact=True)).to_have_attribute('aria-selected','true')
                page.goto(url+'/stations/b/#settings/maintenance')
                expect(page.get_by_role('button',name='下载工作空间备份',exact=True)).to_be_disabled()
                expect(page.get_by_role('button',name='刷新存储概况',exact=True)).to_be_enabled()
                checks.append('Viewer/operator can navigate all sections; model and maintenance writes denied; operator guide, preview, batch creation, pixel retention and annotation work')
                page.goto(url+'/stations/b/#lab/composition')
                expect(page).to_have_url(url+'/stations/b/#monitor')
                expect(page.get_by_role('button',name='研发实验台',exact=True)).to_have_count(0)
                assert not page.request.get(url+'/stations/b/api/access').json()['capabilities']['lab']
                assert page.request.get(url+'/stations/b/api/lab/datasets').status == 403
                page.goto(url)
                page.get_by_role('button',name='退出登录',exact=True).click()
                checks.append('Personal admin login, account creation and paginated audit UI; viewer has no management actions and HTTP mutations are denied')
                expect(page.get_by_role('heading',name='连接工作空间',exact=True)).to_be_visible()
                assert page.request.get(url+'/stations/b/api/state').status==401
                checks.append('Edge offline preserves unknown state, other edge remains available; export belongs to selected edge; logout revokes browser session')
                assert not errors,errors
                browser_version = browser.version
                browser.close()
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=15)
                    except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==value for name,value in source_files.items()), 'Frontend changed during capture'
        (args.output/'report.json').write_text(json.dumps({
            'format':'spark-fleet-ui-v1','observed':time.time(),'platform':platform.platform(),
            'browser':args.browser,'browser_version':browser_version,
            'revision':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
            'working_tree_dirty':subprocess.run(['git','diff','--quiet'],cwd=ROOT).returncode!=0,
            'frontend_files':source_files,
            'screenshots':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(args.output.glob('*.png'))},
            'scope':'Two temporary synthetic edge processes, real HTTP and browser; no model or camera',
            'checks':checks,'page_errors':errors},ensure_ascii=False,indent=2))


if __name__=='__main__': main()
