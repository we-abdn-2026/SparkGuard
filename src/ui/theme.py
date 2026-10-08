"""Graphite palette shared by the workbench and its charts."""

import streamlit as st

COLORS = {
    "background": "#121416", "panel": "#1B1E22", "hover": "#252A30",
    "border": "#343B44", "text": "#E8EDF2", "muted": "#A7B0BC",
    "accent": "#FF8A3D", "good": "#4CC9A4", "warning": "#F2C45D",
    "error": "#F2747D", "baseline": "#78A9FF",
}


def apply_theme() -> None:
    st.markdown("""<style>
    .stApp { background: #121416; color: #E8EDF2; }
    .block-container { padding-top: 2rem; padding-bottom: 2rem; max-width: 1680px; }
    [data-testid="stSidebar"] { background: #1B1E22; border-right: 1px solid #343B44; }
    [data-testid="stMetric"] { background: #1B1E22; border: 1px solid #343B44;
        border-radius: 8px; padding: 14px 18px; }
    [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
    [data-testid="stCaptionContainer"] { color: #A7B0BC; }
    [data-testid="stBaseButton-primary"] { color: #121416; font-weight: 650; }
    h1 { letter-spacing: -.035em; } h2, h3 { letter-spacing: -.02em; }
    .sg-eyebrow { color: #FF8A3D; font-size: .72rem; letter-spacing: .16em; font-weight: 700; }
    .sg-brand { font-size: 1.55rem; font-weight: 750; letter-spacing: -.04em; }
    @media (max-width: 640px) {
        .block-container { padding: 1rem; }
        [data-testid="stMetric"] { padding: 10px; }
    }
    </style>""", unsafe_allow_html=True)


def chart_style(figure, height: int = 255):
    figure.update_layout(
        template="plotly_dark", paper_bgcolor=COLORS["background"],
        plot_bgcolor=COLORS["background"], font={"color": COLORS["muted"]},
        margin={"l": 12, "r": 12, "t": 24, "b": 12}, height=height,
        legend={"orientation": "h", "y": 1.15},
        hovermode="x unified",
    )
    figure.update_xaxes(gridcolor=COLORS["hover"], zeroline=False)
    figure.update_yaxes(gridcolor=COLORS["hover"], zeroline=False)
    return figure
