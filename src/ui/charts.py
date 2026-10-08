"""Charts render observed metrics and the exact baseline used for comparison."""

import plotly.graph_objects as go
import numpy as np

from src.ui.theme import COLORS, chart_style

METRICS = {"清晰度": "sharpness", "亮度": "brightness", "对比度": "contrast", "噪声代理": "noise_level"}


def trend_chart(history, baseline, metric: str):
    items = list(history)
    figure = go.Figure()
    figure.add_scatter(
        x=[r["frame"] for r in items],
        y=[r["rule_report"]["metrics"]["image_quality"][metric] for r in items],
        mode="lines+markers", name="当前测量", line={"color": COLORS["good"], "width": 2},
        marker={"size": 4},
    )
    if baseline:
        figure.add_hline(y=baseline["image_quality"][metric], line_dash="dash",
                         line_color=COLORS["baseline"], annotation_text="基线均值")
    anomalous = [r for r in items if r["rule_report"]["drift_detected"]]
    if anomalous:
        figure.add_scatter(x=[r["frame"] for r in anomalous],
                           y=[r["rule_report"]["metrics"]["image_quality"][metric] for r in anomalous],
                           mode="markers", name="触发规则的帧", marker={"color": COLORS["error"], "symbol": "x", "size": 8})
    figure.update_xaxes(title="采样帧")
    return chart_style(figure)


def distribution_chart(baseline_samples, current_samples, metric: str):
    baseline = [item[metric] for item in baseline_samples]
    current = [item[metric] for item in current_samples]
    figure = go.Figure()
    if not baseline or not current:
        return chart_style(figure)
    bins = np.histogram_bin_edges(baseline + current, bins=16)
    centers = (bins[:-1] + bins[1:]) / 2
    for label, values, color in [("基线样本", baseline, COLORS["baseline"]),
                                  ("当前窗口", current, COLORS["good"])]:
        counts, _ = np.histogram(values, bins=bins)
        figure.add_bar(x=centers, y=counts / len(values), name=label, marker_color=color,
                       opacity=0.75, customdata=counts,
                       hovertemplate="区间中心 %{x:.2f}<br>占比 %{y:.1%}<br>样本 %{customdata}<extra>%{fullData.name}</extra>")
    figure.update_layout(barmode="group")
    figure.update_yaxes(title="样本占比", tickformat=".0%")
    return chart_style(figure, height=310)
