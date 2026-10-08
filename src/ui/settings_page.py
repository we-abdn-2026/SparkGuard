"""Explicit acquisition and synthetic perturbation controls."""

from pathlib import Path

import streamlit as st

from src.llm import SparkXClient
from src.ui.workspace import SCENARIOS, SOURCE_LABELS, Workspace


def render_settings(workspace: Workspace) -> None:
    st.title("设置与演示")
    st.caption("切换采集源后需要重新建立基线。软件扰动不会改变摄像头或生产设备。")
    with st.form("source_form"):
        mode = st.selectbox("采集源", list(SOURCE_LABELS), format_func=SOURCE_LABELS.get)
        device = st.number_input("摄像头编号", min_value=0, max_value=16, value=0)
        video = st.text_input("本地视频路径", placeholder="/path/to/inspection.mp4")
        if st.form_submit_button("连接采集源"):
            try:
                if mode == "video" and (not video.strip() or not Path(video).is_file()):
                    raise ValueError("请选择存在的本地视频文件")
                workspace.open_source(mode, int(device), Path(video) if mode == "video" else None)
                st.success("采集源已连接，请回到监测页采集正常基线。")
            except (RuntimeError, ValueError) as exc:
                st.error(str(exc))
    st.subheader("MOCK 扰动演示")
    st.caption("扰动标签仅用于演示与追溯，不作为模型的原因提示。")
    with st.form("simulation_form"):
        scenario = st.selectbox("演示场景", list(SCENARIOS),
                                index=list(SCENARIOS.values()).index(workspace.scenario))
        intensity = st.slider("扰动强度", 0.0, 1.0, workspace.intensity, step=0.1)
        if st.form_submit_button("应用演示场景"):
            workspace.scenario = SCENARIOS[scenario]
            workspace.intensity = intensity
            st.success("场景已应用，下一帧开始生效。")
    st.subheader("本地证据")
    st.download_button("导出证据", workspace.monitor.export(), file_name="spark-guard-evidence.json",
                       mime="application/json")
    st.subheader("本地模型")
    st.caption("可选功能。未部署模型时仍可人工复核；连接失败不会生成模拟模型结论。")
    workspace.model = st.text_input("模型名称", workspace.model)
    workspace.endpoint = st.text_input("本地服务", workspace.endpoint)
    if workspace.verified_connection != (workspace.model, workspace.endpoint):
        workspace.verified_connection = None
    if st.button("核验连接"):
        try:
            client = SparkXClient(workspace.model, base_url=workspace.endpoint)
            if not client.initialize():
                raise RuntimeError(client.last_error)
            workspace.verified_connection = (workspace.model, workspace.endpoint)
            workspace.connection_error = ""
        except (ValueError, RuntimeError) as exc:
            workspace.verified_connection = None
            workspace.connection_error = str(exc)
    if workspace.verified_connection:
        st.success("官方模型已连接")
    elif workspace.connection_error:
        st.error(workspace.connection_error)
    else:
        st.info("模型尚未连接。")
