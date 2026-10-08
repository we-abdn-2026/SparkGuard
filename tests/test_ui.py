"""UI workflow tests run without a camera, network service or model weights."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.ui.workspace import Workspace

APP = Path(__file__).resolve().parents[1] / "src/ui/app.py"


def app_for(tmp_path):
    app = AppTest.from_file(str(APP), default_timeout=20)
    app.session_state.workspace = Workspace(tmp_path / "ui.db")
    return app.run()


def button(app, label):
    return next(item for item in app.button if item.label == label)


def test_mock_monitor_and_source_switch(tmp_path):
    app = app_for(tmp_path)
    assert not app.exception
    workspace = app.session_state.workspace
    assert workspace.monitor.latest["synthetic"]
    frame = workspace.monitor.frame_count
    button(app, "采样一帧").click().run()
    assert not app.exception
    assert workspace.monitor.frame_count == frame + 1
    app.radio[0].set_value("设置与演示").run()
    next(item for item in app.selectbox if item.label == "演示场景").set_value("失焦")
    button(app, "应用演示场景").click().run()
    app.radio[0].set_value("监测工作台").run()
    button(app, "采样一帧").click().run()
    assert not app.exception
    assert workspace.monitor.latest["rule_report"]["drift_type"] == "optical"
    workspace.close()


def test_capture_failure_pauses_without_normal_fallback(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path / "failure.db")
    previous = workspace.monitor.latest
    workspace.running = True
    def fail():
        raise RuntimeError("camera disconnected")
    monkeypatch.setattr(workspace.monitor, "read", fail)
    workspace.sample()
    assert not workspace.running
    assert workspace.monitor.latest is previous
    assert "disconnected" in workspace.monitor.capture_error
    workspace.close()
