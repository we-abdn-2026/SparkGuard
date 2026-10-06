"""Browser workflow verification using installed Edge; no browser downloads."""

import json
import argparse
from pathlib import Path
import time
import re

from playwright.sync_api import sync_playwright, expect
from PIL import Image, ImageStat

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "artifacts/screenshots"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--model", choices=["spark-drift:1.7b-q4", "spark-drift:4b-q4"],
                        default="spark-drift:1.7b-q4")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1080}, device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(args.url, wait_until="networkidle")
        page.get_by_role("heading", name="Spark Guard · 质检复核台").wait_for(timeout=30000)
        page.get_by_role("button", name="采样一帧").click()
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUTPUT / "desktop.png"), full_page=True)
        assert not page.get_by_test_id("stException").count(), page.locator("body").inner_text()
        results.append("desktop loaded and single-frame sampling succeeded")

        page.get_by_role("button", name="开始监测").click()
        page.get_by_role("button", name=re.compile("暂停$")).wait_for()
        page.wait_for_timeout(2000)
        page.get_by_role("button", name=re.compile("暂停$")).click()
        page.get_by_role("button", name="开始监测").wait_for()
        results.append("timed capture starts and pauses")

        page.get_by_role("textbox", name="模型名称", exact=True).fill(args.model)
        page.get_by_role("button", name="核验连接").click()
        page.get_by_text("官方模型已连接", exact=True).wait_for(timeout=15000)
        page.get_by_role("button", name="请求模型复核").click()
        page.get_by_text("竞争解释与验证", exact=True).wait_for(timeout=180000)
        assert not page.get_by_test_id("stException").count(), page.locator("body").inner_text()
        page.screenshot(path=str(OUTPUT / "model-review.png"), full_page=True)
        results.append("real local model review displayed")

        page.get_by_role("textbox", name="复核记录", exact=True).fill("浏览器测试记录：合成样本，待真实工位核验。")
        page.get_by_role("button", name="记录人工复核").click()
        page.get_by_text("已记录：证据不足", exact=True).wait_for()
        results.append("operator assessment saved against model snapshot")
        page.get_by_role("button", name="采样一帧").click()
        page.wait_for_timeout(1000)
        with page.expect_download() as download_event:
            page.get_by_role("button", name="导出证据").click()
        download = download_event.value
        download.save_as(str(ROOT / "artifacts/ui-evidence.json"))
        exported = json.loads((ROOT / "artifacts/ui-evidence.json").read_text(encoding="utf-8"))
        assert any(event["kind"] == "model_review" for event in exported["events"])
        assert any(event["kind"] == "human_review" for event in exported["events"])
        assert not exported["truncated"]
        sampled = [event["payload"] for event in exported["events"] if event["kind"] == "frame"]
        expect(page.get_by_test_id("stMetricValue").nth(3)).to_have_text(str(sampled[-1]["frame"]))
        results.append("download reflects latest sample and operator assessment")
        results.append("JSON evidence export includes real model review")
        page.get_by_role("tab", name="历史记录").click()
        page.get_by_role("heading", name="模型复核记录").wait_for()
        results.append("history view works")

        page.get_by_role("tab", name="运行证据").click()
        page.get_by_text("Spark-X2.5-4B" if "4b" in args.model else "Spark-X2.5-1.7B",
                         exact=True).wait_for(state="attached")
        results.append("evidence view matches selected official model")
        page.get_by_role("tab", name="工位监测").click()
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(1200)
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        page.screenshot(path=str(OUTPUT / "mobile.png"), full_page=True)
        assert not overflow, "Mobile page has horizontal overflow"
        results.append("mobile 390px layout has no horizontal page overflow")

        page.set_viewport_size({"width": 1440, "height": 1080})
        page.get_by_role("textbox", name="本地服务", exact=True).fill("http://example.org:11435")
        page.get_by_role("button", name="核验连接").click()
        page.get_by_text("Only loopback model endpoints are permitted", exact=True).wait_for()
        expect(page.get_by_role("button", name="请求模型复核")).to_be_disabled()
        page.get_by_role("textbox", name="本地服务", exact=True).fill("http://127.0.0.1:11435")
        page.get_by_role("button", name="核验连接").click()
        page.get_by_text("官方模型已连接", exact=True).wait_for()
        results.append("nonlocal endpoint rejected and local connection restored")
        page.get_by_role("button", name="重置基线").click()
        page.get_by_text("未建立基线", exact=True).wait_for()
        assert page.get_by_role("button", name="开始监测").is_disabled()
        page.get_by_role("button", name="采集正常基线").click()
        page.get_by_role("button", name="开始监测").wait_for()
        expect(page.get_by_role("button", name="开始监测")).to_be_enabled(timeout=30000)
        results.append("baseline reset blocks capture until recalibration")
        assert not errors, errors
        browser.close()
    pixel_checks = {}
    for name in ("desktop.png", "model-review.png", "mobile.png"):
        with Image.open(OUTPUT / name) as image:
            std = ImageStat.Stat(image.convert("RGB")).stddev
            assert max(std) > 10, f"{name} looks blank"
            pixel_checks[name] = {"dimensions": list(image.size), "rgb_stddev": std}
    (ROOT / "artifacts/ui-test.json").write_text(json.dumps({
        "observed": time.time(), "results": results, "page_errors": errors,
        "browser": "installed Edge / Playwright", "viewports": ["1440x1080", "390x844"],
        "url": args.url, "model": args.model, "pixel_checks": pixel_checks,
        "visual_inspection_performed": False,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=True))


if __name__ == "__main__":
    main()
