"""Review immutable event evidence; human review does not require an LLM."""

import base64
from datetime import datetime
import json

import streamlit as st

from src.ui.workspace import DRIFT_LABELS, SOURCE_LABELS, Workspace

OUTCOMES = {"insufficient_evidence": "证据不足", "confirmed_change": "确认变化", "false_alarm": "误报"}


def render_review(workspace: Workspace) -> None:
    monitor = workspace.monitor
    monitor.poll_review()
    st.markdown('<div class="sg-eyebrow">EVIDENCE / 人工核验</div>', unsafe_allow_html=True)
    st.title("事件复核")
    st.caption("事件保存触发时的图像、基线和指标；之后采样或重建基线不会改写这份证据。")
    sessions = monitor.store.sessions()
    session_ids = [monitor.session] + [s["session"] for s in sessions if s["session"] != monitor.session]
    session = st.selectbox("采集会话", session_ids,
                           format_func=lambda s: "当前会话" if s == monitor.session else f"历史会话 · {s[:12]}")
    incidents = monitor.store.events(session, kind="incident")
    assessments = monitor.store.events(session, kind="incident_assessment", limit=10000)
    latest_assessments = {e["payload"]["incident_id"]: e["payload"] for e in assessments}
    state_filter = st.selectbox("事件状态", ["全部", "待复核", "已记录"])
    incidents = [e for e in incidents if state_filter == "全部" or
                 (e["id"] in latest_assessments) == (state_filter == "已记录")]
    if not incidents:
        st.info("暂无匹配事件。可在监测页标记当前帧，或应用 mock 扰动后采样触发事件。")
        return
    by_id = {e["id"]: e for e in incidents}
    def label(event_id):
        event = by_id[event_id]
        p = event["payload"]
        status = OUTCOMES[latest_assessments[event_id]["outcome"]] if event_id in latest_assessments else "待复核"
        return f"#{event_id} · {datetime.fromtimestamp(event['created']):%m-%d %H:%M:%S} · {DRIFT_LABELS[p['rule_report']['drift_type']]} · {status}"
    selected = st.selectbox("选择事件", list(reversed(by_id)), format_func=label)
    event = by_id[selected]
    payload = event["payload"]
    st.caption(f"{SOURCE_LABELS[payload['source']]} · 帧 {payload['frame']} · "
               f"基线 B{payload['baseline_generation']} · {'含软件扰动' if payload['injected'] else '无软件扰动'}")
    left, right = st.columns([2, 1], gap="large")
    with left:
        st.subheader("冻结的图像证据")
        if payload["synthetic"] or payload["injected"]:
            st.info("MOCK / 合成或软件扰动证据，不是真实缺陷标签。")
        st.image(base64.b64decode(payload["images"]["current"]), caption="事件发生时", width="stretch")
        previous, baseline = st.columns(2)
        with previous:
            if payload["images"]["previous"]:
                st.image(base64.b64decode(payload["images"]["previous"]), caption="前一采样画面", width="stretch")
        with baseline:
            st.image(base64.b64decode(payload["images"]["baseline"]), caption="该事件使用的基线", width="stretch")
    with right:
        st.subheader("测量事实")
        snapshot = payload["snapshot"]
        quality = snapshot["current_metrics"]["image_quality"]
        st.dataframe([{"指标": name, "当前": round(quality[key], 2),
                       "基线": round(snapshot["baseline"]["image_quality"][key], 2)}
                      for name, key in [("清晰度", "sharpness"), ("亮度", "brightness"), ("对比度", "contrast")]],
                     hide_index=True, width="stretch")
        if snapshot["warmup"]:
            st.warning("窗口样本不足，一致性统计仍在预热。")
        st.subheader("规则变化线索")
        st.write(DRIFT_LABELS[payload["rule_report"]["drift_type"]])
        for evidence in payload["rule_report"]["evidence"]:
            st.write(f"• {evidence}")
        st.caption("参考残差演示代理不提供真实产品缺陷判定。")

    st.subheader("原因假设 · 本地模型")
    context = st.text_area("现场补充记录", key=f"context_{selected}", max_chars=2000,
                           placeholder="例如：近期更换灯具，尚未检查曝光参数。")
    pending = monitor.pending is not None
    if st.button("请求模型复核", disabled=(session != monitor.session or pending or
                  workspace.verified_connection != (workspace.model, workspace.endpoint))):
        try:
            monitor.request_review(context, workspace.model, workspace.endpoint, incident_id=selected)
            st.rerun()
        except (RuntimeError, ValueError) as exc:
            st.error(str(exc))
    if not workspace.verified_connection:
        st.caption("模型未连接。可直接完成人工核验，或到设置页核验本地模型连接。")

    @st.fragment(run_every=1 if monitor.pending is not None else None)
    def model_panel():
        had_pending = monitor.pending is not None
        monitor.poll_review()
        if had_pending and monitor.pending is None:
            st.rerun()
        if monitor.pending is not None:
            st.info("本地模型正在复核冻结快照，结果尚未产生。")
        reviews = [e for e in monitor.store.events(session, kind="model_review")
                   if e["payload"].get("incident_id") == selected]
        failures = [e for e in monitor.store.events(session, kind="model_error")
                    if e["payload"].get("incident_id") == selected]
        if failures:
            st.error(f"最近推理失败：{failures[-1]['payload']['error']}")
        if reviews:
            review = reviews[-1]["payload"]
            analysis = review["analysis"]
            st.write(analysis["root_cause"])
            for warning in review.get("evidence_warnings", []):
                st.warning(warning)
            st.write("竞争解释与验证")
            for item in analysis.get("alternative_causes", []) + analysis.get("verification_steps", []):
                st.write(f"• {item}")
            with st.expander("原始模型响应与来源"):
                st.json(review)
        elif not failures and monitor.pending is None:
            st.info("该事件尚无模型结论。")
    model_panel()

    st.subheader("人工结论")
    st.caption("确认变化仅记录人工观察，不代表确认产品缺陷，也不会触发设备动作。")
    with st.form(f"assessment_{selected}"):
        outcome = st.selectbox("核验结论", list(OUTCOMES), format_func=OUTCOMES.get)
        note = st.text_area("复核记录", max_chars=2000, placeholder="记录检查了什么、观察结果及仍缺少的证据。")
        if st.form_submit_button("记录人工复核"):
            try:
                monitor.record_incident_assessment(session, selected, outcome, note)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
    if selected in latest_assessments:
        assessment = latest_assessments[selected]
        st.success(f"已记录：{OUTCOMES[assessment['outcome']]}")
        st.write(assessment["note"])
    event_assessments = [e for e in assessments if e["payload"]["incident_id"] == selected]
    with st.expander("人工记录历史"):
        st.json(event_assessments)
    model_evidence = [e for kind in ("model_review", "model_error")
                      for e in monitor.store.events(session, kind=kind)
                      if e["payload"].get("incident_id") == selected]
    st.download_button("导出事件证据", json.dumps({"event": event, "assessments": event_assessments,
                       "model_evidence": model_evidence},
                       ensure_ascii=False, indent=2).encode(), file_name=f"spark-event-{selected}.json",
                       mime="application/json")
