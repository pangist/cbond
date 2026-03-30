"""Streamlit 应用层。

本文件负责编排页面交互、缓存、参数输入与图表渲染。与数据层和分析层相比，
这里尽量不写业务口径，而是将页面需要的结果按需从下层函数取得并展示。

当前页面层的重点职责包括：

1. 用侧边栏参数统一驱动各页面样本口径。
2. 通过 cache_data 对页面级报表做缓存。
3. 在字段结构升级后通过 cache version 主动淘汰旧缓存。
4. 对旧缓存缺少的新字段做兼容兜底，降低运行时 KeyError 风险。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from cbond_app.analysis import (
    AnalysisConfig,
    aggregate_daily_metrics,
    build_attachment_chart_bundle,
    build_bond_floor_report,
    build_conversion_event_report,
    build_ct_cross_section,
    build_ct_history_bundle,
    build_mr_pricing_report,
    build_mr_single_bond_detail,
    build_valuation_history_bundle,
    bucket_snapshot,
    build_detail_table,
    build_factor_report,
    build_regime_table,
    build_stage_table,
    build_trigger_monitor,
    build_weekly_review,
    format_factor_summary,
    find_latest_bond_floor_coverage_date,
    nearest_available_date,
    prepare_snapshot,
    valuation_summary_table,
)
from cbond_app.data import DEFAULT_DATA_PATH, available_dates, clear_data_caches, data_overview, latest_complete_data_date, load_panel


st.set_page_config(
    page_title="可转债分析框架",
    page_icon="CB",
    layout="wide",
    initial_sidebar_state="expanded",
)


PAGE_OPTIONS = ["市场概览", "周度复盘", "估值分层", "转股价事件", "债底分析", "MR定价复现", "树路径可视化", "财通截面", "时间序列", "触发监控", "评级行业", "因子表现", "个券明细", "方法说明"]
HISTORY_CACHE_VERSION = 3
BOND_FLOOR_CACHE_VERSION = 2
TIME_SERIES_START_DATE = pd.Timestamp("2010-01-01")


def config_to_tuple(config: AnalysisConfig) -> tuple[bool, float, float, float]:
    """将配置对象转换为可哈希元组，供 Streamlit 缓存键使用。"""
    return (
        config.exclude_double_high,
        config.price_threshold,
        config.premium_threshold,
        config.min_remaining_size_billion,
    )


def config_from_tuple(values: tuple[bool, float, float, float]) -> AnalysisConfig:
    """将缓存键中的元组还原为分析配置对象。"""
    return AnalysisConfig(
        exclude_double_high=values[0],
        price_threshold=values[1],
        premium_threshold=values[2],
        min_remaining_size_billion=values[3],
    )


@st.cache_data(show_spinner=False)
def get_history_cached(data_path: str, config_values: tuple[bool, float, float, float], cache_version: int) -> pd.DataFrame:
    """缓存市场历史聚合结果。

    Parameters
    ----------
    data_path
        当前数据目录。
    config_values
        可哈希配置元组，用作缓存键的一部分。
    cache_version
        历史聚合缓存版本号，用于在字段结构调整后主动失效旧缓存。

    Returns
    -------
    pandas.DataFrame
        市场历史聚合结果。
    """
    panel = load_panel(data_path)
    return aggregate_daily_metrics(panel, config_from_tuple(config_values))


@st.cache_data(show_spinner=False)
def get_snapshot_bundle_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> tuple[pd.DataFrame, pd.Timestamp | None, dict[str, object]]:
    """缓存指定交易日的截面快照、周参考日和数据概览。

    Parameters
    ----------
    data_path
        当前数据目录。
    as_of_date
        当前分析交易日，使用字符串形式以便参与 Streamlit 缓存键。
    config_values
        可哈希配置元组。

    Returns
    -------
    tuple[pandas.DataFrame, pandas.Timestamp | None, dict[str, object]]
        截面快照、周度参考交易日和数据概览。
    """
    panel = load_panel(data_path)
    config = config_from_tuple(config_values)
    snapshot, week_ref_date = prepare_snapshot(panel, data_path, pd.Timestamp(as_of_date), config)
    overview = data_overview(panel, data_path)
    return snapshot, week_ref_date, overview


@st.cache_data(show_spinner=False)
def get_factor_report_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, object]:
    """缓存因子回测结果。

    因子页是项目中最重的页面，因此单独缓存，避免切换页面时反复计算。

    Parameters
    ----------
    data_path
        当前数据目录。
    as_of_date
        当前分析交易日字符串。
    config_values
        可哈希配置元组。

    Returns
    -------
    dict[str, object]
        因子页完整报表结果。
    """
    panel = load_panel(data_path)
    config = config_from_tuple(config_values)
    history = get_history_cached(data_path, config_values, HISTORY_CACHE_VERSION)
    return build_factor_report(panel, history, pd.Timestamp(as_of_date), config)


@st.cache_data(show_spinner=False)
def get_ct_cross_section_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, pd.DataFrame]:
    """缓存财通式截面监控结果。"""
    snapshot, _, _ = get_snapshot_bundle_cached(data_path, as_of_date, config_values)
    return build_ct_cross_section(snapshot)


@st.cache_data(show_spinner=False)
def get_ct_history_cached(
    data_path: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, pd.DataFrame]:
    """缓存财通式截面监控页的历史时序结果。"""
    panel = load_panel(data_path)
    return build_ct_history_bundle(panel, config_from_tuple(config_values))


@st.cache_data(show_spinner=False)
def get_attachment_chart_cached(
    data_path: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, pd.DataFrame]:
    """缓存时间序列页新增的历史时序结果。"""
    panel = load_panel(data_path)
    return build_attachment_chart_bundle(panel, config_from_tuple(config_values))


@st.cache_data(show_spinner=False)
def get_trigger_report_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, pd.DataFrame]:
    """缓存触发监控结果。"""
    snapshot, _, _ = get_snapshot_bundle_cached(data_path, as_of_date, config_values)
    return build_trigger_monitor(snapshot)


@st.cache_data(show_spinner=False)
def get_detail_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> pd.DataFrame:
    """缓存个券明细结果。"""
    snapshot, _, _ = get_snapshot_bundle_cached(data_path, as_of_date, config_values)
    return build_detail_table(snapshot)


@st.cache_data(show_spinner=False)
def get_conversion_event_report_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> dict[str, pd.DataFrame]:
    """缓存转股价事件库和下修回溯结果。"""
    panel = load_panel(data_path)
    return build_conversion_event_report(panel, data_path, pd.Timestamp(as_of_date), config_from_tuple(config_values))


@st.cache_data(show_spinner=False)
def get_bond_floor_report_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
    cache_version: int,
) -> dict[str, pd.DataFrame]:
    """缓存债底分析页结果。"""
    panel = load_panel(data_path)
    return build_bond_floor_report(panel, data_path, pd.Timestamp(as_of_date), config_from_tuple(config_values))


@st.cache_data(show_spinner=False)
def get_mr_pricing_report_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
    pricing_values: tuple[float, float, int, int, str, float],
) -> dict[str, pd.DataFrame]:
    """缓存 MR 定价复现页结果。"""
    panel = load_panel(data_path)
    return build_mr_pricing_report(
        panel,
        data_path,
        pd.Timestamp(as_of_date),
        config_from_tuple(config_values),
        risk_free_rate=pricing_values[0],
        recovery_rate=pricing_values[1],
        step_count=pricing_values[2],
        hist_vol_window=pricing_values[3],
        volatility_source=pricing_values[4],
        manual_volatility=pricing_values[5],
    )


@st.cache_data(show_spinner=False)
def get_mr_single_bond_detail_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
    pricing_values: tuple[float, float, int, int, str, float],
    selected_code: str,
) -> dict[str, pd.DataFrame]:
    """缓存 MR 页单券详细树定价结果。"""
    panel = load_panel(data_path)
    return build_mr_single_bond_detail(
        panel,
        data_path,
        pd.Timestamp(as_of_date),
        config_from_tuple(config_values),
        selected_code,
        risk_free_rate=pricing_values[0],
        recovery_rate=pricing_values[1],
        step_count=pricing_values[2],
        hist_vol_window=pricing_values[3],
        volatility_source=pricing_values[4],
        manual_volatility=pricing_values[5],
    )


@st.cache_data(show_spinner=False)
def get_latest_bond_floor_coverage_date_cached(
    data_path: str,
    as_of_date: str,
    config_values: tuple[bool, float, float, float],
) -> str | None:
    """缓存债底页最近有现金流覆盖的交易日。"""
    panel = load_panel(data_path)
    result = find_latest_bond_floor_coverage_date(panel, data_path, pd.Timestamp(as_of_date), config_from_tuple(config_values))
    return result.strftime("%Y-%m-%d") if result is not None else None


@st.cache_data(show_spinner=False)
def get_valuation_history_cached(data_path: str, config_values: tuple[bool, float, float, float]) -> dict[str, pd.DataFrame]:
    """缓存估值分层页的平价区间历史时序结果。

    Parameters
    ----------
    data_path
        当前数据目录。
    config_values
        可哈希配置元组。

    Returns
    -------
    dict[str, pandas.DataFrame]
        各平价区间转股溢价率、纯债溢价率、纯债YTM和券数历史宽表。
    """
    panel = load_panel(data_path)
    return build_valuation_history_bundle(panel, config_from_tuple(config_values))


def inject_style() -> None:
    """注入页面自定义样式。"""
    st.markdown(
        """
        <style>
        :root {
            --bg: #f4efe6;
            --paper: #fffdf8;
            --ink: #18222f;
            --muted: #5d6b78;
            --line: rgba(24, 34, 47, 0.08);
            --brand: #b42318;
            --accent: #d9822b;
            --warn: #7a1912;
        }
        .stApp {
            background:
                radial-gradient(circle at top left, rgba(180, 35, 24, 0.10), transparent 32%),
                radial-gradient(circle at top right, rgba(217, 130, 43, 0.10), transparent 28%),
                linear-gradient(180deg, #f6f2e9 0%, var(--bg) 100%);
            color: var(--ink);
        }
        [data-testid="stSidebar"] {
            background: linear-gradient(180deg, rgba(255, 253, 248, 0.96), rgba(247, 241, 230, 0.95));
            border-right: 1px solid var(--line);
        }
        .hero {
            padding: 1.25rem 1.5rem;
            border: 1px solid var(--line);
            background: linear-gradient(135deg, rgba(255,255,255,0.88), rgba(255,247,232,0.86));
            border-radius: 22px;
            box-shadow: 0 16px 40px rgba(24, 34, 47, 0.06);
            margin-bottom: 1rem;
        }
        .hero h1 {
            margin: 0;
            font-size: 2rem;
            letter-spacing: -0.03em;
        }
        .hero p {
            margin: 0.45rem 0 0 0;
            color: var(--muted);
            font-size: 1rem;
        }
        .metric-card {
            padding: 1rem 1.1rem;
            background: rgba(255,255,255,0.82);
            border: 1px solid var(--line);
            border-radius: 18px;
            box-shadow: 0 10px 24px rgba(24, 34, 47, 0.04);
        }
        .metric-card .label {
            color: var(--muted);
            font-size: 0.88rem;
            margin-bottom: 0.25rem;
        }
        .metric-card .value {
            color: var(--ink);
            font-size: 1.7rem;
            font-weight: 700;
        }
        .metric-card .delta {
            color: var(--brand);
            font-size: 0.92rem;
            margin-top: 0.15rem;
        }
        .section-caption {
            color: var(--muted);
            margin-top: -0.4rem;
            margin-bottom: 1rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def metric_card(label: str, value: str, delta: str) -> None:
    """渲染统一风格的指标卡片。"""
    st.markdown(
        f"""
        <div class="metric-card">
            <div class="label">{label}</div>
            <div class="value">{value}</div>
            <div class="delta">{delta}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_pct(value: float | None, digits: int = 2) -> str:
    """将数值格式化为百分比文本。"""
    if value is None or pd.isna(value):
        return "-"
    return f"{value:.{digits}f}%"


def format_num(value: float | None, digits: int = 2) -> str:
    """将数值格式化为普通数字文本。"""
    if value is None or pd.isna(value):
        return "-"
    return f"{value:.{digits}f}"


def prepare_display_table(frame: pd.DataFrame) -> pd.DataFrame:
    """将展示表中的混合类型列统一格式化为文本。"""
    if frame.empty:
        return frame
    display = frame.copy()
    for column in ["数值", "取值"]:
        if column in display.columns:
            display[column] = display[column].map(lambda value: "-" if pd.isna(value) else str(value))
    return display


def prepare_scatter_size(frame: pd.DataFrame, size_column: str, default_size: float = 12.0) -> pd.DataFrame:
    """清洗散点尺寸列，避免 Plotly 收到 NaN/非正值而报错。"""
    display = frame.copy()
    if size_column not in display.columns:
        display[size_column] = default_size
        return display

    sizes = pd.to_numeric(display[size_column], errors="coerce")
    valid_sizes = sizes[(np.isfinite(sizes)) & (sizes > 0)]
    fallback_size = float(valid_sizes.median()) if not valid_sizes.empty else default_size
    display[size_column] = sizes.where((np.isfinite(sizes)) & (sizes > 0), fallback_size).astype(float)
    return display


def apply_plotly_style(fig: go.Figure, time_axis: bool = False) -> None:
    """统一关闭网格线，并按需格式化时间轴日期。"""
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(showgrid=False)
    if time_axis:
        fig.update_xaxes(tickformat="%Y%m", hoverformat="%Y%m%d")


def apply_trading_day_axis(fig: go.Figure, date_values: pd.Series | pd.Index | list[pd.Timestamp]) -> None:
    """将时间轴设置为仅显示交易日，压缩非交易日空档。"""
    if len(date_values) == 0:
        return
    trading_days = pd.to_datetime(pd.Index(date_values)).dropna().sort_values().unique()
    if len(trading_days) == 0:
        return
    full_range = pd.date_range(trading_days[0], trading_days[-1], freq="D")
    missing_days = full_range.difference(pd.DatetimeIndex(trading_days))
    fig.update_xaxes(rangebreaks=[dict(values=missing_days)])
    if trading_days[-1] >= TIME_SERIES_START_DATE:
        fig.update_xaxes(range=[TIME_SERIES_START_DATE, trading_days[-1]])
    fig.update_traces(xhoverformat="%Y%m%d")


def build_bond_option_map(snapshot: pd.DataFrame) -> dict[str, str]:
    """根据当前快照构建个券选择映射。"""
    if snapshot.empty:
        return {}
    option_source = snapshot[["order_book_id", "symbol"]].dropna().drop_duplicates().sort_values(["symbol", "order_book_id"])
    return {f"{row.symbol} | {row.order_book_id}": row.order_book_id for row in option_source.itertuples(index=False)}


def render_parity_history_chart(
    title: str,
    history: pd.DataFrame,
    left_axis_title: str,
    right_axis_title: str,
) -> None:
    """渲染按平价区间分组的历史时序图。"""
    st.markdown(f"**{title}**")
    if history.empty:
        st.info(f"当前过滤条件下没有足够的历史样本可用于绘制{title}。")
        return

    fig = go.Figure()
    line_specs = [
        ("80-95元", "#1524a6", 3.0, None),
        ("95-110元", "#1e49d8", 2.6, None),
        ("110-125元", "#4f7dff", 2.6, None),
        ("125元以上", "#2bc3ff", 2.6, None),
        ("80元以下（右轴）", "#c9d8ff", 2.8, "y2"),
    ]
    for column, color, width, yaxis in line_specs:
        if column not in history.columns:
            continue
        series = history[column]
        if series.notna().sum() == 0:
            continue
        trace = go.Scatter(
            x=history.index,
            y=series,
            mode="lines",
            name=column,
            line=dict(color=color, width=width),
            connectgaps=False,
        )
        if yaxis is not None:
            trace.yaxis = yaxis
        fig.add_trace(trace)

    fig.update_layout(
        height=430,
        margin=dict(l=10, r=10, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
        yaxis=dict(title=left_axis_title),
        yaxis2=dict(title=right_axis_title, overlaying="y", side="right", showgrid=False),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, history.index)
    st.plotly_chart(fig, use_container_width=True)


def render_line_history_chart(
    title: str,
    history: pd.DataFrame,
    value_columns: list[str],
    yaxis_title: str,
    colors: list[str],
    date_column: str = "date",
    height: int = 320,
) -> None:
    """渲染多折线历史时序图。"""
    st.markdown(f"**{title}**")
    if history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig = go.Figure()
    for column, color in zip(value_columns, colors):
        if column not in history.columns:
            continue
        series = history[[date_column, column]].copy()
        if series[column].notna().sum() == 0:
            continue
        fig.add_trace(
            go.Scatter(
                x=series[date_column],
                y=series[column],
                mode="lines",
                name=column,
                line=dict(color=color, width=2.4),
                connectgaps=False,
            )
        )

    if len(fig.data) == 0:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig.update_layout(
        height=height,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
        yaxis=dict(title=yaxis_title),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, history[date_column])
    st.plotly_chart(fig, use_container_width=True)


def render_pricing_bridge_chart(selected_row: pd.Series, pricing_method: str = "tree") -> None:
    """渲染单券当前价格的解释性拆解桥图。"""
    method = pricing_method.lower().strip()
    if method == "lsm":
        use_tree = False
        equity_column = "LSM股性价值"
        theoretical_column = "LSM理论价格"
        title = "当前价格拆解路径(LSM)"
    else:
        use_tree = all(column in selected_row.index for column in ["树股性价值", "树理论价格"])
        equity_column = "树股性价值" if use_tree else "BS股性价值(HV90)"
        theoretical_column = "树理论价格" if use_tree else "MR理论价格(HV90)"
        title = "当前价格拆解路径(树模型)" if use_tree else "当前价格拆解路径(HV90)"
    st.markdown(f"**{title}**")
    debt_anchor_column = "树债性锚" if use_tree and "树债性锚" in selected_row.index else "覆盖现金流现值"
    debt_anchor_label = f"债性锚({selected_row.get('债性锚来源', '债底')})" if use_tree else "覆盖现金流现值"
    required_columns = [debt_anchor_column, equity_column, theoretical_column, "当前全价"]
    if any(pd.isna(selected_row.get(column)) for column in required_columns):
        st.info("当前样本缺少完整的债底或股性输入，暂时无法绘制定价拆解路径。")
        return

    pricing_gap = selected_row["当前全价"] - selected_row[theoretical_column]
    fig = go.Figure(
        go.Waterfall(
            name="定价拆解",
            orientation="v",
            measure=["relative", "relative", "relative", "total"],
            x=[debt_anchor_label, equity_column, "理论价缺口", "当前全价"],
            y=[selected_row[debt_anchor_column], selected_row[equity_column], pricing_gap, 0],
            connector={"line": {"color": "rgba(24,34,47,0.25)", "width": 1.2}},
            increasing={"marker": {"color": "#d9822b"}},
            decreasing={"marker": {"color": "#b42318"}},
            totals={"marker": {"color": "#18222f"}},
            text=[
                format_num(selected_row[debt_anchor_column]),
                format_num(selected_row[equity_column]),
                format_num(pricing_gap),
                format_num(selected_row["当前全价"]),
            ],
            textposition="outside",
        )
    )
    fig.update_layout(
        height=320,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        yaxis=dict(title="价格"),
    )
    apply_plotly_style(fig)
    st.plotly_chart(fig, use_container_width=True)


def render_single_bond_method_comparison(selected_row: pd.Series) -> None:
    """渲染单券多定价方法对比。"""
    method_rows: list[dict[str, object]] = []
    method_specs = [
        ("树法", "树理论价格", "树股性价值", "树债性锚", "树定价偏离(%)", selected_row.get("树根节点动作", "-")),
        ("LSM", "LSM理论价格", "LSM股性价值", "树债性锚", "LSM定价偏离(%)", selected_row.get("LSM主导动作", "-")),
        ("MR(HV90)", "MR理论价格(HV90)", "BS股性价值(HV90)", "树债性锚", "HV90定价偏离(%)", "BS股性代理"),
        ("MR(IV)", "MR理论价格(IV)", "BS股性价值(IV)", "树债性锚", "IV定价偏离(%)", "BS股性代理"),
    ]
    current_price = selected_row.get("当前全价", np.nan)

    for method_name, price_column, equity_column, debt_column, gap_column, action_label in method_specs:
        theoretical_price = selected_row.get(price_column, np.nan)
        if pd.isna(theoretical_price):
            continue
        debt_value = selected_row.get(debt_column, np.nan)
        equity_value = selected_row.get(equity_column, np.nan)
        price_gap = current_price - theoretical_price if pd.notna(current_price) else np.nan
        method_rows.append(
            {
                "定价方法": method_name,
                "理论价格": theoretical_price,
                "相对现价差额": price_gap,
                "定价偏离(%)": selected_row.get(gap_column, np.nan),
                "债性腿": debt_value,
                "股性腿": equity_value,
                "股性占比(%)": equity_value / theoretical_price * 100 if pd.notna(equity_value) and pd.notna(theoretical_price) and theoretical_price != 0 else np.nan,
                "动作/说明": action_label,
            }
        )

    comparison = pd.DataFrame(method_rows)
    st.markdown(f"**单券方法对比示例：{selected_row.get('转债简称', '-') } | {selected_row.get('转债代码', '-')}**")
    if comparison.empty:
        st.info("当前单券缺少足够的理论价格结果，暂时无法做多方法对比。")
        return

    c1, c2 = st.columns([1.15, 0.85])
    with c1:
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=comparison["定价方法"],
                y=comparison["理论价格"],
                marker_color=["#b42318", "#185abd", "#d9822b", "#6b7280"][: len(comparison)],
                text=comparison["理论价格"].map(lambda value: format_num(value, 2)),
                textposition="outside",
                name="理论价格",
                customdata=comparison[["相对现价差额", "定价偏离(%)", "动作/说明"]],
                hovertemplate=(
                    "方法=%{x}<br>理论价格=%{y:.2f}<br>相对现价差额=%{customdata[0]:.2f}"
                    "<br>定价偏离=%{customdata[1]:.2f}%<br>说明=%{customdata[2]}<extra></extra>"
                ),
            )
        )
        if pd.notna(current_price):
            fig.add_hline(
                y=float(current_price),
                line=dict(color="#18222f", width=1.6, dash="dot"),
                annotation_text=f"当前全价 {format_num(current_price, 2)}",
                annotation_position="top left",
            )
        fig.update_layout(
            height=320,
            margin=dict(l=12, r=12, t=10, b=10),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(255,255,255,0.65)",
            yaxis=dict(title="价格"),
            showlegend=False,
        )
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        display = comparison.copy()
        numeric_columns = ["理论价格", "相对现价差额", "定价偏离(%)", "债性腿", "股性腿", "股性占比(%)"]
        display[numeric_columns] = display[numeric_columns].round(2)
        st.dataframe(display, use_container_width=True, hide_index=True, height=320)


def render_mr_methodology_notes(selected_row: pd.Series) -> None:
    """渲染 MR 页各定价方法的方法论说明。"""
    availability_rows = [
        {
            "方法": "树法",
            "当前结果": "可用" if pd.notna(selected_row.get("树理论价格", np.nan)) else "缺失",
            "关键输入": "覆盖现金流现值/纯债回退、反推正股价格、执行波动率、条款状态",
            "缺失原因": "通常是债性锚、转股价、剩余期限或执行波动率缺失，导致无法构树。",
        },
        {
            "方法": "LSM",
            "当前结果": "可用" if pd.notna(selected_row.get("LSM理论价格", np.nan)) else "缺失",
            "关键输入": "与树法相同，但用风险中性路径和 continuation 回归替代显式回溯",
            "缺失原因": "与树法类似；基础输入不完整时，路径模拟不会启动。",
        },
        {
            "方法": "MR(HV90)",
            "当前结果": "可用" if pd.notna(selected_row.get("MR理论价格(HV90)", np.nan)) else "缺失",
            "关键输入": "树债性锚 + HV90 波动率下的 Black-Scholes 股性价值",
            "缺失原因": "HV90、反推正股价格或模型转股价缺失时无法生成。",
        },
        {
            "方法": "MR(IV)",
            "当前结果": "可用" if pd.notna(selected_row.get("MR理论价格(IV)", np.nan)) else "缺失",
            "关键输入": "树债性锚 + 指标 IV 下的 Black-Scholes 股性价值",
            "缺失原因": "IV 缺失时最常见；即使树法可用，MR(IV) 仍可能单独缺失。",
        },
    ]
    availability = pd.DataFrame(availability_rows)

    methodology = pd.DataFrame(
        [
            {
                "方法": "树法",
                "核心思想": "把转债视为带条款的可转债树，在每个节点比较继续持有、转股、回售、赎回和下修后的价值，向前回溯得到理论价。",
                "债性腿": "优先使用覆盖现金流现值；缺失时回退到指标纯债价值，再缺失时回退面值。",
                "股性腿": "树节点中的转股价值，不再单独依赖 BS 闭式解。",
                "优点/局限": "优点是能表达条款触发与最优动作；局限是当前仍是代理条款树，不是完整文档版生产定价器。",
            },
            {
                "方法": "LSM",
                "核心思想": "在风险中性路径上模拟正股演化，并用 Longstaff-Schwartz 回归估计 continuation value，再比较转股/回售/赎回/下修。",
                "债性腿": "与树法共享同一债性锚。",
                "股性腿": "来自路径模拟下的最优停止价值。",
                "优点/局限": "优点是对路径依赖条款更灵活；局限是结果受路径数和回归稳定性影响。",
            },
            {
                "方法": "MR(HV90)",
                "核心思想": "按 MR 页的简化代理口径，用债性锚加上 HV90 波动率下的 BS 股性价值，快速近似理论价。",
                "债性腿": "树债性锚。",
                "股性腿": "BS股性价值(HV90)。",
                "优点/局限": "优点是简单、稳定、适合历史回看；局限是没有显式处理赎回、回售、下修等条款最优决策。",
            },
            {
                "方法": "MR(IV)",
                "核心思想": "与 MR(HV90) 相同，但把波动率替换为截面 IV，更强调市场隐含波动预期。",
                "债性腿": "树债性锚。",
                "股性腿": "BS股性价值(IV)。",
                "优点/局限": "优点是更贴近市场定价情绪；局限是对 IV 数据完整性和稳定性更敏感。",
            },
        ]
    )

    st.markdown("**各方法的方法论说明**")
    st.caption("如果上方提示某只券“缺少足够的理论价格结果”或“缺少完整的债底或股性输入”，通常不是页面问题，而是该券在当前分析日缺少对应方法所需的基础输入。下表给出各方法的定义与最常见缺口来源。")

    m1, m2 = st.columns([0.9, 1.1])
    with m1:
        st.markdown("**当前单券结果可用性**")
        st.dataframe(availability, use_container_width=True, hide_index=True, height=290)
    with m2:
        st.markdown("**方法定义与边界**")
        st.dataframe(methodology, use_container_width=True, hide_index=True, height=290)


def render_tree_node_chart(nodes: pd.DataFrame, edges: pd.DataFrame, title: str, path_nodes: pd.DataFrame | None = None, path_edges: pd.DataFrame | None = None) -> None:
    """渲染单券树节点图。"""
    st.markdown(f"**{title}**")
    if nodes.empty:
        st.info("当前样本缺少树节点数据，暂时无法绘制节点图。")
        return

    fig = go.Figure()
    if not edges.empty:
        for branch, color in [("上行", "rgba(217, 130, 43, 0.22)"), ("下行", "rgba(24, 34, 47, 0.18)")]:
            edge_slice = edges[edges["分支"] == branch]
            if edge_slice.empty:
                continue
            x_values: list[float | None] = []
            y_values: list[float | None] = []
            for row in edge_slice.itertuples(index=False):
                x_values.extend([row.x0, row.x1, None])
                y_values.extend([row.y0, row.y1, None])
            fig.add_trace(
                go.Scatter(
                    x=x_values,
                    y=y_values,
                    mode="lines",
                    line=dict(color=color, width=1.2),
                    hoverinfo="skip",
                    showlegend=False,
                )
            )

    action_colors = {
        "继续持有": "#18222f",
        "转股": "#d9822b",
        "回售": "#17624a",
        "赎回": "#b42318",
        "下修": "#2d6a9f",
        "到期兑付": "#6b7280",
        "到期转股": "#8a5a00",
    }
    marker_sizes = np.clip(nodes["节点价值"].fillna(0) / 6, 9, 24)
    fig.add_trace(
        go.Scatter(
            x=nodes["层级"],
            y=nodes["股价"],
            mode="markers",
            marker=dict(
                size=marker_sizes,
                color=nodes["动作"].map(action_colors).fillna("#5d6b78"),
                line=dict(color="rgba(255,255,255,0.8)", width=0.8),
                opacity=0.92,
            ),
            text=nodes.apply(
                lambda row: (
                    f"层级 {int(row['层级'])}<br>节点 {int(row['节点'])}<br>股价 {row['股价']:.2f}"
                    f"<br>节点价值 {row['节点价值']:.2f}<br>动作 {row['动作']}<br>节点概率 {row['节点概率']:.2%}"
                ),
                axis=1,
            ),
            hoverinfo="text",
            showlegend=False,
        )
    )
    if path_edges is not None and not path_edges.empty:
        x_values: list[float | None] = []
        y_values: list[float | None] = []
        for row in path_edges.itertuples(index=False):
            x_values.extend([row.x0, row.x1, None])
            y_values.extend([row.y0, row.y1, None])
        fig.add_trace(
            go.Scatter(
                x=x_values,
                y=y_values,
                mode="lines",
                line=dict(color="#b42318", width=3.4),
                name="最优动作路径",
                hoverinfo="skip",
            )
        )
    if path_nodes is not None and not path_nodes.empty:
        fig.add_trace(
            go.Scatter(
                x=path_nodes["层级"],
                y=path_nodes["股价"],
                mode="markers+text",
                marker=dict(size=15, color="#b42318", line=dict(color="#fffdf8", width=1.4)),
                text=path_nodes["动作"],
                textposition="top center",
                name="路径节点",
                hoverinfo="skip",
            )
        )
    fig.update_layout(
        height=460,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        xaxis=dict(title="树层级"),
        yaxis=dict(title="股价路径"),
    )
    apply_plotly_style(fig)
    st.plotly_chart(fig, use_container_width=True)


def render_trigger_timeline_chart(trigger_timeline: pd.DataFrame) -> None:
    """渲染条款触发时间轴。"""
    st.markdown("**触发条件时间轴**")
    if trigger_timeline.empty:
        st.info("当前样本缺少条款触发进度数据。")
        return

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=trigger_timeline["窗口命中日"],
            y=trigger_timeline["条款"],
            orientation="h",
            name="窗口命中日",
            marker_color="#d9822b",
            text=trigger_timeline["窗口命中日"],
            textposition="inside",
        )
    )
    fig.add_trace(
        go.Bar(
            x=trigger_timeline["剩余命中日"],
            y=trigger_timeline["条款"],
            orientation="h",
            name="剩余命中日",
            marker_color="#18222f",
            text=trigger_timeline["剩余命中日"],
            textposition="inside",
        )
    )
    fig.update_layout(
        barmode="stack",
        height=280,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        xaxis=dict(title="观察日"),
        yaxis=dict(title="条款"),
        legend=dict(orientation="h", x=0.01, y=1.05),
    )
    apply_plotly_style(fig)
    st.plotly_chart(fig, use_container_width=True)


def render_path_decomposition_chart(path_decomposition: pd.DataFrame) -> None:
    """渲染最优路径上的价值贡献分解。"""
    st.markdown("**最优路径价值贡献**")
    if path_decomposition.empty:
        st.info("当前样本缺少最优路径贡献分解数据。")
        return

    plot_frame = path_decomposition.copy()
    plot_frame["层级标签"] = plot_frame["层级"].map(lambda value: f"L{int(value)}")
    fig = go.Figure()
    for column, color in [("继续持有价值", "#18222f"), ("转股价值", "#d9822b"), ("回售价值", "#17624a"), ("下修价值", "#2d6a9f")]:
        if column not in plot_frame.columns:
            continue
        fig.add_trace(
            go.Bar(
                x=plot_frame["层级标签"],
                y=plot_frame[column],
                name=column,
                marker_color=color,
            )
        )
    fig.add_trace(
        go.Scatter(
            x=plot_frame["层级标签"],
            y=plot_frame["节点价值"],
            mode="lines+markers",
            name="节点价值",
            line=dict(color="#b42318", width=2.8),
        )
    )
    fig.update_layout(
        barmode="group",
        height=320,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        xaxis=dict(title="路径层级"),
        yaxis=dict(title="价值"),
        legend=dict(orientation="h", x=0.01, y=1.06),
    )
    apply_plotly_style(fig)
    st.plotly_chart(fig, use_container_width=True)


def render_tree_value_heatmap(nodes: pd.DataFrame) -> None:
    """渲染节点价值热力图。"""
    st.markdown("**节点价值热力图**")
    if nodes.empty:
        st.info("当前样本缺少树节点数据，暂时无法绘制热力图。")
        return

    heatmap_data = nodes.pivot(index="节点", columns="层级", values="节点价值").sort_index(ascending=False)
    if heatmap_data.empty:
        st.info("当前样本缺少足够节点，暂时无法绘制热力图。")
        return

    fig = px.imshow(
        heatmap_data,
        aspect="auto",
        color_continuous_scale=[[0, "#fff4d6"], [0.45, "#d9822b"], [1, "#7a1912"]],
        labels={"x": "树层级", "y": "节点", "color": "节点价值"},
    )
    fig.update_layout(
        height=420,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
    )
    apply_plotly_style(fig)
    st.plotly_chart(fig, use_container_width=True)


def render_tree_visualization_page(
    report: dict[str, pd.DataFrame],
    detail_args: tuple[str, str, tuple[bool, float, float, float], tuple[float, float, int, int, str, float]],
) -> None:
    """渲染单券树路径与节点可视化页。"""
    st.subheader("树路径可视化")
    st.caption("该页聚焦单券 rollback 过程，展示早期树层的节点动作、上下行连线、价值热力图、最优动作路径以及节点局部多候选下修价的择优结果，便于直接检查赎回/回售/下修代理在树上的落点。")

    cross_section = report.get("cross_section", pd.DataFrame())
    if cross_section.empty:
        st.info("当前过滤条件下没有可用于树可视化的样本。")
        return

    option_map = {
        f"{row.转债简称} | {row.转债代码}": row.转债代码
        for row in cross_section[["转债代码", "转债简称"]].drop_duplicates().sort_values(["转债简称", "转债代码"]).itertuples(index=False)
    }
    option_labels = list(option_map.keys())
    selected_display = st.selectbox("选择转债查看树路径", option_labels, index=0)
    selected_code = option_map[selected_display]
    selected_row = cross_section[cross_section["转债代码"] == selected_code].iloc[0]
    detail_report = get_mr_single_bond_detail_cached(*detail_args, selected_code)
    detail_inputs = detail_report.get("inputs", pd.DataFrame())
    detail_calibration = detail_report.get("calibration", pd.DataFrame())
    detail_lattice = detail_report.get("lattice", pd.DataFrame())
    detail_nodes = detail_report.get("nodes", pd.DataFrame())
    detail_edges = detail_report.get("edges", pd.DataFrame())
    detail_path_nodes = detail_report.get("path_nodes", pd.DataFrame())
    detail_path_edges = detail_report.get("path_edges", pd.DataFrame())
    detail_path_decomposition = detail_report.get("path_decomposition", pd.DataFrame())
    detail_trigger_timeline = detail_report.get("trigger_timeline", pd.DataFrame())

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("当前全价", format_num(selected_row["当前全价"]), f"债性锚 {format_num(selected_row['树债性锚'])}")
    with c2:
        metric_card("树理论价", format_num(selected_row["树理论价格"]), f"偏离 {format_pct(selected_row['树定价偏离(%)'])}")
    with c3:
        metric_card("根节点动作", str(selected_row["树根节点动作"]), f"执行波动率 {format_num(selected_row['执行波动率(%)'])}%")
    with c4:
        metric_card("树OAS代理", f"{format_num(selected_row['树OAS代理(bp)'])} bp", f"选中下修价 {format_num(selected_row['选中下修转股价'])}")

    left, right = st.columns([0.9, 1.1])
    with left:
        st.markdown("**单券输入与校准**")
        st.dataframe(prepare_display_table(detail_inputs), use_container_width=True, hide_index=True)
        st.dataframe(prepare_display_table(detail_calibration), use_container_width=True, hide_index=True)
        render_trigger_timeline_chart(detail_trigger_timeline)
        if not detail_trigger_timeline.empty:
            st.dataframe(detail_trigger_timeline, use_container_width=True, hide_index=True)
    with right:
        render_tree_node_chart(detail_nodes, detail_edges, "Rollback 树节点图", detail_path_nodes, detail_path_edges)

    h1, h2 = st.columns([1.0, 1.0])
    with h1:
        render_tree_value_heatmap(detail_nodes)
    with h2:
        st.markdown("**早期节点明细**")
        st.dataframe(detail_lattice, use_container_width=True, hide_index=True, height=420)

    render_path_decomposition_chart(detail_path_decomposition)
    if not detail_path_decomposition.empty:
        st.dataframe(detail_path_decomposition, use_container_width=True, hide_index=True, height=320)


def render_tree_visualization_single_page(detail_report: dict[str, pd.DataFrame]) -> None:
    """渲染单券优先模式的树路径页。"""
    st.subheader("树路径可视化")
    st.caption("当前为单券优先模式：先选择转债，再仅计算该券的 rollback 树路径、节点动作和最优路径，避免先跑全市场 MR 结果。")

    summary_row = detail_report.get("summary_row", pd.DataFrame())
    if summary_row.empty:
        st.info("当前单券缺少可用于树可视化的输入。")
        return
    selected_row = summary_row.iloc[0]
    requested_as_of_date = pd.to_datetime(detail_report.get("requested_as_of_date")) if detail_report.get("requested_as_of_date") is not None else None
    pricing_input_date = pd.to_datetime(detail_report.get("pricing_input_date")) if detail_report.get("pricing_input_date") is not None else None
    if requested_as_of_date is not None and pricing_input_date is not None and pricing_input_date != requested_as_of_date:
        st.warning(f"当前选择日期 {requested_as_of_date.date()} 的收盘价已更新，但树定价所需 indicators 尚未更新到同日。页面已自动回退至最近指标就绪日 {pricing_input_date.date()} 进行计算。")

    detail_inputs = detail_report.get("inputs", pd.DataFrame())
    detail_calibration = detail_report.get("calibration", pd.DataFrame())
    detail_lattice = detail_report.get("lattice", pd.DataFrame())
    detail_nodes = detail_report.get("nodes", pd.DataFrame())
    detail_edges = detail_report.get("edges", pd.DataFrame())
    detail_path_nodes = detail_report.get("path_nodes", pd.DataFrame())
    detail_path_edges = detail_report.get("path_edges", pd.DataFrame())
    detail_path_decomposition = detail_report.get("path_decomposition", pd.DataFrame())
    detail_trigger_timeline = detail_report.get("trigger_timeline", pd.DataFrame())

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("当前全价", format_num(selected_row["当前全价"]), f"债性锚 {format_num(selected_row['树债性锚'])}")
    with c2:
        metric_card("树理论价", format_num(selected_row["树理论价格"]), f"偏离 {format_pct(selected_row['树定价偏离(%)'])}")
    with c3:
        metric_card("根节点动作", str(selected_row["树根节点动作"]), f"执行波动率 {format_num(selected_row['执行波动率(%)'])}%")
    with c4:
        metric_card("树OAS代理", f"{format_num(selected_row['树OAS代理(bp)'])} bp", f"选中下修价 {format_num(selected_row['选中下修转股价'])}")

    left, right = st.columns([0.9, 1.1])
    with left:
        st.markdown("**单券输入与校准**")
        st.dataframe(prepare_display_table(detail_inputs), use_container_width=True, hide_index=True)
        st.dataframe(prepare_display_table(detail_calibration), use_container_width=True, hide_index=True)
        render_trigger_timeline_chart(detail_trigger_timeline)
        if not detail_trigger_timeline.empty:
            st.dataframe(detail_trigger_timeline, use_container_width=True, hide_index=True)
    with right:
        render_tree_node_chart(detail_nodes, detail_edges, "Rollback 树节点图", detail_path_nodes, detail_path_edges)

    h1, h2 = st.columns([1.0, 1.0])
    with h1:
        render_tree_value_heatmap(detail_nodes)
    with h2:
        st.markdown("**早期节点明细**")
        st.dataframe(detail_lattice, use_container_width=True, hide_index=True, height=420)

    render_path_decomposition_chart(detail_path_decomposition)
    if not detail_path_decomposition.empty:
        st.dataframe(detail_path_decomposition, use_container_width=True, hide_index=True, height=320)


def render_stacked_share_history_chart(
    title: str,
    history: pd.DataFrame,
    colors: list[str],
) -> None:
    """渲染堆叠占比历史图。"""
    st.markdown(f"**{title}**")
    if history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    plot_history = history.dropna(how="all").fillna(0)
    if plot_history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig = go.Figure()
    for idx, column in enumerate(plot_history.columns):
        fig.add_trace(
            go.Scatter(
                x=plot_history.index,
                y=plot_history[column],
                mode="lines",
                name=column,
                stackgroup="one",
                line=dict(color=colors[idx % len(colors)], width=0.8),
            )
        )

    if len(fig.data) == 0:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig.update_layout(
        height=320,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
        yaxis=dict(title="占比(%)", range=[0, 100]),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, plot_history.index)
    st.plotly_chart(fig, use_container_width=True)


def render_dual_axis_history_chart(
    title: str,
    history: pd.DataFrame,
    left_column: str,
    right_column: str,
    left_axis_title: str,
    right_axis_title: str,
    left_color: str,
    right_color: str,
    date_column: str = "date",
    height: int = 320,
) -> None:
    """渲染双轴历史时序图。"""
    st.markdown(f"**{title}**")
    if history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    plot_history = history[[date_column, left_column, right_column]].dropna(how="all", subset=[left_column, right_column]).copy()
    if plot_history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig = go.Figure()
    left_series = plot_history[[date_column, left_column]].copy()
    if left_series[left_column].notna().sum() > 0:
        fig.add_trace(
            go.Scatter(
                x=left_series[date_column],
                y=left_series[left_column],
                mode="lines",
                name=left_column,
                line=dict(color=left_color, width=2.5),
                connectgaps=False,
            )
        )
    right_series = plot_history[[date_column, right_column]].copy()
    if right_series[right_column].notna().sum() > 0:
        fig.add_trace(
            go.Scatter(
                x=right_series[date_column],
                y=right_series[right_column],
                mode="lines",
                name=right_column,
                line=dict(color=right_color, width=2.5),
                yaxis="y2",
                connectgaps=False,
            )
        )

    if len(fig.data) == 0:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig.update_layout(
        height=height,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
        yaxis=dict(title=left_axis_title),
        yaxis2=dict(title=right_axis_title, overlaying="y", side="right", showgrid=False),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, plot_history[date_column])
    st.plotly_chart(fig, use_container_width=True)


def render_turnover_share_history_chart(title: str, history: pd.DataFrame) -> None:
    """渲染成交额与占比双轴历史图。"""
    st.markdown(f"**{title}**")
    if history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    plot_history = history[["date", "abnormal_turnover_billion", "abnormal_turnover_share_pct"]].dropna(how="all", subset=["abnormal_turnover_billion", "abnormal_turnover_share_pct"]).copy()
    if plot_history.empty:
        st.info(f"当前没有可展示的{title}序列。")
        return

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=plot_history["date"],
            y=plot_history["abnormal_turnover_billion"],
            name="异常样本成交额(亿元)",
            marker_color="rgba(24, 34, 47, 0.18)",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=plot_history["date"],
            y=plot_history["abnormal_turnover_share_pct"],
            mode="lines",
            name="占比(右)",
            line=dict(color="#0d4ea6", width=2.5),
            yaxis="y2",
        )
    )
    fig.update_layout(
        height=320,
        margin=dict(l=12, r=12, t=10, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
        yaxis=dict(title="亿元"),
        yaxis2=dict(title="占比(%)", overlaying="y", side="right", showgrid=False),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, plot_history["date"])
    st.plotly_chart(fig, use_container_width=True)


def render_attachment_gallery_page(
    history: pd.DataFrame,
    report: dict[str, pd.DataFrame],
    ct_history: dict[str, pd.DataFrame],
    attachment_history: dict[str, pd.DataFrame],
) -> None:
    """集中渲染附件中的历史图表。"""
    st.subheader("时间序列")
    st.caption("将附件中的市场监控图集中到单独页面。现有页面保持不动；异常转债成交额按当前双高阈值近似，剔除银行口径按行业名包含“银行”过滤。")

    row1_col1, row1_col2, row1_col3 = st.columns(3)
    with row1_col1:
        render_line_history_chart("在市转债数", history, ["bond_count"], "只数", ["#0d4ea6"])
    with row1_col2:
        render_line_history_chart("转债价格中位数与平价中位数", history, ["median_price", "median_parity"], "中位数", ["#0d4ea6", "#93a4d3"])
    with row1_col3:
        render_stacked_share_history_chart(
            "各平价分布",
            ct_history.get("parity_share_history", pd.DataFrame()),
            ["#d9e3ff", "#9fb7ff", "#5c86ff", "#1f55d4", "#103a87"],
        )

    row2_col1, row2_col2, row2_col3 = st.columns(3)
    with row2_col1:
        render_line_history_chart(
            "各价位到期收益率",
            attachment_history.get("ytm_price_history", pd.DataFrame()),
            ["七十以下平均YTM(%)", "90-100平均YTM(%)", "100-115平均YTM(%)"],
            "YTM(%)",
            ["#7b8794", "#8cc0ff", "#103a87"],
        )
    with row2_col2:
        render_line_history_chart(
            "不同YTM转债数量",
            ct_history.get("ytm_count_history", pd.DataFrame()),
            ["YTM大于0只数", "YTM大于3只数", "YTM在3到5只数"],
            "只数",
            ["#7b8794", "#8cc0ff", "#103a87"],
        )
    with row2_col3:
        render_line_history_chart(
            "不同YTM转债余额",
            ct_history.get("ytm_balance_history", pd.DataFrame()),
            ["YTM大于0余额(亿元)", "YTM大于3余额(亿元)", "YTM在3到5余额(亿元)"],
            "亿元",
            ["#7b8794", "#8cc0ff", "#103a87"],
        )

    row3_col1, row3_col2, row3_col3 = st.columns(3)
    with row3_col1:
        render_line_history_chart(
            "偏股平价溢价率（平价>85）",
            ct_history.get("equity_premium_history", pd.DataFrame()),
            ["偏股平价溢价率(%)"],
            "转股溢价率(%)",
            ["#0d4ea6"],
        )
    with row3_col2:
        render_line_history_chart(
            "分价位隐含波动率",
            ct_history.get("iv_by_price_history", pd.DataFrame()).reset_index().rename(columns={"index": "date"}),
            ["低于90", "90-100", "100-110", "110-120", "120以上"],
            "隐含波动率(%)",
            ["#0d4ea6", "#2d63bf", "#537cd6", "#829bdf", "#b8c8ef"],
        )
    with row3_col3:
        st.markdown("**转债收盘区间分布**")
        if report["price_distribution"].empty:
            st.info("当前没有可展示的转债收盘区间分布。")
        else:
            fig = px.bar(
                report["price_distribution"],
                x="价格区间",
                y="数量",
                text="数量",
                color="占比",
                color_continuous_scale=[[0, "#d9e3ff"], [1, "#0d4ea6"]],
            )
            fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(255,255,255,0.65)")
            apply_plotly_style(fig)
            st.plotly_chart(fig, use_container_width=True)

    row4_col1, row4_col2, row4_col3 = st.columns(3)
    with row4_col1:
        render_stacked_share_history_chart(
            "成交额分布-分评级",
            ct_history.get("turnover_share_by_rating_history", pd.DataFrame()),
            ["#cfd8f6", "#b8c8f0", "#9ab2e8", "#7f9dde", "#5f86d0", "#3f6dbf", "#1e55ad", "#123d82"],
        )
    with row4_col2:
        render_stacked_share_history_chart(
            "成交额分布-分余额",
            ct_history.get("turnover_share_by_size_history", pd.DataFrame()),
            ["#d8e2f8", "#5d8ce3", "#12479a"],
        )
    with row4_col3:
        render_turnover_share_history_chart("异常转债的成交额", attachment_history.get("abnormal_turnover_history", pd.DataFrame()))

    row5_col1, row5_col2, row5_col3 = st.columns(3)
    with row5_col1:
        render_line_history_chart(
            "市场综合波动率中位数",
            ct_history.get("median_iv_history", pd.DataFrame()),
            ["市场综合隐含波动率中位数(%)"],
            "隐含波动率(%)",
            ["#0d4ea6"],
        )
    with row5_col2:
        render_dual_axis_history_chart(
            "剔除银行后的转债价格均值与溢价率走势",
            attachment_history.get("non_bank_avg_history", pd.DataFrame()),
            "平均价格",
            "平均转股溢价率(%)",
            "均价",
            "溢价率(%)",
            "#0d4ea6",
            "#93a4d3",
        )
    with row5_col3:
        render_dual_axis_history_chart(
            "剔除银行后的全市场加权转债价格均值与溢价率走势",
            attachment_history.get("non_bank_weighted_history", pd.DataFrame()),
            "加权均价",
            "加权转股溢价率(%)",
            "加权均价",
            "溢价率(%)",
            "#0d4ea6",
            "#93a4d3",
        )

    market_overview_history = attachment_history.get("market_overview_history", pd.DataFrame())
    row6_col1, row6_col2 = st.columns(2)
    with row6_col1:
        render_line_history_chart(
            "全市场平均与加权转股溢价率",
            market_overview_history,
            ["平均转股溢价率(%)", "加权转股溢价率(%)"],
            "转股溢价率(%)",
            ["#0d4ea6", "#93a4d3"],
        )
    with row6_col2:
        render_line_history_chart(
            "全市场剩余面额（亿）",
            market_overview_history,
            ["全市场剩余面额（亿）"],
            "亿元",
            ["#0d4ea6"],
        )

    row7_col1, row7_col2 = st.columns(2)
    with row7_col1:
        render_line_history_chart(
            "全市场换手",
            market_overview_history,
            ["全市场换手"],
            "换手率(%)",
            ["#0d4ea6"],
        )
    with row7_col2:
        render_line_history_chart(
            "全市场截面波动",
            market_overview_history,
            ["全市场截面波动(%)"],
            "波动(%)",
            ["#0d4ea6"],
        )


def render_market_page(snapshot: pd.DataFrame, history: pd.DataFrame, summary_table: pd.DataFrame) -> None:
    """渲染市场概览页。

    页面展示市场级历史主图、规模图、在市个数图，以及价格中位数和平价中位数
    的合并时序图。对旧缓存缺失的新字段会做兼容补列，避免字段升级后直接报错。
    """
    st.subheader("市场概览")
    st.caption("对应参考文件中的周度行情复盘、转债历史行情、整体价格和估值情况。")

    history = history.copy()
    if "total_remaining_size_billion" not in history.columns:
        history["total_remaining_size_billion"] = np.nan
    if "median_parity" not in history.columns:
        history["median_parity"] = np.nan
    latest = history.iloc[-1]
    prev = history.iloc[-2] if len(history) > 1 else latest
    latest_total_size = latest["total_remaining_size_billion"] if pd.notna(latest["total_remaining_size_billion"]) else snapshot["remaining_size_billion"].sum()
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("样本券数", str(int(latest["bond_count"])), f"较前日 {int(latest['bond_count'] - prev['bond_count']):+d}")
    with c2:
        metric_card("等权指数", format_num(latest["equal_weight_index"]), format_pct((latest["equal_weight_return"] or 0) * 100))
    with c3:
        metric_card("加权指数", format_num(latest["weighted_index"]), format_pct((latest["weighted_return"] or 0) * 100))
    with c4:
        metric_card("转债总规模", format_num(latest_total_size), f"亿元, 均价 {format_num(latest['avg_price'])}")

    chart_col, summary_col = st.columns([1.7, 1.1])
    with chart_col:
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=history["date"],
                y=history["equal_weight_index"],
                mode="lines",
                name="转债等权指数",
                line=dict(color="#b42318", width=2.8),
            )
        )
        fig.add_trace(
            go.Scatter(
                x=history["date"],
                y=history["weighted_index"],
                mode="lines",
                name="转债加权指数",
                line=dict(color="#d9822b", width=2.6),
            )
        )
        fig.add_trace(
            go.Bar(
                x=history["date"],
                y=history["estimated_turnover_billion"],
                name="估算成交额(亿元)",
                marker_color="rgba(24, 34, 47, 0.18)",
                yaxis="y2",
            )
        )
        fig.update_layout(
            height=440,
            margin=dict(l=12, r=12, t=18, b=12),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(255,255,255,0.65)",
            legend=dict(orientation="h", y=1.02, x=0.01),
            yaxis=dict(title="指数"),
            yaxis2=dict(title="亿元", overlaying="y", side="right", showgrid=False),
        )
        apply_plotly_style(fig, time_axis=True)
        apply_trading_day_axis(fig, history["date"])
        st.plotly_chart(fig, use_container_width=True)

    with summary_col:
        st.markdown("**估值快照**")
        st.dataframe(summary_table, use_container_width=True, hide_index=True)

    st.markdown("**全市场可转债规模时序走势图**")
    size_history = history[["date", "total_remaining_size_billion"]].copy()
    size_history = size_history.dropna(subset=["total_remaining_size_billion"])
    if size_history.empty:
        st.info("当前历史缓存中缺少可用的规模序列。已兼容旧缓存；如仍为空，可点击侧边栏“强制刷新数据缓存”。")
    else:
        turnover_fig = go.Figure()
        turnover_fig.add_trace(
            go.Bar(
                x=size_history["date"],
                y=size_history["total_remaining_size_billion"],
                name="全市场可转债规模(亿元)",
                marker_color="#b42318",
            )
        )
        turnover_fig.update_layout(
            height=320,
            margin=dict(l=12, r=12, t=10, b=10),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(255,255,255,0.65)",
            yaxis=dict(title="亿元"),
        )
        apply_plotly_style(turnover_fig, time_axis=True)
        apply_trading_day_axis(turnover_fig, size_history["date"])
        st.plotly_chart(turnover_fig, use_container_width=True)

    c5, c6 = st.columns([1.0, 2.0])
    with c5:
        st.markdown("**在市个数时序走势**")
        count_history = history[["date", "bond_count"]].dropna(subset=["bond_count"]).copy()
        if count_history.empty:
            st.info("当前没有可展示的在市个数序列。")
        else:
            count_fig = go.Figure()
            count_fig.add_trace(
                go.Scatter(
                    x=count_history["date"],
                    y=count_history["bond_count"],
                    mode="lines",
                    name="在市个数",
                    line=dict(color="#18222f", width=2.6),
                )
            )
            count_fig.update_layout(
                height=300,
                margin=dict(l=12, r=12, t=10, b=10),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(255,255,255,0.65)",
                yaxis=dict(title="只数"),
            )
            apply_plotly_style(count_fig, time_axis=True)
            apply_trading_day_axis(count_fig, count_history["date"])
            st.plotly_chart(count_fig, use_container_width=True)
    with c6:
        st.markdown("**转债价格中位数和平价中位数时序走势**")
        median_price_history = history[["date", "median_price"]].dropna(subset=["median_price"]).copy()
        median_parity_history = history[["date", "median_parity"]].dropna(subset=["median_parity"]).copy()
        if median_price_history.empty and median_parity_history.empty:
            st.info("当前没有可展示的价格中位数或平价中位数序列。")
        else:
            median_combo_fig = go.Figure()
            if not median_price_history.empty:
                median_combo_fig.add_trace(
                go.Scatter(
                    x=median_price_history["date"],
                    y=median_price_history["median_price"],
                    mode="lines",
                    name="价格中位数",
                    line=dict(color="#d9822b", width=2.6),
                )
                )
            if not median_parity_history.empty:
                median_combo_fig.add_trace(
                    go.Scatter(
                        x=median_parity_history["date"],
                        y=median_parity_history["median_parity"],
                        mode="lines",
                        name="平价中位数",
                        line=dict(color="#b42318", width=2.6),
                    )
                )
            median_combo_fig.update_layout(
                height=320,
                margin=dict(l=12, r=12, t=10, b=10),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(255,255,255,0.65)",
                legend=dict(orientation="h", x=0.01, y=1.02),
                yaxis=dict(title="中位数"),
            )
            axis_source = median_price_history["date"] if not median_price_history.empty else median_parity_history["date"]
            apply_plotly_style(median_combo_fig, time_axis=True)
            apply_trading_day_axis(median_combo_fig, axis_source)
            st.plotly_chart(median_combo_fig, use_container_width=True)


def render_history_coverage(overview: dict[str, object], snapshot: pd.DataFrame, as_of_date: pd.Timestamp) -> None:
    """渲染全历史覆盖摘要卡片。"""
    st.markdown("**全历史覆盖**")
    c1, c2, c3 = st.columns(3)
    with c1:
        metric_card("历史跨度", f"{overview['history_years']:.1f}年", f"{overview['trading_days']} 个交易日")
    with c2:
        metric_card("当前活跃样本", str(int(snapshot["order_book_id"].nunique())), f"累计覆盖 {overview['bond_count']} 只")
    with c3:
        metric_card("最新交易日", str(as_of_date.date()), f"起始于 {overview['start_date']}")


def render_review_page(review: dict[str, pd.DataFrame], snapshot: pd.DataFrame) -> None:
    """渲染周度复盘页。"""
    st.subheader("周度复盘")
    st.caption("对应参考文件中的周度行情复盘。下列收益均为样本内个券等权收益。")

    c1, c2, c3 = st.columns(3)
    c1.dataframe(review["industry"], use_container_width=True, hide_index=True)
    c2.dataframe(review["rating"], use_container_width=True, hide_index=True)
    c3.dataframe(review["style"], use_container_width=True, hide_index=True)

    top_movers = snapshot.sort_values("week_return", ascending=False).head(10)
    bottom_movers = snapshot.sort_values("week_return", ascending=True).head(10)
    c4, c5 = st.columns(2)
    with c4:
        st.markdown("**周度领涨**")
        st.dataframe(
            top_movers[["symbol", "market_price", "conversion_premium_pct", "week_return_pct", "credit_group", "industry_name"]],
            use_container_width=True,
            hide_index=True,
        )
    with c5:
        st.markdown("**周度领跌**")
        st.dataframe(
            bottom_movers[["symbol", "market_price", "conversion_premium_pct", "week_return_pct", "credit_group", "industry_name"]],
            use_container_width=True,
            hide_index=True,
        )


def render_valuation_page(
    snapshot: pd.DataFrame,
    parity_bucket: pd.DataFrame,
    price_bucket: pd.DataFrame,
    valuation_histories: dict[str, pd.DataFrame],
) -> None:
    """渲染估值分层页。"""
    st.subheader("估值与分层")
    st.caption("对应参考文件中的估值汇总、分平价估值、分价格估值和分平价理论溢价率。")

    left, right = st.columns([1.2, 1.0])
    with left:
        scatter_snapshot = prepare_scatter_size(snapshot, "remaining_size_billion")
        fig = px.scatter(
            scatter_snapshot,
            x="conversion_value",
            y="conversion_premium_pct",
            size="remaining_size_billion",
            color="credit_group",
            hover_data=["symbol", "industry_name", "market_price", "double_low_factor"],
            labels={"conversion_value": "平价", "conversion_premium_pct": "转股溢价率(%)", "remaining_size_billion": "剩余规模(亿元)"},
            color_discrete_sequence=["#b42318", "#d24d3f", "#d9822b", "#7a1912"],
        )
        fig.update_layout(
            height=470,
            margin=dict(l=10, r=10, t=20, b=10),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(255,255,255,0.65)",
        )
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)

    with right:
        st.markdown("**当前截面分位桶统计**")
        st.dataframe(parity_bucket, use_container_width=True, hide_index=True)

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**分平价估值**")
        fig = px.bar(
            parity_bucket,
            x="平价分组",
            y="平均转股溢价率(%)",
            color="样本数",
            color_continuous_scale=[[0, "#f6d2cf"], [1, "#b42318"]],
        )
        fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        st.markdown("**分价格估值**")
        price_bucket_long = price_bucket.melt(
            id_vars="价格分组",
            value_vars=["平均转股溢价率(%)", "平均纯债溢价率(%)", "平均纯债YTM(%)"],
            var_name="指标",
            value_name="数值",
        )
        price_bucket_long["数值"] = pd.to_numeric(price_bucket_long["数值"], errors="coerce")
        fig = px.bar(
            price_bucket_long,
            x="价格分组",
            y="数值",
            color="指标",
            barmode="group",
            color_discrete_sequence=["#b42318", "#d9822b", "#18222f"],
        )
        fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)

    render_parity_history_chart(
        "各平价区间转股溢价率历史时序",
        valuation_histories.get("conversion_premium", pd.DataFrame()),
        "转股溢价率(%)",
        "80元以下区间(%)",
    )
    render_parity_history_chart(
        "各平价区间纯债溢价率历史时序",
        valuation_histories.get("pure_bond_premium", pd.DataFrame()),
        "纯债溢价率(%)",
        "80元以下区间(%)",
    )
    render_parity_history_chart(
        "各平价区间纯债YTM历史时序",
        valuation_histories.get("ytm", pd.DataFrame()),
        "纯债YTM(%)",
        "80元以下区间(%)",
    )
    render_parity_history_chart(
        "各平价区间转债数量历史时序",
        valuation_histories.get("bond_count", pd.DataFrame()),
        "转债数量(个)",
        "80元以下区间(个)",
    )


def render_factor_page(report: dict[str, object]) -> None:
    """渲染因子表现页。"""
    st.subheader("因子表现")
    st.caption("对应参考文件中的转债因子表现汇总、分阶段月度收益对比、分状态月度收益对比。当前版本仅基于转债截面可直接构造的因子。")

    summary = format_factor_summary(report["summary"])
    st.dataframe(summary, use_container_width=True, hide_index=True)

    factor_names = list(report["curves"].keys())
    selected_factor = st.selectbox("选择因子", factor_names, index=0)
    curves = report["curves"][selected_factor]

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=curves["date"], y=curves["long_leg"], mode="lines", name="多头净值", line=dict(color="#b42318", width=2.8)))
    fig.add_trace(go.Scatter(x=curves["date"], y=curves["benchmark"], mode="lines", name="等权基准", line=dict(color="#d9822b", width=2.6)))
    fig.add_trace(go.Scatter(x=curves["date"], y=curves["long_short"], mode="lines", name="多空净值", line=dict(color="#18222f", width=2.2, dash="dot")))
    fig.update_layout(
        height=420,
        margin=dict(l=10, r=10, t=12, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(255,255,255,0.65)",
        legend=dict(orientation="h", x=0.01, y=1.02),
    )
    apply_plotly_style(fig, time_axis=True)
    apply_trading_day_axis(fig, curves["date"])
    st.plotly_chart(fig, use_container_width=True)

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**分阶段收益**")
        st.dataframe(build_stage_table(report["stage_tables"], selected_factor), use_container_width=True, hide_index=True)
    with c2:
        st.markdown("**分状态收益**")
        st.dataframe(build_regime_table(report["regime_tables"], selected_factor), use_container_width=True, hide_index=True)


def render_detail_page(detail: pd.DataFrame) -> None:
    """渲染个券明细页。"""
    st.subheader("个券明细")
    st.caption("用于筛选低估值、防御型和高风险可转债。")
    st.dataframe(detail, use_container_width=True, hide_index=True, height=560)


def render_ct_cross_section_page(report: dict[str, pd.DataFrame], history_report: dict[str, pd.DataFrame]) -> None:
    """渲染财通式截面监控页。"""
    st.subheader("财通式截面监控")
    st.caption("吸收 【财通固收】转债周数据更新 的个券收盘汇总、价格区间、平价、转股溢价率、成交额、YTM、隐含波动率与评级分布框架，并补充附件中的历史监控图。")

    c1, c2 = st.columns([0.8, 1.2])
    with c1:
        st.markdown("**价格总览**")
        st.dataframe(report["price_summary"], use_container_width=True, hide_index=True)
    with c2:
        st.markdown("**个券收盘汇总**")
        st.dataframe(report["closing_summary"].head(20), use_container_width=True, hide_index=True, height=420)

    c3, c4 = st.columns(2)
    with c3:
        st.markdown("**各价格区间分布**")
        fig = px.bar(report["price_distribution"], x="价格区间", y="数量", text="数量", color="占比", color_continuous_scale=[[0, "#f6d2cf"], [1, "#b42318"]])
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)
    with c4:
        st.markdown("**平价区间分布**")
        fig = px.bar(report["parity_distribution"], x="平价区间", y="数量", text="数量", color="占比", color_continuous_scale=[[0, "#f6d2cf"], [1, "#b42318"]])
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)

    c5, c6, c7 = st.columns(3)
    with c5:
        st.markdown("**多分类转股溢价率: 按平价**")
        st.dataframe(report["premium_by_parity"], use_container_width=True, hide_index=True)
    with c6:
        st.markdown("**多分类转股溢价率: 按余额**")
        st.dataframe(report["premium_by_balance"], use_container_width=True, hide_index=True)
    with c7:
        st.markdown("**多分类转股溢价率: 按评级**")
        st.dataframe(report["premium_by_rating"], use_container_width=True, hide_index=True)

    c8, c9, c10 = st.columns(3)
    with c8:
        st.markdown("**成交额相关: 分评级**")
        st.dataframe(report["turnover_by_rating"], use_container_width=True, hide_index=True)
    with c9:
        st.markdown("**成交额相关: 分余额**")
        st.dataframe(report["turnover_by_size"], use_container_width=True, hide_index=True)
    with c10:
        st.markdown("**多分类纯债YTM**")
        st.dataframe(report["ytm_observation"], use_container_width=True, hide_index=True)

    c11, c12 = st.columns(2)
    with c11:
        st.markdown("**多平价隐含波动率**")
        st.dataframe(report["iv_by_parity"], use_container_width=True, hide_index=True)
    with c12:
        st.markdown("**各评级分布**")
        st.dataframe(report["rating_distribution"], use_container_width=True, hide_index=True)

    st.markdown("**历史监控图**")
    h1, h2 = st.columns(2)
    with h1:
        render_stacked_share_history_chart(
            "各平价分布",
            history_report.get("parity_share_history", pd.DataFrame()),
            ["#d9e3ff", "#9fb7ff", "#5c86ff", "#1f55d4", "#103a87"],
        )
    with h2:
        render_line_history_chart(
            "偏股平价溢价率（平价>85）",
            history_report.get("equity_premium_history", pd.DataFrame()),
            ["偏股平价溢价率(%)"],
            "转股溢价率(%)",
            ["#0d4ea6"],
        )

    h3, h4 = st.columns(2)
    with h3:
        render_line_history_chart(
            "不同YTM转债数量",
            history_report.get("ytm_count_history", pd.DataFrame()),
            ["YTM大于0只数", "YTM大于3只数", "YTM在3到5只数"],
            "只数",
            ["#7b8794", "#8cc0ff", "#103a87"],
        )
    with h4:
        render_line_history_chart(
            "不同YTM转债余额",
            history_report.get("ytm_balance_history", pd.DataFrame()),
            ["YTM大于0余额(亿元)", "YTM大于3余额(亿元)", "YTM在3到5余额(亿元)"],
            "亿元",
            ["#7b8794", "#8cc0ff", "#103a87"],
        )

    h5, h6 = st.columns(2)
    with h5:
        render_stacked_share_history_chart(
            "成交额分布-分评级",
            history_report.get("turnover_share_by_rating_history", pd.DataFrame()),
            ["#cfd8f6", "#b8c8f0", "#9ab2e8", "#7f9dde", "#5f86d0", "#3f6dbf", "#1e55ad", "#123d82"],
        )
    with h6:
        render_stacked_share_history_chart(
            "成交额分布-分余额",
            history_report.get("turnover_share_by_size_history", pd.DataFrame()),
            ["#d8e2f8", "#5d8ce3", "#12479a"],
        )

    h7, h8 = st.columns(2)
    with h7:
        render_line_history_chart(
            "市场综合波动率中位数",
            history_report.get("median_iv_history", pd.DataFrame()),
            ["市场综合隐含波动率中位数(%)"],
            "隐含波动率(%)",
            ["#0d4ea6"],
        )
    with h8:
        render_line_history_chart(
            "分价位隐含波动率",
            history_report.get("iv_by_price_history", pd.DataFrame()).reset_index().rename(columns={"index": "date"}),
            ["低于90", "90-100", "100-110", "110-120", "120以上"],
            "隐含波动率(%)",
            ["#0d4ea6", "#2d63bf", "#537cd6", "#829bdf", "#b8c8ef"],
        )


def render_trigger_page(trigger_report: dict[str, pd.DataFrame]) -> None:
    """渲染触发监控页。"""
    st.subheader("触发监控")
    st.caption("吸收财通框架中的有条件回售、下修、赎回触发监控。当前版本基于转债侧可得状态码、触发价格和累计触发天数构建。")

    c1, c2 = st.columns([0.6, 1.4])
    with c1:
        st.markdown("**监控摘要**")
        st.dataframe(trigger_report["summary"], use_container_width=True, hide_index=True)
    with c2:
        st.markdown("**赎回监控**")
        st.dataframe(trigger_report["redemption"].head(20), use_container_width=True, hide_index=True, height=320)

    c3, c4 = st.columns(2)
    with c3:
        st.markdown("**回售监控**")
        st.dataframe(trigger_report["put_back"].head(20), use_container_width=True, hide_index=True, height=360)
    with c4:
        st.markdown("**下修监控**")
        st.dataframe(trigger_report["reset"].head(20), use_container_width=True, hide_index=True, height=360)


def render_conversion_event_page(report: dict[str, pd.DataFrame]) -> None:
    """渲染转股价事件库与下修回溯页。"""
    st.subheader("转股价事件")
    st.caption("基于转股价历史变动文件构建事件库，并对转股价下调后的价格、平价和溢价率变化做回溯。")

    if report["event_library"].empty:
        st.info("当前数据下没有可用的转股价事件记录。")
        return

    c1, c2, c3 = st.columns([0.8, 1.1, 1.1])
    with c1:
        st.markdown("**事件摘要**")
        st.dataframe(report["summary"], use_container_width=True, hide_index=True)
    with c2:
        st.markdown("**年度下调事件数**")
        if not report["yearly_down_events"].empty:
            fig = px.bar(report["yearly_down_events"], x="年份", y="下调事件数", color="平均调价幅度", color_continuous_scale=[[0, "#f6d2cf"], [1, "#b42318"]])
            fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
            apply_plotly_style(fig)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("暂无下调事件。")
    with c3:
        st.markdown("**下调事件标签回溯**")
        st.dataframe(report["label_stats"], use_container_width=True, hide_index=True)

    st.markdown("**近期下调事件**")
    st.dataframe(report["recent_down_events"], use_container_width=True, hide_index=True, height=360)

    st.markdown("**完整转股价事件库**")
    st.dataframe(report["event_library"], use_container_width=True, hide_index=True, height=520)


def render_bond_floor_page(
    report: dict[str, pd.DataFrame],
    price_basis: str,
    min_floor_value: float,
    min_cashflow_count: int,
) -> None:
    """渲染债底分析页。"""
    st.subheader("债底分析")
    st.caption("结合现金流计划与标准贴现率，估算已覆盖未来现金流的现值，并与指标纯债价值及当前价格进行对照。若当前分析日缺少未来支付记录，页面会提示覆盖不足。")

    cross_section = report["cross_section"].copy()
    required_defaults = {
        "应计利息": np.nan,
        "当前全价": cross_section["价格"] if "价格" in cross_section.columns else np.nan,
        "当前净价": cross_section["价格"] if "价格" in cross_section.columns else np.nan,
        "全价覆盖现金流溢价率(%)": np.nan,
        "净价覆盖现金流溢价率(%)": np.nan,
        "全价债性拆解残差": np.nan,
        "净价债性拆解残差": np.nan,
        "剩余现金流笔数": np.nan,
    }
    for column, default_value in required_defaults.items():
        if column not in cross_section.columns:
            cross_section[column] = default_value

    if cross_section.empty:
        st.info("当前过滤条件下没有可用于债底分析的样本。")
        return

    covered = cross_section[cross_section["现金流覆盖"]].copy() if "现金流覆盖" in cross_section.columns else pd.DataFrame()
    if covered.empty:
        st.warning("当前分析日缺少与存量券匹配的未来现金流记录，覆盖现金流现值暂无法计算。可切换到更早的交易日查看有覆盖样本。")

    price_column = "当前全价" if price_basis == "全价" else "当前净价"
    premium_column = "全价覆盖现金流溢价率(%)" if price_basis == "全价" else "净价覆盖现金流溢价率(%)"
    option_column = "全价债性拆解残差" if price_basis == "全价" else "净价债性拆解残差"
    filtered_covered = covered[
        covered["覆盖现金流现值"].fillna(-np.inf) >= min_floor_value
    ].copy()
    filtered_covered = filtered_covered[
        filtered_covered["剩余现金流笔数"].fillna(0) >= min_cashflow_count
    ].copy()
    if not covered.empty and filtered_covered.empty:
        st.info("当前阈值下没有满足条件的覆盖样本，可调低最小覆盖现金流现值或最少剩余现金流笔数。")

    display_summary = report["summary"].copy()
    if not filtered_covered.empty or min_floor_value > 0:
        sample_count = int(cross_section["转债代码"].nunique())
        covered_count = int(filtered_covered["转债代码"].nunique())
        summary_map = {
            "样本券数": float(sample_count),
            "现金流覆盖券数": float(covered_count),
            "现金流覆盖率(%)": round(covered_count / max(sample_count, 1) * 100, 2),
            "平均标准贴现率(%)": round(cross_section["标准贴现率(%)"].mean(), 2) if "标准贴现率(%)" in cross_section.columns else np.nan,
            "平均应计利息": round(cross_section["应计利息"].mean(), 2),
            "平均覆盖现金流现值": round(filtered_covered["覆盖现金流现值"].mean(), 2),
            "平均指标纯债价值": round(filtered_covered["指标纯债价值"].mean(), 2),
            "低于覆盖现金流现值只数": float(int((filtered_covered[price_column] < filtered_covered["覆盖现金流现值"]).sum())),
            "平均全价覆盖现金流溢价率(%)": round(filtered_covered["全价覆盖现金流溢价率(%)"].mean(), 2),
        }
        display_summary["数值"] = display_summary["指标"].map(summary_map)

    rating_display = (
        filtered_covered.groupby("最新评级", dropna=False)
        .agg(
            样本数=("转债代码", "nunique"),
            平均标准贴现率=("标准贴现率(%)", "mean"),
            平均覆盖现金流现值=("覆盖现金流现值", "mean"),
            平均全价覆盖现金流溢价率=("全价覆盖现金流溢价率(%)", "mean"),
            平均净价覆盖现金流溢价率=("净价覆盖现金流溢价率(%)", "mean"),
        )
        .reset_index()
        .rename(columns={"最新评级": "评级分类", "平均标准贴现率": "平均标准贴现率(%)", "平均全价覆盖现金流溢价率": "平均全价覆盖现金流溢价率(%)", "平均净价覆盖现金流溢价率": "平均净价覆盖现金流溢价率(%)"})
        .round(2)
    )

    c1, c2 = st.columns([0.7, 1.3])
    with c1:
        st.markdown("**债底摘要**")
        st.dataframe(display_summary, use_container_width=True, hide_index=True)
    with c2:
        st.markdown("**覆盖现金流现值 vs 当前价格**")
        if filtered_covered.empty:
            st.info("当前分析日没有可绘制的覆盖现金流现值样本。")
        else:
            covered_scatter = prepare_scatter_size(filtered_covered, "剩余规模(亿元)")
            fig = px.scatter(
                covered_scatter,
                x="覆盖现金流现值",
                y=price_column,
                size="剩余规模(亿元)",
                color="最新评级",
                hover_data=["转债简称", "行业", premium_column, "应计利息", "标准贴现率(%)", "纯债YTM(%)", option_column],
                color_discrete_sequence=["#b42318", "#d24d3f", "#d9822b", "#7a1912"],
            )
            fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(255,255,255,0.65)")
            apply_plotly_style(fig)
            st.plotly_chart(fig, use_container_width=True)

    c3, c4 = st.columns([0.8, 1.2])
    with c3:
        st.markdown("**分评级贴现率与覆盖现金流溢价率**")
        st.dataframe(rating_display, use_container_width=True, hide_index=True, height=340)
    with c4:
        st.markdown("**覆盖现金流现值偏低样本**")
        st.dataframe(filtered_covered.sort_values(premium_column).head(30) if not filtered_covered.empty else filtered_covered, use_container_width=True, hide_index=True, height=340)

    option_source = filtered_covered if not filtered_covered.empty else cross_section
    bond_options = option_source[["转债代码", "转债简称"]].drop_duplicates().sort_values(["转债简称", "转债代码"])
    option_map = {f"{row.转债简称} | {row.转债代码}": row.转债代码 for row in bond_options.itertuples(index=False)}
    selected_display = st.selectbox("选择转债查看现金流与债底明细", list(option_map.keys()))
    selected_code = option_map[selected_display]
    selected_row = cross_section[cross_section["转债代码"] == selected_code].iloc[0]
    schedule = report["cashflow_schedule"][report["cashflow_schedule"]["转债代码"] == selected_code].copy()

    c5, c6, c7, c8 = st.columns(4)
    with c5:
        metric_card("当前价格", format_num(selected_row[price_column]), f"评级 {selected_row['最新评级']}")
    with c6:
        metric_card("覆盖现金流现值", format_num(selected_row["覆盖现金流现值"]), f"溢价率 {format_pct(selected_row[premium_column])}")
    with c7:
        metric_card("应计利息", format_num(selected_row["应计利息"]), f"拆解残差 {format_num(selected_row[option_column])}")
    with c8:
        metric_card("指标纯债价值", format_num(selected_row["指标纯债价值"]), f"偏离 {format_pct(selected_row['指标债底偏离(%)'])}")

    c9, c10, c11, c12 = st.columns(4)
    with c9:
        metric_card("当前全价", format_num(selected_row["当前全价"]), f"口径含应计利息")
    with c10:
        metric_card("当前净价", format_num(selected_row["当前净价"]), f"口径不含应计利息")
    with c11:
        metric_card("标准贴现率", format_pct(selected_row["标准贴现率(%)"]), f"剩余 {format_num(selected_row['剩余年限'])} 年")
    with c12:
        metric_card("下一笔现金流", format_num(selected_row["下一笔现金流"]), f"下一支付 {selected_row['下一支付日'] if pd.notna(selected_row['下一支付日']) else '-'}")

    if not schedule.empty:
        st.markdown("**未来现金流与现值分布**")
        fig = go.Figure()
        fig.add_trace(go.Bar(x=schedule["支付日"], y=schedule["现金流"], name="现金流", marker_color="#d9822b"))
        fig.add_trace(go.Scatter(x=schedule["支付日"], y=schedule["现值"], mode="lines+markers", name="现值", line=dict(color="#b42318", width=2.4)))
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(255,255,255,0.65)", yaxis=dict(title="金额"))
        apply_plotly_style(fig, time_axis=True)
        st.plotly_chart(fig, use_container_width=True)
    elif not bool(selected_row["现金流覆盖"]):
        st.info("该券在当前分析日没有匹配到未来现金流记录，因此不展示债底现金流拆解。")

    st.markdown("**现金流计划明细**")
    st.dataframe(schedule, use_container_width=True, hide_index=True, height=360)


def render_mr_pricing_page(
    report: dict[str, pd.DataFrame],
    detail_args: tuple[str, str, tuple[bool, float, float, float], tuple[float, float, int, int, str, float]],
) -> None:
    """渲染 MR 定价复现页。"""
    st.subheader("MR定价复现")
    st.caption("当前页同时展示两套口径：树法继续使用“二叉树回溯 + 条款代理”，LSM 口径使用风险中性路径模拟 + Longstaff-Schwartz continuation 回归。两者共享同一套债性锚、反推正股价格、波动率与条款输入，方便直接比较理论价、偏离和下修代理差异。")

    requested_as_of_date = pd.to_datetime(report.get("requested_as_of_date")) if report.get("requested_as_of_date") is not None else None
    pricing_input_date = pd.to_datetime(report.get("pricing_input_date")) if report.get("pricing_input_date") is not None else None
    if requested_as_of_date is not None and pricing_input_date is not None and pricing_input_date != requested_as_of_date:
        st.warning(f"当前选择日期 {requested_as_of_date.date()} 的收盘价已更新，但 MR 所需 indicators 尚未更新到同日。页面已自动回退至最近指标就绪日 {pricing_input_date.date()} 进行定价。")

    summary = report.get("summary", pd.DataFrame())
    assumptions = report.get("assumptions", pd.DataFrame())
    cross_section = report.get("cross_section", pd.DataFrame())
    history = report.get("history", pd.DataFrame())
    diagnostics = report.get("diagnostics", pd.DataFrame())
    if cross_section.empty:
        st.info("当前过滤条件下没有可用于 MR 定价复现的样本。")
        return

    summary_map = dict(zip(summary["指标"], summary["数值"])) if not summary.empty else {}
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("债底覆盖券数", str(int(summary_map.get("有债底覆盖券数", 0))), f"样本 {int(summary_map.get('样本券数', 0))} 只")
    with c2:
        metric_card("执行波动率来源", str(summary_map.get("执行波动率来源", "-")), f"均值 {format_pct(summary_map.get('平均执行波动率(%)'))}")
    with c3:
        metric_card("平均树理论价", format_num(summary_map.get("平均树理论价格")), f"平均 LSM {format_num(summary_map.get('平均LSM理论价格'))}")
    with c4:
        metric_card("平均树定价偏离", format_pct(summary_map.get("平均树定价偏离(%)")), f"树-LSM {format_num(summary_map.get('平均树LSM价差'))}")

    left, right = st.columns([1.1, 1.2])
    with left:
        st.markdown("**参数复现假设**")
        st.dataframe(prepare_display_table(assumptions), use_container_width=True, hide_index=True)
    with right:
        st.markdown("**当前全价 vs 理论价格对照**")
        tree_scatter = cross_section.dropna(subset=["当前全价", "树理论价格"]).copy()
        lsm_scatter = cross_section.dropna(subset=["当前全价", "LSM理论价格"]).copy()
        scatter_source = pd.concat(
            [
                tree_scatter.assign(方法="树法", 理论价格=tree_scatter["树理论价格"], 定价偏离=tree_scatter["树定价偏离(%)"], 主导动作=tree_scatter["树根节点动作"]),
                lsm_scatter.assign(方法="LSM", 理论价格=lsm_scatter["LSM理论价格"], 定价偏离=lsm_scatter["LSM定价偏离(%)"], 主导动作=lsm_scatter["LSM主导动作"]),
            ],
            ignore_index=True,
        )
        if scatter_source.empty:
            st.info("当前没有足够样本绘制 MR 理论价格散点图。")
        else:
            scatter_source = prepare_scatter_size(scatter_source, "剩余规模(亿元)")
            fig = px.scatter(
                scatter_source,
                x="理论价格",
                y="当前全价",
                color="方法",
                symbol="方法",
                size="剩余规模(亿元)",
                hover_data=["转债简称", "最新评级", "标准贴现率(%)", "执行波动率(%)", "定价偏离", "主导动作"],
                color_discrete_map={"树法": "#b42318", "LSM": "#185abd"},
            )
            axis_floor = min(scatter_source["理论价格"].min(), scatter_source["当前全价"].min())
            axis_cap = max(scatter_source["理论价格"].max(), scatter_source["当前全价"].max())
            fig.add_trace(
                go.Scatter(
                    x=[axis_floor, axis_cap],
                    y=[axis_floor, axis_cap],
                    mode="lines",
                    name="45度线",
                    line=dict(color="#18222f", width=1.6, dash="dot"),
                )
            )
            fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(255,255,255,0.65)")
            apply_plotly_style(fig)
            st.plotly_chart(fig, use_container_width=True)

    c5, c6 = st.columns(2)
    with c5:
        st.markdown("**树口径相对低估**")
        st.dataframe(cross_section.nsmallest(20, "树定价偏离(%)"), use_container_width=True, hide_index=True, height=360)
    with c6:
        st.markdown("**LSM口径相对低估**")
        st.dataframe(cross_section.nsmallest(20, "LSM定价偏离(%)"), use_container_width=True, hide_index=True, height=360)

    option_map = {
        f"{row.转债简称} | {row.转债代码}": row.转债代码
        for row in cross_section[["转债代码", "转债简称"]].drop_duplicates().sort_values(["转债简称", "转债代码"]).itertuples(index=False)
    }
    option_labels = list(option_map.keys())
    bridge_ready_codes = set(
        cross_section.loc[
            cross_section[["树债性锚", "树股性价值", "树理论价格", "当前全价"]].notna().all(axis=1),
            "转债代码",
        ]
    )
    default_index = 0
    if bridge_ready_codes:
        for idx, label in enumerate(option_labels):
            if option_map[label] in bridge_ready_codes:
                default_index = idx
                break
    selected_display = st.selectbox("选择转债查看 MR 输入与波动率路径", option_labels, index=default_index)
    selected_code = option_map[selected_display]
    selected_row = cross_section[cross_section["转债代码"] == selected_code].iloc[0]
    selected_history = history[history["转债代码"] == selected_code].copy()
    selected_diagnostics = diagnostics[diagnostics["转债代码"] == selected_code].copy()
    detail_report = get_mr_single_bond_detail_cached(*detail_args, selected_code)
    detail_inputs = detail_report.get("inputs", pd.DataFrame())
    detail_calibration = detail_report.get("calibration", pd.DataFrame())
    detail_lattice = detail_report.get("lattice", pd.DataFrame())
    detail_sensitivity = detail_report.get("sensitivity", pd.DataFrame())

    c7, c8, c9, c10 = st.columns(4)
    with c7:
        metric_card("当前全价", format_num(selected_row["当前全价"]), f"债性锚 {format_num(selected_row['树债性锚'])}")
    with c8:
        metric_card("树理论价", format_num(selected_row["树理论价格"]), f"偏离 {format_pct(selected_row['树定价偏离(%)'])}")
    with c9:
        metric_card("LSM理论价", format_num(selected_row["LSM理论价格"]), f"偏离 {format_pct(selected_row['LSM定价偏离(%)'])}")
    with c10:
        metric_card("树-LSM价差", format_num(selected_row["树LSM价差"]), f"树 {selected_row['树根节点动作']} / LSM {selected_row['LSM主导动作']}")

    render_single_bond_method_comparison(selected_row)

    single_bond_method = {
        "树法": "tree",
        "LSM": "lsm",
    }[
        st.radio("单券定价方法", ["树法", "LSM"], horizontal=True, index=0)
    ]

    d1, d2 = st.columns([1.15, 0.85])
    with d1:
        render_pricing_bridge_chart(selected_row, single_bond_method)
    with d2:
        st.markdown("**当前定价诊断**")
        if selected_diagnostics.empty:
            st.info("当前没有可展示的定价诊断。")
        else:
            diagnostic_display = selected_diagnostics[[
                "当前全价",
                "树债性锚",
                "市场股性价值",
                "树股性价值",
                "LSM股性价值",
                "树理论价格",
                "LSM理论价格",
                "树LSM价差",
                "树LSM价差(%)",
                "理论价缺口",
                "树定价偏离(%)",
                "LSM定价偏离(%)",
                "债性占比(树)",
                "股性占比(树)",
                "股性解释率(树)",
                "树根节点动作",
                "LSM主导动作",
                "执行波动率来源",
                "债性锚来源",
            ]].T.reset_index()
            diagnostic_display.columns = ["诊断项", "数值"]
            diagnostic_display["数值"] = diagnostic_display["数值"].map(
                lambda value: format_num(value, 4) if isinstance(value, (int, float, np.floating)) and pd.notna(value) else value if pd.notna(value) else "-"
            )
            st.dataframe(diagnostic_display, use_container_width=True, hide_index=True, height=320)

    z1, z2 = st.columns([0.8, 1.2])
    with z1:
        st.markdown("**单券定价输入**")
        st.dataframe(detail_inputs, use_container_width=True, hide_index=True, height=280)
    with z2:
        st.markdown("**隐含参数反解**")
        st.dataframe(detail_calibration, use_container_width=True, hide_index=True, height=280)

    h1, h2 = st.columns(2)
    with h1:
        render_line_history_chart(
            "反推正股价格与模型转股价",
            selected_history,
            ["反推正股价格", "模型转股价"],
            "价格",
            ["#0d4ea6", "#d9822b"],
        )
    with h2:
        render_line_history_chart(
            "HV90 与指标IV",
            selected_history,
            ["HV90(%)", "指标IV(%)"],
            "波动率(%)",
            ["#b42318", "#93a4d3"],
        )

    h3, h4 = st.columns(2)
    with h3:
        render_line_history_chart(
            "历史价格与代理理论价",
            selected_history,
            ["当前全价", "历史代理理论价(HV90)", "指标纯债价值"],
            "价格",
            ["#18222f", "#b42318", "#d9822b"],
        )
        st.caption("历史代理理论价的债性腿使用指标纯债价值，便于连续回看输入路径；当前截面理论价仍以覆盖现金流现值为准。")
    with h4:
        render_line_history_chart(
            "历史股性价值解释",
            selected_history,
            ["市场股性价值代理", "BS股性价值(HV90)", "BS股性价值(IV)"],
            "价值",
            ["#18222f", "#b42318", "#93a4d3"],
        )

    render_line_history_chart(
        "历史定价偏离",
        selected_history,
        ["历史HV90定价偏离(%)", "历史IV定价偏离(%)"],
        "偏离(%)",
        ["#b42318", "#93a4d3"],
        height=280,
    )

    k1, k2 = st.columns([1.1, 0.9])
    with k1:
        st.markdown("**树节点回溯样本**")
        if detail_lattice.empty:
            st.info("当前单券没有足够输入构建节点回溯样本。")
        else:
            st.dataframe(detail_lattice, use_container_width=True, hide_index=True, height=320)
    with k2:
        st.markdown("**参数敏感性**")
        st.dataframe(detail_sensitivity, use_container_width=True, hide_index=True, height=320)

    render_mr_methodology_notes(selected_row)

    st.markdown("**MR 定价复现截面**")
    st.dataframe(cross_section, use_container_width=True, hide_index=True, height=520)


def render_mr_single_bond_fast_page(detail_report: dict[str, pd.DataFrame]) -> None:
    """渲染单券优先模式的 MR 页。"""
    st.subheader("MR定价复现")
    st.caption("当前为单券优先模式：先选择转债，再仅计算该券的树法、LSM 与 MR 代理口径，避免先跑全市场定价截面。")

    summary_frame = detail_report.get("summary_row", pd.DataFrame())
    if summary_frame.empty:
        st.info("当前单券缺少可用于 MR 定价的输入。")
        return
    selected_row = summary_frame.iloc[0]
    requested_as_of_date = pd.to_datetime(detail_report.get("requested_as_of_date")) if detail_report.get("requested_as_of_date") is not None else None
    pricing_input_date = pd.to_datetime(detail_report.get("pricing_input_date")) if detail_report.get("pricing_input_date") is not None else None
    if requested_as_of_date is not None and pricing_input_date is not None and pricing_input_date != requested_as_of_date:
        st.warning(f"当前选择日期 {requested_as_of_date.date()} 的收盘价已更新，但 MR 所需 indicators 尚未更新到同日。页面已自动回退至最近指标就绪日 {pricing_input_date.date()} 进行定价。")

    detail_inputs = detail_report.get("inputs", pd.DataFrame())
    detail_calibration = detail_report.get("calibration", pd.DataFrame())
    detail_lattice = detail_report.get("lattice", pd.DataFrame())
    detail_sensitivity = detail_report.get("sensitivity", pd.DataFrame())
    detail_history = detail_report.get("history", pd.DataFrame())
    detail_diagnostics = detail_report.get("diagnostics", pd.DataFrame())

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("当前全价", format_num(selected_row["当前全价"]), f"债性锚 {format_num(selected_row['树债性锚'])}")
    with c2:
        metric_card("树理论价", format_num(selected_row["树理论价格"]), f"偏离 {format_pct(selected_row['树定价偏离(%)'])}")
    with c3:
        metric_card("LSM理论价", format_num(selected_row["LSM理论价格"]), f"偏离 {format_pct(selected_row['LSM定价偏离(%)'])}")
    with c4:
        metric_card("树-LSM价差", format_num(selected_row["树LSM价差"]), f"树 {selected_row['树根节点动作']} / LSM {selected_row['LSM主导动作']}")

    render_single_bond_method_comparison(selected_row)

    single_bond_method = {
        "树法": "tree",
        "LSM": "lsm",
    }[
        st.radio("单券定价方法", ["树法", "LSM"], horizontal=True, index=0, key="mr_single_fast_method")
    ]

    d1, d2 = st.columns([1.15, 0.85])
    with d1:
        render_pricing_bridge_chart(selected_row, single_bond_method)
    with d2:
        st.markdown("**当前定价诊断**")
        if detail_diagnostics.empty:
            st.info("当前没有可展示的定价诊断。")
        else:
            diagnostic_display = detail_diagnostics[[
                "当前全价",
                "树债性锚",
                "市场股性价值",
                "树股性价值",
                "LSM股性价值",
                "树理论价格",
                "LSM理论价格",
                "树LSM价差",
                "树LSM价差(%)",
                "理论价缺口",
                "树定价偏离(%)",
                "LSM定价偏离(%)",
                "债性占比(树)",
                "股性占比(树)",
                "股性解释率(树)",
                "树根节点动作",
                "LSM主导动作",
                "执行波动率来源",
                "债性锚来源",
            ]].T.reset_index()
            diagnostic_display.columns = ["诊断项", "数值"]
            diagnostic_display["数值"] = diagnostic_display["数值"].map(
                lambda value: format_num(value, 4) if isinstance(value, (int, float, np.floating)) and pd.notna(value) else value if pd.notna(value) else "-"
            )
            st.dataframe(diagnostic_display, use_container_width=True, hide_index=True, height=320)

    z1, z2 = st.columns([0.8, 1.2])
    with z1:
        st.markdown("**单券定价输入**")
        st.dataframe(detail_inputs, use_container_width=True, hide_index=True, height=280)
    with z2:
        st.markdown("**隐含参数反解**")
        st.dataframe(detail_calibration, use_container_width=True, hide_index=True, height=280)

    h1, h2 = st.columns(2)
    with h1:
        render_line_history_chart(
            "反推正股价格与模型转股价",
            detail_history,
            ["反推正股价格", "模型转股价"],
            "价格",
            ["#0d4ea6", "#d9822b"],
        )
    with h2:
        render_line_history_chart(
            "HV90 与指标IV",
            detail_history,
            ["HV90(%)", "指标IV(%)"],
            "波动率(%)",
            ["#b42318", "#93a4d3"],
        )

    h3, h4 = st.columns(2)
    with h3:
        render_line_history_chart(
            "历史价格与代理理论价",
            detail_history,
            ["当前全价", "历史代理理论价(HV90)", "指标纯债价值"],
            "价格",
            ["#18222f", "#b42318", "#d9822b"],
        )
    with h4:
        render_line_history_chart(
            "历史股性价值解释",
            detail_history,
            ["市场股性价值代理", "BS股性价值(HV90)", "BS股性价值(IV)"],
            "价值",
            ["#18222f", "#b42318", "#93a4d3"],
        )

    render_line_history_chart(
        "历史定价偏离",
        detail_history,
        ["历史HV90定价偏离(%)", "历史IV定价偏离(%)"],
        "偏离(%)",
        ["#b42318", "#93a4d3"],
        height=280,
    )

    k1, k2 = st.columns([1.1, 0.9])
    with k1:
        st.markdown("**树节点回溯样本**")
        if detail_lattice.empty:
            st.info("当前单券没有足够输入构建节点回溯样本。")
        else:
            st.dataframe(detail_lattice, use_container_width=True, hide_index=True, height=320)
    with k2:
        st.markdown("**参数敏感性**")
        st.dataframe(detail_sensitivity, use_container_width=True, hide_index=True, height=320)

    render_mr_methodology_notes(selected_row)


def render_rating_industry_page(report: dict[str, pd.DataFrame]) -> None:
    """渲染评级与行业分析页。"""
    st.subheader("评级与行业分析")
    st.caption("吸收财通框架中的各评级均价、各行业偏股平价溢价率、各行业平均价格涨跌幅、各行业平价。近20日变化用于近似月度变化。")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**各评级均价**")
        fig = px.bar(report["rating_price"], x="评级分类", y="平均价格", color="平均价格", color_continuous_scale=[[0, "#f6d2cf"], [1, "#b42318"]])
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), paper_bgcolor="rgba(0,0,0,0)")
        apply_plotly_style(fig)
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        st.markdown("**各评级分布与溢价率**")
        st.dataframe(report["rating_distribution"], use_container_width=True, hide_index=True)

    c3, c4, c5 = st.columns(3)
    with c3:
        st.markdown("**各行业偏股平价溢价率**")
        st.dataframe(report["industry_premium"], use_container_width=True, hide_index=True, height=420)
    with c4:
        st.markdown("**各行业平均价格涨跌幅**")
        st.dataframe(report["industry_price"], use_container_width=True, hide_index=True, height=420)
    with c5:
        st.markdown("**各行业平价**")
        st.dataframe(report["industry_parity"], use_container_width=True, hide_index=True, height=420)


def render_method_page(overview: dict[str, object], config: AnalysisConfig) -> None:
    """渲染方法说明页。

    该页用于汇总当前数据边界、过滤条件、周报映射关系和未纳入项，帮助用户
    快速判断页面结果应如何解读。
    """
    st.subheader("方法说明")
    st.caption("说明当前框架和参考周报结果的映射关系，以及数据边界。")
    st.markdown(
        f"""
        - 数据目录: {overview['data_path']}
        - 样本起止: {overview['start_date']} 至 {overview['end_date']}
        - 历史覆盖: {overview['history_years']:.1f} 年，共 {overview['trading_days']} 个交易日；页面中的全历史均值与分位均基于该完整样本重算
        - 覆盖转债只数: {overview['bond_count']}
        - 周报映射: 周度复盘、历史行情、估值汇总、分平价/分价格估值、因子表现均已落地
        - 当前过滤: 剔除双高 = {config.exclude_double_high}，双高阈值 = 价格 >= {config.price_threshold:.1f} 且转股溢价率 >= {config.premium_threshold * 100:.1f}%
        - 因子回测: 使用日度调仓、次日收益检验，分五组构建多头、基准和多空组合
        - 估算成交额: 使用 剩余规模 × 换手率 近似，单位为亿元
        - 未纳入项: 参考文件中的权益指数和因子中性化，需要额外权益侧历史数据
        """
    )


def main() -> None:
    """应用主入口。

    流程分为四段：
    1. 读取页面参数。
    2. 加载最基础的数据面板和可选交易日。
    3. 构建当前分析日对应的快照与概览。
    4. 仅针对当前页面执行所需的额外计算和渲染。
    """
    inject_style()
    st.markdown(
        """
        <div class="hero">
            <h1>可转债估值与因子分析框架</h1>
            <p>基于 RQData 可转债日频与静态信息，按周报式结构展示市场复盘、估值分层、因子表现与明细筛选。</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.markdown("### 参数")
        data_path = st.text_input("数据目录", value=DEFAULT_DATA_PATH)
        if st.button("强制刷新数据缓存", use_container_width=True):
            clear_data_caches()
            st.cache_data.clear()
            st.rerun()
        selected_page = st.radio("页面", PAGE_OPTIONS, index=PAGE_OPTIONS.index("周度复盘"))
        exclude_double_high = st.checkbox("剔除双高", value=True)
        price_threshold = st.number_input("双高价格阈值", min_value=100.0, max_value=200.0, value=130.0, step=1.0)
        premium_threshold = st.number_input("双高转股溢价率阈值(%)", min_value=10.0, max_value=80.0, value=30.0, step=1.0)
        min_remaining_size = st.number_input("最小剩余规模(亿元)", min_value=0.0, max_value=100.0, value=0.0, step=1.0)
        mr_risk_free_rate_pct = 2.0
        mr_recovery_rate_pct = 40.0
        mr_step_count = 150
        mr_hist_vol_window = 90
        mr_volatility_source = "hv90"
        mr_manual_volatility = 30.0
        mr_compute_mode = "single"
        if selected_page in {"MR定价复现", "树路径可视化"}:
            st.markdown("### MR参数")
            mr_compute_mode = {
                "单券优先": "single",
                "全市场": "full",
            }[
                st.radio("计算模式", ["单券优先", "全市场"], index=0)
            ]
            mr_risk_free_rate_pct = st.number_input("无风险利率(%)", min_value=0.0, max_value=10.0, value=2.0, step=0.1)
            mr_recovery_rate_pct = st.number_input("Recovery Rate(%)", min_value=0.0, max_value=100.0, value=40.0, step=5.0)
            mr_step_count = st.slider("二叉树步数", min_value=25, max_value=300, value=150, step=5)
            mr_hist_vol_window = st.slider("HV窗口(日)", min_value=30, max_value=180, value=90, step=5)
            mr_volatility_source = {
                "HV90": "hv90",
                "指标IV": "iv",
                "手动波动率": "manual",
            }[
                st.selectbox("执行波动率口径", ["HV90", "指标IV", "手动波动率"], index=0)
            ]
            mr_manual_volatility = st.number_input(
                "手动波动率(%)",
                min_value=1.0,
                max_value=300.0,
                value=30.0,
                step=1.0,
                disabled=mr_volatility_source != "manual",
            )

    try:
        panel = load_panel(data_path)
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.stop()

    dates = available_dates(panel)
    if not dates:
        st.error("未在数据目录中读取到任何有效交易日。")
        st.stop()
    default_analysis_date = latest_complete_data_date(panel, target_date=dates[-1])
    if default_analysis_date is None:
        default_analysis_date = dates[-1]

    with st.sidebar:
        chosen_date = st.date_input("分析日期", value=default_analysis_date.date(), min_value=dates[0].date(), max_value=dates[-1].date())
        auto_jump_bond_floor = False
        bond_floor_price_basis = "全价"
        bond_floor_min_floor_value = 20.0
        bond_floor_min_cashflow_count = 1
        if selected_page == "债底分析":
            auto_jump_bond_floor = st.checkbox("债底页自动跳到最近有现金流覆盖的交易日", value=False)
            bond_floor_price_basis = st.radio("债底页价格口径", ["全价", "净价"], index=0)
            bond_floor_min_floor_value = st.number_input("债底页最小覆盖现金流现值", min_value=0.0, max_value=500.0, value=20.0, step=5.0)
            bond_floor_min_cashflow_count = int(st.number_input("债底页最少剩余现金流笔数", min_value=1, max_value=20, value=1, step=1))

    as_of_date = nearest_available_date(dates, pd.Timestamp(chosen_date))
    config = AnalysisConfig(
        exclude_double_high=exclude_double_high,
        price_threshold=price_threshold,
        premium_threshold=premium_threshold / 100,
        min_remaining_size_billion=min_remaining_size,
    )

    config_values = config_to_tuple(config)
    mr_pricing_values = (
        mr_risk_free_rate_pct / 100,
        mr_recovery_rate_pct / 100,
        mr_step_count,
        mr_hist_vol_window,
        mr_volatility_source,
        mr_manual_volatility,
    )
    as_of_key = as_of_date.strftime("%Y-%m-%d")
    bond_floor_jump_note = None
    if selected_page == "债底分析" and auto_jump_bond_floor:
        coverage_date = get_latest_bond_floor_coverage_date_cached(data_path, as_of_key, config_values)
        if coverage_date is not None and coverage_date != as_of_key:
            bond_floor_jump_note = f"债底页已自动跳转到最近有现金流覆盖的交易日: {coverage_date}"
            as_of_key = coverage_date
            as_of_date = pd.Timestamp(coverage_date)
    snapshot, week_ref_date, overview = get_snapshot_bundle_cached(data_path, as_of_key, config_values)

    st.caption(f"当前分析日期: {as_of_date.date()} | 周度参考日期: {week_ref_date.date() if week_ref_date is not None else '-'}")
    if default_analysis_date != dates[-1] and pd.Timestamp(chosen_date) == default_analysis_date:
        st.info(f"最新交易日 {dates[-1].date()} 的部分核心指标尚未到齐，默认分析日期已回退到最近数据齐全日 {default_analysis_date.date()}。")
    if bond_floor_jump_note is not None:
        st.info(bond_floor_jump_note)
    render_history_coverage(overview, snapshot, as_of_date)

    if selected_page == "市场概览":
        with st.spinner("加载市场概览..."):
            history = get_history_cached(data_path, config_values, HISTORY_CACHE_VERSION)
            summary_table = valuation_summary_table(history, as_of_date)
        render_market_page(snapshot, history, summary_table)
    elif selected_page == "周度复盘":
        review = build_weekly_review(snapshot)
        render_review_page(review, snapshot)
    elif selected_page == "估值分层":
        with st.spinner("加载估值分层..."):
            parity_bucket, price_bucket = bucket_snapshot(snapshot)
            valuation_histories = get_valuation_history_cached(data_path, config_values)
        render_valuation_page(snapshot, parity_bucket, price_bucket, valuation_histories)
    elif selected_page == "转股价事件":
        with st.spinner("加载转股价事件库..."):
            event_report = get_conversion_event_report_cached(data_path, as_of_key, config_values)
        render_conversion_event_page(event_report)
    elif selected_page == "债底分析":
        with st.spinner("加载债底分析..."):
            bond_floor_report = get_bond_floor_report_cached(data_path, as_of_key, config_values, BOND_FLOOR_CACHE_VERSION)
        render_bond_floor_page(
            bond_floor_report,
            price_basis=bond_floor_price_basis,
            min_floor_value=bond_floor_min_floor_value,
            min_cashflow_count=bond_floor_min_cashflow_count,
        )
    elif selected_page == "MR定价复现":
        if mr_compute_mode == "single":
            option_map = build_bond_option_map(snapshot)
            if not option_map:
                st.info("当前快照下没有可选转债。")
            else:
                selected_display = st.selectbox("选择转债后再计算", list(option_map.keys()), index=0, key="mr_single_bond_selector")
                selected_code = option_map[selected_display]
                with st.spinner("加载单券 MR 定价复现..."):
                    detail_report = get_mr_single_bond_detail_cached(data_path, as_of_key, config_values, mr_pricing_values, selected_code)
                render_mr_single_bond_fast_page(detail_report)
        else:
            with st.spinner("加载 MR 定价复现..."):
                mr_report = get_mr_pricing_report_cached(data_path, as_of_key, config_values, mr_pricing_values)
            render_mr_pricing_page(mr_report, (data_path, as_of_key, config_values, mr_pricing_values))
    elif selected_page == "树路径可视化":
        if mr_compute_mode == "single":
            option_map = build_bond_option_map(snapshot)
            if not option_map:
                st.info("当前快照下没有可选转债。")
            else:
                selected_display = st.selectbox("选择转债后再计算树路径", list(option_map.keys()), index=0, key="tree_single_bond_selector")
                selected_code = option_map[selected_display]
                with st.spinner("加载单券树路径可视化..."):
                    detail_report = get_mr_single_bond_detail_cached(data_path, as_of_key, config_values, mr_pricing_values, selected_code)
                render_tree_visualization_single_page(detail_report)
        else:
            with st.spinner("加载树路径可视化..."):
                mr_report = get_mr_pricing_report_cached(data_path, as_of_key, config_values, mr_pricing_values)
            render_tree_visualization_page(mr_report, (data_path, as_of_key, config_values, mr_pricing_values))
    elif selected_page == "财通截面":
        with st.spinner("加载财通截面..."):
            report = get_ct_cross_section_cached(data_path, as_of_key, config_values)
            history_report = get_ct_history_cached(data_path, config_values)
        render_ct_cross_section_page(report, history_report)
    elif selected_page == "时间序列":
        with st.spinner("加载时间序列..."):
            history = get_history_cached(data_path, config_values, HISTORY_CACHE_VERSION)
            report = get_ct_cross_section_cached(data_path, as_of_key, config_values)
            history_report = get_ct_history_cached(data_path, config_values)
            attachment_history = get_attachment_chart_cached(data_path, config_values)
        render_attachment_gallery_page(history, report, history_report, attachment_history)
    elif selected_page == "触发监控":
        trigger_report = get_trigger_report_cached(data_path, as_of_key, config_values)
        render_trigger_page(trigger_report)
    elif selected_page == "评级行业":
        report = get_ct_cross_section_cached(data_path, as_of_key, config_values)
        render_rating_industry_page(report)
    elif selected_page == "因子表现":
        with st.spinner("加载因子回测..."):
            factor_report = get_factor_report_cached(data_path, as_of_key, config_values)
        render_factor_page(factor_report)
    elif selected_page == "个券明细":
        detail = get_detail_cached(data_path, as_of_key, config_values)
        render_detail_page(detail)
    else:
        render_method_page(overview, config)


if __name__ == "__main__":
    main()