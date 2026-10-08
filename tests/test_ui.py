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


def test_baseline_reset_blocks_sampling_then_rebuilds(tmp_path):
    app = app_for(tmp_path)
    workspace = app.session_state.workspace
    app.radio[0].set_value("基线与漂移").run()
    assert not app.exception
    button(app, "重置基线").click().run()
    assert workspace.monitor.baseline is None
    app.radio[0].set_value("监测工作台").run()
    assert button(app, "开始监测").disabled
    assert button(app, "采样一帧").disabled
    app.radio[0].set_value("基线与漂移").run()
    button(app, "建立新基线").click().run()
    assert workspace.monitor.baseline is None
    app.checkbox[0].check()
    button(app, "建立新基线").click().run()
    assert not app.exception
    assert len(workspace.monitor.baseline["quality_samples"]) == 20
    assert workspace.monitor.latest is None
    app.radio[0].set_value("监测工作台").run()
    button(app, "采样一帧").click().run()
    assert workspace.monitor.latest["warmup"]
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


def test_event_review_without_model_and_persistence(tmp_path):
    app = app_for(tmp_path)
    workspace = app.session_state.workspace
    button(app, "标记当前帧待复核").click().run()
    app.radio[0].set_value("事件复核").run()
    assert not app.exception
    assert button(app, "请求模型复核").disabled
    next(item for item in app.text_area if item.label == "复核记录").set_value("合成样本，仅验证人工核验流程。")
    button(app, "记录人工复核").click().run()
    assert not app.exception
    assert any(item.value == "已记录：证据不足" for item in app.success)
    saved = workspace.monitor.store.events(workspace.monitor.session, kind="incident_assessment")
    assert saved[-1]["payload"]["frame"] == 12
    assert saved[-1]["payload"]["outcome"] == "insufficient_evidence"
    next(item for item in app.selectbox if item.label == "事件状态").set_value("待复核").run()
    assert any("暂无匹配事件" in item.value for item in app.info)
    workspace.close()
