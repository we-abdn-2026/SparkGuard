"""One local workstation per process, with serialized capture and explicit lifecycle."""

from pathlib import Path
import threading
import time

import cv2

from src.pipeline import Monitor


class Workstation:
    def __init__(self, database: Path | None = None):
        self.monitor = Monitor(database)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.running = False
        self.scenario = "none"
        self.intensity = 0.8
        self.model = self.monitor.settings["model"]["name"]
        self.endpoint = self.monitor.settings["model"]["endpoint"]
        self.model_connected = False
        self.model_error = ""
        self.monitor.open_source("synthetic")
        self.monitor.calibrate()
        for _ in range(12):
            self.sample()
        self.thread = threading.Thread(target=self._loop, name="workstation", daemon=True)

    def start(self):
        self.thread.start()

    def _loop(self):
        interval = self.monitor.settings["monitoring"]["refresh_seconds"]
        next_capture = time.monotonic()
        while not self.stop.wait(0.15):
            with self.lock:
                self.monitor.poll_review()
                if self.running and time.monotonic() >= next_capture:
                    try:
                        self.sample()
                    except (RuntimeError, ValueError, cv2.error):
                        pass  # sample preserves the capture failure in state
                    next_capture = time.monotonic() + interval

    def sample(self):
        try:
            self.monitor.process(self.monitor.read(), self.scenario, self.intensity)
            self.monitor.capture_error = ""
        except (RuntimeError, ValueError, cv2.error) as exc:
            self.running = False
            self.monitor.capture_error = str(exc)
            raise RuntimeError(str(exc)) from exc

    def state(self):
        m = self.monitor
        return {
            "session": m.session, "running": self.running, "source": m.source,
            "scenario": self.scenario, "intensity": self.intensity,
            "frame_count": m.frame_count, "baseline": m.baseline, "latest": m.latest,
            "history": list(m.history), "capture_error": m.capture_error,
            "thresholds": m.detector.thresholds, "baseline_generation": m.baseline_generation,
            "model": {"name": self.model, "endpoint": self.endpoint, "connected": self.model_connected,
                      "error": self.model_error, "pending": m.pending is not None,
                      "review_error": m.review_error},
        }

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=10)
        with self.lock:
            self.running = False
            self.monitor.close()
