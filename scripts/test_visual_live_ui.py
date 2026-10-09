"""Chrome acceptance of actual isolated PaDiM inference on a generated video of public images."""

import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8503')
    parser.add_argument('--model', type=Path, default=ROOT / 'data/models/padim-pcb1-aligned')
    parser.add_argument('--manifest', type=Path, default=ROOT / 'artifacts/pose-study-pcb1/manifest.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'artifacts/ui-visual-live')
    args = parser.parse_args(); args.output.mkdir(parents=True, exist_ok=True)
    declared = json.loads(args.manifest.read_bytes())
    reference = cv2.imread(str(args.manifest.parent / declared['samples'][0]['path']))
    evaluations = [s for s in declared['samples'] if s['split'] == 'evaluation']
    frames = [cv2.imread(str(args.manifest.parent / s['path'])) for s in evaluations[:3]]
    video = args.output / 'public-workflow.avi'
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 5, (640,480))
    assert writer.isOpened()
    for frame in [reference] * 10 + frames + [np.zeros_like(reference)] + frames[:1]: writer.write(frame)
    writer.release()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width':1440, 'height':1100})
        errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(args.url + '/#settings')
        assert page.request.get(args.url + '/api/state').json()['source'] == 'synthetic', 'Dedicated workstation required'
        assert page.request.post(args.url + '/api/capture', data={'action':'pause'}).ok
        page.get_by_label('采集源', exact=True).select_option('video')
        page.get_by_label('本地视频路径', exact=True).fill(str(video.resolve()))
        with page.expect_response('**/api/source') as connected:
            page.get_by_role('button',name='连接采集源',exact=True).click()
        assert connected.value.ok
        page.get_by_label('视觉模型目录',exact=True).fill(str(args.model.resolve()))
        with page.expect_response('**/api/vision/connect', timeout=60000) as connected:
            page.get_by_role('button',name='连接／重载视觉模型',exact=True).click()
        assert connected.value.ok, connected.value.text()
        expect(page.get_by_text('已就绪',exact=True)).to_be_visible(timeout=10000)
        # Ten repeated public frames verify baseline mechanics, not scene stability or independent training.
        response = page.request.post(args.url + '/api/baseline',data={'count':10},timeout=30000)
        assert response.ok, response.text()
        baseline = page.request.get(args.url + '/api/state').json()['baseline']
        assert baseline['consistency']['confidence_mean'] is None
        page.goto(args.url + '/#monitor')
        records = []
        for index in range(5):
            expect(page.get_by_role('button',name='采样一帧',exact=True)).to_be_enabled(timeout=10000)
            page.get_by_role('button',name='采样一帧',exact=True).click()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                state = page.request.get(args.url + '/api/state').json()
                if not state['vision_runtime']['pending'] and state['latest'] and state['latest']['frame'] == 13+index: break
                time.sleep(.03)
            assert state['latest']['frame'] == 13+index, state
            records.append(state['latest']['detection'])
            if index == 3:
                assert records[-1]['status'] == 'error' and records[-1]['is_ng'] is None
                expect(page.get_by_text('姿态对齐：拒绝',exact=True)).to_be_visible(timeout=10000)
                page.locator('.toast').wait_for(state='detached')
                page.screenshot(path=str(args.output/'rejection.png'),full_page=True)
        assert records[-1]['status'] == 'ok'
        assert all(r['confidence'] is None for r in records)
        expect(page.get_by_text('本地视觉推理',exact=True)).to_be_visible()
        expect(page.get_by_text('姿态对齐：通过',exact=True)).to_be_visible()
        page.locator('.toast').wait_for(state='detached')
        page.screenshot(path=str(args.output/'desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        page.wait_for_function("document.querySelector('.sidebar').getBoundingClientRect().right <= 0")
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(args.output/'mobile.png'),full_page=True)
        page.goto(args.url + '/#settings')
        expect(page.get_by_text('已就绪',exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(args.output/'settings-mobile.png'),full_page=True)
        assert not errors, errors
        evidence = page.request.get(args.url + '/api/export').json()
        (args.output/'evidence.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
        # End-of-video preserves the last observation and explicitly pauses acquisition.
        ended = page.request.post(args.url + '/api/capture',data={'action':'sample'})
        assert ended.status == 409
        assert page.request.get(args.url + '/api/state').json()['capture_error']
        # Reconnect the same local video and verify continuous processing across navigation.
        assert page.request.post(args.url + '/api/source',data={'mode':'video','video':str(video.resolve())}).ok
        assert page.request.post(args.url + '/api/baseline',data={'count':10},timeout=30000).ok
        assert page.request.post(args.url + '/api/capture',data={'action':'start'}).ok
        page.goto(args.url + '/#baseline')
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = page.request.get(args.url + '/api/state').json()
            if not state['running'] and state['capture_error']: break
            time.sleep(.05)
        assert not state['running'] and state['capture_error']
        assert len(state['history']) == 5
        assert [r['detection']['status'] for r in state['history']] == ['ok','ok','ok','error','ok']
        assert page.request.delete(args.url + '/api/vision').ok
        assert page.request.get(args.url + '/api/state').json()['baseline'] is None
        assert page.request.post(args.url + '/api/source',data={'mode':'synthetic'}).ok
        assert page.request.post(args.url + '/api/baseline',data={'count':20}).ok
        report = {'scope':'Actual ResNet18/PaDiM process; generated MJPG from public images, repeated baseline frames and synthetic blank; no physical camera or factory validation',
                  'checks':['model load','visual baseline','live video frame identity','alignment rejection remains unavailable','next-frame recovery','null confidence','continuous inference across navigation','video EOF pauses capture','model switch resets baseline','desktop/390px layout'],
                  'statuses':[r['status'] for r in records],'console_errors':errors}
        (args.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
        browser.close(); print(json.dumps(report,ensure_ascii=False))


if __name__ == '__main__': main()
