"""Real local 4B management acceptance; isolated DB, owned services and Chrome.

Starts services and performs genuine inference. No camera or factory claims.
"""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
from playwright.sync_api import sync_playwright, expect
from src.llm.runtime import OwnedRuntime

GATES = {'state_p95_ms_max': 1000, 'start_timeout_seconds': 180, 'stop_timeout_seconds': 30,
         'real_review_timeout_seconds': 60, 'capture_must_advance_during_start': True}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', default='chrome')
    parser.add_argument('--output', type=Path, default=ROOT / 'artifacts/model-management')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / 'report.json').exists(): parser.error('Choose a fresh --output; existing report is preserved')
    api_port, model_port = free_port(), free_port()
    url = f'http://127.0.0.1:{api_port}'
    endpoint = f'http://127.0.0.1:{model_port}'
    checks, timings, errors = [], [], []
    server = None
    external = None
    with tempfile.TemporaryDirectory(prefix='spark-model-ui-') as temporary:
        database = Path(temporary) / 'evidence.db'
        server_log = (args.output / 'api.log').open('ab')
        def start_api():
            process = subprocess.Popen([sys.executable, '-c',
                'import sys; from pathlib import Path; import uvicorn; from src.api.app import create_app; '
                'uvicorn.run(create_app(Path(sys.argv[1])),host="127.0.0.1",port=int(sys.argv[2]),log_level="warning",access_log=False)',
                str(database), str(api_port)], cwd=ROOT, stdout=server_log, stderr=server_log)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None: raise RuntimeError('Acceptance API exited; inspect api.log')
                try:
                    with httpx.Client(trust_env=False, timeout=1) as client:
                        if client.get(url + '/api/health').status_code == 200: return process
                except httpx.HTTPError: pass
                time.sleep(.2)
            process.terminate(); process.wait(20)
            raise RuntimeError('Acceptance API startup timed out')
        def stop_api(process):
            process.terminate()
            try: process.wait(40)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(5)
                raise RuntimeError('API graceful shutdown failed')
        try:
            server = start_api()
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=args.channel, headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 1080})
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url + '/#models')
                expect(page.get_by_role('heading', name='本地模型', exact=True)).to_be_visible()
                # Display-only platform fixtures; never count these as actual OS deployment.
                for system, architecture in [('Windows', 'AMD64'), ('Linux', 'x86_64')]:
                    def platform_fixture(route, request, system=system, architecture=architecture):
                        response = route.fetch()
                        data = response.json()
                        data['model']['runtime_plan'].update(system=system, architecture=architecture,
                            label=f'{system} / {architecture}', source='system', candidate=None,
                            pinned_version=None, install_commands=[],
                            install_url=f'https://ollama.com/download/{system.lower()}',
                            guidance=f'{system} fixture: install official runtime', integrity='可执行性与版本')
                        route.fulfill(response=response, json=data)
                    page.route('**/api/state', platform_fixture)
                    page.reload()
                    expect(page.get_by_text(f'当前主机：{system} / {architecture}', exact=False)).to_be_visible()
                    expect(page.get_by_role('link', name=f'官方 {system} 安装说明', exact=True)).to_be_visible()
                    assert 'install_model_runtime.py' not in page.locator('pre').first.inner_text()
                    page.unroute('**/api/state', platform_fixture)
                checks.append('display-only Windows/Linux platform fixtures show matching instructions, no macOS command; not actual OS deployment')
                page.reload()
                page.get_by_label('模型名称', exact=True).select_option('spark-drift:4b-q4')
                page.get_by_label('本地服务', exact=True).fill(endpoint)
                page.get_by_role('button', name='保存模型选择', exact=True).click()
                expect(page.get_by_role('status').filter(has_text='模型选择已保存')).to_be_visible()
                page.get_by_role('button', name='检查部署条件', exact=True).click()
                expect(page.get_by_text('最近检查通过', exact=True)).to_be_visible(timeout=90000)
                checks.append('real runtime and official GGUF size/SHA-256 preflight')
                assert page.request.post(url + '/api/capture', data={'action': 'start'}).ok
                before = page.request.get(url + '/api/state').json()['frame_count']
                started = time.monotonic()
                page.get_by_role('button', name='启动本地服务', exact=True).click()
                deadline = started + GATES['start_timeout_seconds']
                while time.monotonic() < deadline:
                    tick = time.perf_counter()
                    current = page.request.get(url + '/api/state').json()
                    timings.append((time.perf_counter() - tick) * 1000)
                    if current['model']['connected'] and current['model']['operation'] is None: break
                    if current['model']['error']: raise RuntimeError(current['model']['error'])
                    page.wait_for_timeout(250)
                else: raise RuntimeError('Real model startup did not pass timeout gate')
                assert current['model']['owned'] and current['frame_count'] > before
                start_seconds = time.monotonic() - started
                expect(page.get_by_text('官方模型已连接', exact=True)).to_be_visible()
                page.get_by_role('button', name='查看服务日志', exact=True).click()
                expect(page.get_by_label('服务日志', exact=True)).to_contain_text('ollama', timeout=10000)
                checks.append('UI owned startup, live health and bounded logs; capture advances while starting')
                event = page.request.post(url + '/api/capture', data={'action': 'bookmark'}).json()['id']
                session = current['session']
                event_url = url + f'/api/sessions/{session}/incidents/{event}'
                page.goto(url + '/#review')
                page.get_by_role('button', name='请求模型复核', exact=True).click()
                expect(page.get_by_text('竞争解释与验证', exact=True)).to_be_visible(timeout=GATES['real_review_timeout_seconds'] * 1000)
                bundle = page.request.get(event_url).json()
                assert bundle['reviews'] and not bundle['errors']
                review = bundle['reviews'][-1]['payload']
                assert review['provenance'] == 'local_official_model'
                assert review['inference']['runtime']['weight_sha256']
                (args.output / 'real-review.json').write_text(json.dumps(bundle, ensure_ascii=False, indent=2))
                checks.append('real 4B structured inference from UI-started service with frozen incident evidence')
                page.goto(url + '/#models')
                expect(page.get_by_text('所选模型已驻留', exact=True)).to_be_visible(timeout=20000)
                page.evaluate('window.scrollTo(0, 0)')
                page.screenshot(path=str(args.output / 'desktop.png'), full_page=True, animations='disabled')
                page.set_viewport_size({'width': 390, 'height': 844})
                page.wait_for_function("document.querySelector('.sidebar').getBoundingClientRect().right <= 0")
                page.evaluate('window.scrollTo(0, 0)')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(args.output / 'mobile.png'), full_page=True, animations='disabled')
                page.set_viewport_size({'width': 1440, 'height': 1080})
                page.get_by_role('button', name='停止本地服务', exact=True).click()
                expect(page.get_by_role('button', name='启动本地服务', exact=True)).to_be_enabled(timeout=30000)
                stopped = page.request.get(url + '/api/state').json()['model']
                assert not stopped['owned'] and not stopped['connected'] and not stopped['loaded']
                checks.append('UI stop clears online and resident facts; desktop/mobile have no document overflow')
                # Keep the same isolated DB across an application restart.
                stop_api(server); server = None
                server = start_api()
                page.reload()
                expect(page.get_by_label('模型名称', exact=True)).to_have_value('spark-drift:4b-q4')
                expect(page.get_by_label('本地服务', exact=True)).to_have_value(endpoint)
                restored = page.request.get(url + '/api/state').json()['model']
                assert not restored['connected'] and not restored['owned']
                checks.append('saved selection survives API restart without automatic service startup')
                external = OwnedRuntime(Path(temporary) / 'external-model')
                external.start('4b', model_port)
                page.get_by_role('button', name='核验连接', exact=True).click()
                expect(page.get_by_text('官方模型已连接', exact=True)).to_be_visible(timeout=20000)
                expect(page.get_by_role('button', name='停止本地服务', exact=True)).to_be_disabled()
                assert page.request.post(url + '/api/model/stop').status == 409
                assert external.owned
                checks.append('external service connects but neither UI nor API can stop it')
                external.close()
                expect(page.get_by_text('服务未连接', exact=True)).to_be_visible(timeout=20000)
                checks.append('external service disappearance clears live connection automatically')
                # Verify application shutdown owns and cleans its child as well.
                page.get_by_role('button', name='启动本地服务', exact=True).click()
                expect(page.get_by_text('官方模型已连接', exact=True)).to_be_visible(timeout=180000)
                stop_api(server); server = None
                with socket.socket() as probe: probe.bind(('127.0.0.1', model_port))
                checks.append('API shutdown releases its owned model listener')
                browser.close()
            p95 = sorted(timings)[int((len(timings) - 1) * .95)]
            assert p95 <= GATES['state_p95_ms_max'] and not errors
            report = {'gates': GATES, 'checks': checks, 'errors': errors, 'start_seconds': start_seconds,
                      'state_p95_ms': p95, 'review_ms': review['inference']['elapsed_ms'],
                      'real_model': 'spark-drift:4b-q4', 'scope': 'M4 local deployment engineering; synthetic capture; no factory or semantic accuracy acceptance'}
            (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            if external is not None: external.close()
            if server is not None: stop_api(server)
            server_log.close()


if __name__ == '__main__': main()
