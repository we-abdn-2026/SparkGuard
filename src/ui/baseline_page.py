"""Baseline lifecycle and descriptive window comparison, without invented drift tests."""

from datetime import datetime

import streamlit as st

from src.ui.charts import METRICS, distribution_chart, trend_chart
from src.ui.workspace import SOURCE_LABELS, Workspace


def render_baseline(workspace: Workspace) -> None:
    monitor = workspace.monitor
    baseline = monitor.baseline
    st.markdown('<div class="sg-eyebrow">REFERENCE / 基线与变化</div>', unsafe_allow_html=True)
    st.title("基线与漂移")
    st.caption("以同一工位的参考样本解释变化；基线重建会清空当前窗口，历史事件仍保留原始证据。")
    if baseline is None:
        st.warning("未建立基线。完成正常取景后采集参考样本，才能开始监测。")
    else:
        cols = st.columns(4)
        for col, label, value in zip(cols, ["当前基线", "参考样本", "当前窗口", "采集来源"],
                                    [f"B{baseline['generation']}", str(baseline["sample_count"]),
                                     str(len(monitor.detector.consistency_tracker.records)), SOURCE_LABELS[baseline["source"]]]):
            with col:
                st.metric(label, value)
        st.caption(f"建立于 {datetime.fromtimestamp(baseline['created']):%Y-%m-%d %H:%M:%S} · "
                   f"{baseline.get('operator_note') or '未填写现场说明'}")
        if baseline["source"] == "synthetic":
            st.info("MOCK 基线：固定合成样本可能没有自然波动，不能据此估计真实产线分布。")
        latest = monitor.latest
        if latest is None:
            st.info("基线已就绪，尚未采样当前窗口。")
        else:
            if latest["warmup"]:
                st.warning(f"证据不足：当前窗口仅 {latest['window_count']} 帧，至少需要 10 帧计算一致性统计。")
            quality = latest["rule_report"]["metrics"]["image_quality"]
            changes = latest["rule_report"]["metrics"]["image_drift"].get("changes", {})
            rows = [{"指标": label, "基线均值": round(baseline["image_quality"][key], 2),
                     "最新测量": round(quality[key], 2),
                     "相对变化": f"{changes.get(key.replace('noise_level', 'noise') + '_change', 0):+.1%}"}
                    for label, key in METRICS.items()]
            st.subheader("基线与最新测量")
            st.dataframe(rows, hide_index=True, width="stretch")
            metric_label = st.selectbox("对比指标", list(METRICS), key="baseline_metric")
            metric = METRICS[metric_label]
            history = list(monitor.history)[-monitor.settings["monitoring"]["window_size"]:]
            current_samples = [r["rule_report"]["metrics"]["image_quality"] for r in history]
            current, distribution = st.columns(2)
            with current:
                st.subheader("当前窗口趋势")
                st.plotly_chart(trend_chart(history, baseline, metric), width="stretch")
            with distribution:
                st.subheader("样本分布对照")
                if baseline.get("quality_samples"):
                    st.plotly_chart(distribution_chart(baseline["quality_samples"], current_samples, metric), width="stretch")
                else:
                    st.info("此基线没有保存逐样本指标，无法还原分布。")
            st.caption("分布图为描述性对照，不是统计显著性检验。相对变化采用 max(基线均值, 1) 作分母，以避免零基线失真。")
            st.subheader("位置与配准可靠性")
            registration = latest["rule_report"]["metrics"]["image_drift"].get("registration", {})
            if registration.get("response", 0) <= 0.25:
                st.warning("配准证据不足：响应不高于 0.25，位移数值不能作为可靠的位置变化依据。")
            else:
                st.write(f"水平 {registration['shift_x']:+.2f} px · 垂直 {registration['shift_y']:+.2f} px · "
                         f"配准响应 {registration['response']:.3f}")
            with st.expander("当前规则阈值与适用范围"):
                st.json(monitor.detector.thresholds)
                st.caption("平移规则额外要求：位移大于 8 px 且配准响应大于 0.25。阈值仅是演示规则，不等同于工业验收标准。")

    st.subheader("基线管理")
    st.caption("参考采集不应用软件扰动。真实采集前请先确认现场取景与工况合适。")
    with st.form("baseline_capture"):
        count = st.number_input("基线样本数", min_value=10, max_value=100,
                                value=monitor.settings["monitoring"]["baseline_samples"])
        note = st.text_input("基线说明", placeholder="例如：工位 A，灯具与取景核验完成。", max_chars=2000)
        confirmed = st.checkbox("确认以当前取景建立新的参考基线")
        if st.form_submit_button("建立新基线"):
            if not confirmed:
                st.error("请先确认当前取景适合作为参考基线。")
            else:
                try:
                    monitor.calibrate(int(count), note)
                    workspace.running = False
                    st.rerun()
                except (RuntimeError, ValueError) as exc:
                    st.error(f"基线采集失败：{exc}")
    with st.expander("清空当前基线"):
        st.caption("清空后停止监测，重新采集基线才能恢复。历史事件与人工记录不会删除。")
        if st.button("重置基线", disabled=baseline is None):
            workspace.running = False
            monitor.reset_baseline()
            st.rerun()
    with st.expander("当前会话的基线版本"):
        versions = monitor.store.events(monitor.session, kind="baseline")
        st.dataframe([{"版本": f"B{e['payload']['generation']}",
                       "建立时间": datetime.fromtimestamp(e["created"]).isoformat(timespec="seconds"),
                       "样本数": e["payload"]["sample_count"], "来源": SOURCE_LABELS[e["payload"]["source"]],
                       "说明": e["payload"].get("operator_note", "")}
                      for e in versions], hide_index=True, width="stretch")
