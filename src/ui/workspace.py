"""Per-browser monitoring state; synthetic frames use the real measurement path."""

from pathlib import Path

from src.pipeline import Monitor

SCENARIOS = {
    "无扰动": "none", "失焦": "focus_change", "光照衰减": "light_fade",
    "位置偏移": "position_shift", "镜头污染": "camera_dirty",
    "角度变化": "angle_change", "环境光变化": "ambient_change",
    "合成表面划痕": "product_defect",
}
DRIFT_LABELS = {
    "none": "未触发规则", "optical": "光学变化", "illumination": "光照变化",
    "mechanical": "位置／稳定性变化", "product": "检测结果变化", "unknown": "原因待核验",
}
SOURCE_LABELS = {"synthetic": "MOCK · 合成 PCB", "camera": "真实摄像头", "video": "本地视频"}


class Workspace:
    def __init__(self, db_path: Path | None = None):
        self.monitor = Monitor(db_path)
        self.running = False
        self.scenario = "none"
        self.intensity = 0.8
        self.model = self.monitor.settings["model"]["name"]
        self.endpoint = self.monitor.settings["model"]["endpoint"]
        self.verified_connection: tuple[str, str] | None = None
        self.connection_error = ""
        self.monitor.open_source("synthetic")
        self.monitor.calibrate(self.monitor.settings["monitoring"]["baseline_samples"])
        self.sample(12)

    def sample(self, count: int = 1) -> None:
        try:
            for _ in range(count):
                self.monitor.process(self.monitor.read(), self.scenario, self.intensity)
            self.monitor.capture_error = ""
        except (RuntimeError, ValueError) as exc:
            self.running = False
            self.monitor.capture_error = str(exc)

    def open_source(self, mode: str, device: int = 0, video: Path | None = None) -> None:
        self.running = False
        self.monitor.open_source(mode, device=device, video=video)
        self.scenario = "none"

    def close(self) -> None:
        self.running = False
        self.monitor.close()
