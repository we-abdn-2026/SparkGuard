"""Streamlit entry point: python run.py (no model required for mock observation)."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from src.ui.monitor_page import render_monitor
from src.ui.review_page import render_review
from src.ui.baseline_page import render_baseline
from src.ui.settings_page import render_settings
from src.ui.theme import apply_theme
from src.ui.workspace import Workspace


def main() -> None:
    st.set_page_config(page_title="Spark Guard · 质检复核台", page_icon="◈", layout="wide")
    apply_theme()
    if "workspace" not in st.session_state:
        st.session_state.workspace = Workspace()
    workspace = st.session_state.workspace
    with st.sidebar:
        st.markdown('<div class="sg-eyebrow">LOCAL VISION / HUMAN REVIEW</div>'
                    '<div class="sg-brand">◈ Spark Guard</div>', unsafe_allow_html=True)
        st.caption("工业视觉 · 旁路复核台")
        page = st.radio("工作区", ["监测工作台", "事件复核", "基线与漂移", "设置与演示"], label_visibility="collapsed")
        st.divider()
        st.caption("GRAPHITE / 石墨\n\n图像证据 → 变化线索 → 人工核验")
        st.caption("本地模型未接入也可使用监测与演示。")
    if page != "监测工作台":
        workspace.running = False
    if page == "监测工作台":
        render_monitor(workspace)
    elif page == "事件复核":
        render_review(workspace)
    elif page == "基线与漂移":
        render_baseline(workspace)
    else:
        render_settings(workspace)


if __name__ == "__main__":
    main()
