"""Live side-channel observation, without any production actuation."""

import streamlit as st

from src.ui.charts import METRICS, trend_chart
from src.ui.workspace import DRIFT_LABELS, SOURCE_LABELS, Workspace


def render_monitor(workspace: Workspace) -> None:
    monitor = workspace.monitor
    st.markdown('<div class="sg-eyebrow">OBSERVATION / 工位观测</div>', unsafe_allow_html=True)
    st.title("监测工作台")
    st.caption(f"{SOURCE_LABELS[monitor.source]} · 旁路观测与人工核验 · 不控制生产设备")
    if monitor.source == "synthetic":
        st.info("MOCK 演示：图像为合成样本，指标由本地视觉算法计算；不代表真实缺陷或产线效果。")
    controls = st.columns([1, 1, 1, 2])
    with controls[0]:
        if st.button("暂停监测" if workspace.running else "开始监测", type="primary",
                     disabled=monitor.baseline is None, width="stretch"):
            workspace.running = not workspace.running
            st.rerun()
    with controls[1]:
        if st.button("采样一帧", disabled=monitor.baseline is None or workspace.running, width="stretch"):
            workspace.sample()
    with controls[2]:
        if st.button("采集正常基线", disabled=workspace.running, width="stretch"):
            try:
                monitor.calibrate(monitor.settings["monitoring"]["baseline_samples"])
            except (RuntimeError, ValueError) as exc:
                monitor.capture_error = str(exc)
    with controls[3]:
        st.caption(f"{'监测中' if workspace.running else '已暂停'} · "
                   f"{'基线 B' + str(monitor.baseline_generation) if monitor.baseline else '未建立基线'} · "
                   f"当前扰动：{workspace.scenario if workspace.scenario != 'none' else '无'}")

    @st.fragment(run_every=monitor.settings["monitoring"]["refresh_seconds"] if workspace.running else None)
    def live_panel():
        if workspace.running:
            workspace.sample()
            if monitor.capture_error:
                st.rerun()
        if monitor.capture_error:
            st.error(f"采集失败：{monitor.capture_error}。当前画面为最后成功采样，不代表实时状态。")
        latest = monitor.latest
        values = latest["rule_report"]["metrics"]["image_quality"] if latest else {}
        columns = st.columns(4)
        for col, label, key in zip(columns[:3], ["清晰度", "亮度", "对比度"], ["sharpness", "brightness", "contrast"]):
            with col:
                st.metric(label, f"{values[key]:.1f}" if key in values else "—")
        with columns[3]:
            st.metric("已采样帧", str(monitor.frame_count))
        image_col, evidence_col = st.columns([2.2, 1], gap="large")
        with image_col:
            st.subheader("图像证据")
            current, reference = st.columns([1.6, 1])
            with current:
                if monitor.last_frame is not None:
                    st.image(monitor.last_frame, channels="BGR", caption="当前画面 · 原始色彩", width="stretch")
                else:
                    st.info("采集基线后开始采样。")
            with reference:
                if monitor.baseline_frame is not None:
                    st.image(monitor.baseline_frame, channels="BGR", caption="基线参考画面", width="stretch")
        with evidence_col:
            st.subheader("测量与规则")
            if latest:
                report = latest["rule_report"]
                label = DRIFT_LABELS[report["drift_type"]]
                (st.warning if report["drift_detected"] else st.success)(label)
                if latest["warmup"]:
                    st.warning(f"一致性统计预热：{latest['window_count']}/10 帧，尚无完整窗口结论。")
                for evidence in report["evidence"]:
                    st.write(f"• {evidence}")
                st.caption(f"视觉处理 {latest['vision_ms']:.1f} ms · 参考残差为演示代理")
                st.caption("规则只描述变化线索，原因需要人工核验。")
            else:
                st.info("尚无测量结果。")
        st.subheader("指标趋势")
        metric = st.selectbox("趋势指标", list(METRICS), key="trend_metric")
        st.plotly_chart(trend_chart(monitor.history, monitor.baseline, METRICS[metric]), width="stretch")
        if st.button("标记当前帧待复核", disabled=latest is None):
            event_id = monitor.capture_incident()
            st.success(f"已保存事件 #{event_id}，可在事件复核页查看冻结的图像与指标。")

    live_panel()
