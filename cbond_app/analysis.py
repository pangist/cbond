"""分析计算层。

本模块在统一日频面板之上构建页面直接消费的各种统计结果，包括：

1. 指定交易日的截面快照和分组字段。
2. 市场历史聚合指标与估值分位。
3. 周度复盘、估值分层、转股价事件、债底分析、财通式截面监控和触发监控。
4. 因子回测、多空净值曲线以及不同阶段/状态的收益对比。

本层不直接读取页面参数，也不负责绘图；目标是将统一面板转换为稳定、可缓存、
可复用的报表结构。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import erf

import numpy as np
import pandas as pd

from .data import available_dates, load_accrued_interest, load_cash_flows, load_conversion_prices, load_std_discounts, load_suspension_flags


FACTOR_SPECS = {
    "价格因子": ("market_price", True),
    "转股溢价率": ("conversion_premium", True),
    "纯债溢价率": ("pure_bond_premium", True),
    "纯债YTM": ("yield_to_maturity", False),
    "双低因子": ("double_low_factor", True),
    "隐含波动率": ("iv", True),
}

RATING_ORDER = ["A及以下", "A+", "AA-", "AA", "AA+", "AAA-", "AAA", "未评级"]
PRICE_FINE_ORDER = ["100以下", "100-105", "105-110", "110-115", "115-120", "120-125", "125-130", "130-135", "135-140", "140-150", "150以上"]
PARITY_FINE_ORDER = ["90以下", "90-100", "100-110", "110-120", "120以上"]
SIZE_ORDER = ["不高于5亿", "5到20亿", "20亿以上"]
PRICE_IV_ORDER = ["低于90", "90-100", "100-110", "110-120", "120以上"]
MIN_HISTORY_BUCKET_SIZE = 5
MR_DEFAULT_RISK_FREE_RATE = 0.02
MR_DEFAULT_RECOVERY_RATE = 0.40
MR_DEFAULT_STEPS = 150
MR_HIST_VOL_WINDOW = 90
MR_TRADING_DAYS_PER_YEAR = 252


@dataclass(frozen=True)
class AnalysisConfig:
    """分析配置。

    Attributes:
        exclude_double_high: 是否剔除高价且高溢价的“双高”转债。
        price_threshold: 双高过滤中的价格阈值。
        premium_threshold: 双高过滤中的转股溢价率阈值，使用小数表示。
        min_remaining_size_billion: 最小剩余规模过滤阈值，单位亿元。
    """

    exclude_double_high: bool = True
    price_threshold: float = 130.0
    premium_threshold: float = 0.30
    min_remaining_size_billion: float = 0.0


def nearest_available_date(dates: list[pd.Timestamp], target: pd.Timestamp) -> pd.Timestamp:
    """将用户选择日期映射到最近一个不晚于目标日的交易日。"""
    target = pd.Timestamp(target).normalize()
    candidates = [date for date in dates if date <= target]
    if candidates:
        return candidates[-1]
    return dates[0]


def _credit_group(value: object) -> str:
    if pd.isna(value):
        return "未评级"
    text = str(value).upper()
    if text.startswith("AAA"):
        return "AAA"
    if text.startswith("AA+"):
        return "AA+"
    if text.startswith("AA"):
        return "AA"
    return "AA-及以下"


def _rating_bucket(value: object) -> str:
    if pd.isna(value):
        return "未评级"
    text = str(value).upper().strip()
    if text.startswith("AAA-"):
        return "AAA-"
    if text.startswith("AAA"):
        return "AAA"
    if text.startswith("AA+"):
        return "AA+"
    if text.startswith("AA-"):
        return "AA-"
    if text.startswith("AA"):
        return "AA"
    if text.startswith("A+"):
        return "A+"
    return "A及以下"


# ---------------------------------------------------------------------------
# 通用数值分桶工厂
# ---------------------------------------------------------------------------

from typing import Callable, Sequence


def _make_bucket(
    breakpoints: Sequence[float],
    labels: Sequence[str],
    na_label: str | None = None,
) -> Callable[[float], str]:
    """创建数值分桶函数。

    ``labels`` 长度应等于 ``len(breakpoints) + 1``：
    - ``labels[i]`` 对应 ``value < breakpoints[i]``；
    - ``labels[-1]`` 对应 ``value >= breakpoints[-1]``。
    NaN 返回 *na_label*（默认 ``labels[0]``）。
    """
    _na = na_label if na_label is not None else labels[0]

    def fn(value: float) -> str:
        if pd.isna(value):
            return _na
        for bp, label in zip(breakpoints, labels):
            if value < bp:
                return label
        return labels[-1]

    return fn


_price_group = _make_bucket(
    [115, 125, 150],
    ["115元以下", "115-125元", "125-150元", "150元以上"],
    na_label="未知",
)

_style_group = _make_bucket(
    [115, 130],
    ["低价", "中价", "高价"],
    na_label="未知",
)

_parity_group = _make_bucket(
    [80, 95, 110, 125],
    ["80元以下", "80-95元", "95-110元", "110-125元", "125元以上"],
    na_label="未知",
)


def _size_group(value: float) -> str:
    if pd.isna(value):
        return "不高于5亿"
    if value <= 5:
        return "不高于5亿"
    if value <= 20:
        return "5到20亿"
    return "20亿以上"


_price_fine_group = _make_bucket(
    [100, 105, 110, 115, 120, 125, 130, 135, 140, 150],
    ["100以下", "100-105", "105-110", "110-115", "115-120",
     "120-125", "125-130", "130-135", "135-140", "140-150", "150以上"],
)

_parity_fine_group = _make_bucket(
    [90, 100, 110, 120],
    ["90以下", "90-100", "100-110", "110-120", "120以上"],
)

_price_iv_group = _make_bucket(
    [90, 100, 110, 120],
    ["低于90", "90-100", "100-110", "110-120", "120以上"],
)


def _apply_min_group_size(
    values: pd.DataFrame | pd.Series,
    counts: pd.DataFrame | pd.Series,
    min_size: int = MIN_HISTORY_BUCKET_SIZE,
) -> pd.DataFrame | pd.Series:
    """将样本数不足的分组历史值置空，避免稀疏样本制造尖刺。"""
    if isinstance(values, pd.Series):
        aligned_counts = counts.reindex(values.index)
        return values.where(aligned_counts >= min_size)

    aligned_counts = counts.reindex(index=values.index, columns=values.columns)
    return values.where(aligned_counts >= min_size)


def _format_trigger_progress(days: float | int | None) -> str:
    if pd.isna(days):
        return "0/30"
    return f"{int(days)}/30"


def _norm_cdf(values: pd.Series | np.ndarray) -> np.ndarray:
    """标准正态分布累积分布函数。"""
    array = np.asarray(values, dtype=float)
    flat = array.reshape(-1)
    result = np.array(
        [0.5 * (1 + erf(value / np.sqrt(2))) if np.isfinite(value) else np.nan for value in flat],
        dtype=float,
    )
    return result.reshape(array.shape)


def _black_scholes_call_value(
    spot: pd.Series,
    strike: pd.Series,
    time_to_maturity: pd.Series,
    risk_free_rate: float,
    volatility: pd.Series,
) -> pd.Series:
    """计算欧式看涨期权价格，作为股性价值代理。"""
    spot_array = np.asarray(spot, dtype=float)
    strike_array = np.asarray(strike, dtype=float)
    maturity_array = np.asarray(time_to_maturity, dtype=float)
    volatility_array = np.asarray(volatility, dtype=float)

    result = np.full_like(spot_array, np.nan, dtype=float)
    valid = (
        np.isfinite(spot_array)
        & np.isfinite(strike_array)
        & np.isfinite(maturity_array)
        & np.isfinite(volatility_array)
        & (spot_array > 0)
        & (strike_array > 0)
        & (maturity_array > 0)
        & (volatility_array > 0)
    )
    if valid.any():
        sqrt_t = np.sqrt(maturity_array[valid])
        sigma_sqrt_t = volatility_array[valid] * sqrt_t
        d1 = (
            np.log(spot_array[valid] / strike_array[valid])
            + (risk_free_rate + 0.5 * np.square(volatility_array[valid])) * maturity_array[valid]
        ) / sigma_sqrt_t
        d2 = d1 - sigma_sqrt_t
        result[valid] = (
            spot_array[valid] * _norm_cdf(d1)
            - strike_array[valid] * np.exp(-risk_free_rate * maturity_array[valid]) * _norm_cdf(d2)
        )

    intrinsic_mask = (
        np.isfinite(spot_array)
        & np.isfinite(strike_array)
        & np.isfinite(maturity_array)
        & (spot_array > 0)
        & (strike_array > 0)
        & (maturity_array >= 0)
        & (~valid)
    )
    if intrinsic_mask.any():
        result[intrinsic_mask] = np.maximum(
            spot_array[intrinsic_mask] - strike_array[intrinsic_mask] * np.exp(-risk_free_rate * maturity_array[intrinsic_mask]),
            0,
        )

    return pd.Series(result, index=spot.index)


def _apply_common_filters(frame: pd.DataFrame, config: AnalysisConfig) -> pd.DataFrame:
    """应用全局样本过滤条件。

    所有页面的样本口径都尽量复用这一层，避免不同页签出现“同名指标不同样本”
    的隐性偏差。
    """
    result = frame.copy()
    result = result[result["market_price"].notna()]
    result = result[(result["listed_date"].isna()) | (result["listed_date"] <= result["date"])]
    result = result[(result["de_listed_date"].isna()) | (result["de_listed_date"] >= result["date"])]
    if config.min_remaining_size_billion > 0:
        result = result[result["remaining_size_billion"].fillna(0) >= config.min_remaining_size_billion]
    if config.exclude_double_high:
        result = result[
            ~(
                result["market_price"].ge(config.price_threshold)
                & result["conversion_premium"].ge(config.premium_threshold)
            )
        ]
    return result


def _attach_snapshot_fields(snapshot: pd.DataFrame) -> pd.DataFrame:
    """为截面快照补充页面展示所需的分类标签和百分比字段。"""
    result = snapshot.copy()
    result["credit_group"] = result["latest_credit"].map(_credit_group)
    result["rating_bucket"] = result["latest_credit"].map(_rating_bucket)
    result["price_group"] = result["market_price"].map(_price_group)
    result["price_fine_group"] = result["market_price"].map(_price_fine_group)
    result["style_group"] = result["market_price"].map(_style_group)
    result["parity_group"] = result["conversion_value"].map(_parity_group)
    result["parity_fine_group"] = result["conversion_value"].map(_parity_fine_group)
    result["size_group"] = result["remaining_size_billion"].map(_size_group)
    result["conversion_premium_pct"] = result["conversion_premium"] * 100
    result["pure_bond_premium_pct"] = result["pure_bond_premium"] * 100
    result["yield_to_maturity_pct"] = result["yield_to_maturity"] * 100
    result["iv_pct"] = result["iv"] * 100
    result["turnover_rate_pct"] = result["turnover_rate"] * 100
    if "week_return" in result.columns:
        result["week_return_pct"] = result["week_return"] * 100
    else:
        result["week_return_pct"] = np.nan

    call_status = result["call_status"] if "call_status" in result.columns else pd.Series(index=result.index, dtype="float64")
    if_call = result["if_call"] if "if_call" in result.columns else pd.Series(index=result.index, dtype="bool")
    result["call_risk"] = call_status.fillna(0).gt(0) | if_call.fillna(False)
    return result


def prepare_snapshot(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    config: AnalysisConfig,
) -> tuple[pd.DataFrame, pd.Timestamp | None]:
    """构建指定交易日的截面快照。

    该函数是大多数页面的上游入口。它会处理停牌剔除、周/月参考日比较、
    周成交额近似统计、统一过滤口径和排序逻辑。

    Parameters
    ----------
    panel
        统一日频分析面板。
    data_path
        当前数据目录，用于读取停牌标记等辅助信息。
    as_of_date
        目标分析交易日。
    config
        样本过滤与分析配置。

    Returns
    -------
    tuple[pandas.DataFrame, pandas.Timestamp | None]
        第一个元素为分析日截面快照，第二个元素为周度参考交易日。
    """
    frame = panel[panel["date"] == pd.Timestamp(as_of_date)].copy()
    suspension = load_suspension_flags(data_path)
    if pd.Timestamp(as_of_date) in suspension.index:
        row = suspension.loc[pd.Timestamp(as_of_date)]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[-1]
        frame["is_suspended"] = frame["order_book_id"].map(row.to_dict()).fillna(False)
        frame = frame[~frame["is_suspended"]]

    date_list = available_dates(panel)
    idx = date_list.index(pd.Timestamp(as_of_date))
    week_ref = date_list[max(idx - 5, 0)] if idx > 0 else None
    month_ref = date_list[max(idx - 20, 0)] if idx > 0 else None
    if week_ref is not None:
        previous = panel.loc[panel["date"] == week_ref, ["order_book_id", "market_price"]].rename(columns={"market_price": "week_ref_price"})
        previous_parity = panel.loc[panel["date"] == week_ref, ["order_book_id", "conversion_value", "conversion_premium"]].rename(
            columns={"conversion_value": "week_ref_parity", "conversion_premium": "week_ref_premium"}
        )
        frame = frame.merge(previous, on="order_book_id", how="left")
        frame = frame.merge(previous_parity, on="order_book_id", how="left")
        frame["week_return"] = frame["market_price"] / frame["week_ref_price"] - 1
        frame["week_parity_return"] = frame["conversion_value"] / frame["week_ref_parity"] - 1
        frame["week_premium_change"] = frame["conversion_premium"] - frame["week_ref_premium"]
    else:
        frame["week_return"] = np.nan
        frame["week_parity_return"] = np.nan
        frame["week_premium_change"] = np.nan

    if month_ref is not None:
        previous_month = panel.loc[panel["date"] == month_ref, ["order_book_id", "market_price", "conversion_value", "conversion_premium"]].rename(
            columns={
                "market_price": "month_ref_price",
                "conversion_value": "month_ref_parity",
                "conversion_premium": "month_ref_premium",
            }
        )
        frame = frame.merge(previous_month, on="order_book_id", how="left")
        frame["month_return"] = frame["market_price"] / frame["month_ref_price"] - 1
        frame["month_parity_return"] = frame["conversion_value"] / frame["month_ref_parity"] - 1
        frame["month_premium_change"] = frame["conversion_premium"] - frame["month_ref_premium"]
    else:
        frame["month_return"] = np.nan
        frame["month_parity_return"] = np.nan
        frame["month_premium_change"] = np.nan

    if week_ref is not None:
        turnover_source = panel[(panel["date"] > week_ref) & (panel["date"] <= pd.Timestamp(as_of_date))]
    else:
        turnover_source = panel[panel["date"] == pd.Timestamp(as_of_date)]
    week_turnover = turnover_source.groupby("order_book_id", as_index=False)["estimated_turnover_billion"].sum().rename(columns={"estimated_turnover_billion": "week_turnover_billion"})
    frame = frame.merge(week_turnover, on="order_book_id", how="left")

    frame = _apply_common_filters(frame, config)
    frame = _attach_snapshot_fields(frame)
    frame = frame.sort_values(["call_risk", "conversion_premium_pct", "market_price"], ascending=[False, True, True])
    return frame.reset_index(drop=True), week_ref


def _weighted_return(group: pd.DataFrame, value_column: str = "daily_return") -> float:
    valid = group[[value_column, "remaining_size"]].dropna()
    if valid.empty or valid["remaining_size"].sum() == 0:
        return np.nan
    return np.average(valid[value_column], weights=valid["remaining_size"])


def aggregate_daily_metrics(panel: pd.DataFrame, config: AnalysisConfig) -> pd.DataFrame:
    """将个券日频面板聚合为市场级历史时间序列。

    Parameters
    ----------
    panel
        统一日频分析面板。
    config
        样本过滤与分析配置。

    Returns
    -------
    pandas.DataFrame
        以交易日为索引粒度的历史聚合结果，包含价格、平价、估值、规模、
        成交额与指数序列。

        当前核心字段包括：
        - bond_count
        - avg_price / median_price
        - avg_parity / median_parity
        - avg_premium / avg_pure_bond_premium / avg_ytm / avg_double_low
        - total_remaining_size_billion / estimated_turnover_billion
        - equal_weight_return / weighted_return / equal_weight_index / weighted_index
    """
    frame = _apply_common_filters(panel, config)
    grouped = frame.groupby("date", as_index=False)
    history = grouped.agg(
        bond_count=("order_book_id", "nunique"),
        avg_price=("market_price", "mean"),
        median_price=("market_price", "median"),
        avg_parity=("conversion_value", "mean"),
        median_parity=("conversion_value", "median"),
        avg_premium=("conversion_premium", "mean"),
        avg_pure_bond_premium=("pure_bond_premium", "mean"),
        avg_ytm=("yield_to_maturity", "mean"),
        avg_double_low=("double_low_factor", "mean"),
        total_remaining_size_billion=("remaining_size_billion", "sum"),
        estimated_turnover_billion=("estimated_turnover_billion", "sum"),
        equal_weight_return=("daily_return", "mean"),
    )
    weighted = frame.groupby("date").apply(_weighted_return).rename("weighted_return")
    history = history.merge(weighted.reset_index(), on="date", how="left")
    history = history.sort_values("date").reset_index(drop=True)
    history["equal_weight_index"] = (1 + history["equal_weight_return"].fillna(0)).cumprod() * 100
    history["weighted_index"] = (1 + history["weighted_return"].fillna(0)).cumprod() * 100
    history["avg_premium_pct"] = history["avg_premium"] * 100
    history["avg_pure_bond_premium_pct"] = history["avg_pure_bond_premium"] * 100
    history["avg_ytm_pct"] = history["avg_ytm"] * 100
    return history


def valuation_summary_table(history: pd.DataFrame, as_of_date: pd.Timestamp) -> pd.DataFrame:
    """生成估值快照表。

    输出字段面向页面展示，包含当前值、短期参考值、全历史均值和全历史分位。

    Parameters
    ----------
    history
        市场级历史聚合结果。
    as_of_date
        当前分析交易日。

    Returns
    -------
    pandas.DataFrame
        页面展示用估值快照表。
    """
    history = history.sort_values("date").reset_index(drop=True)
    row = history.loc[history["date"] == pd.Timestamp(as_of_date)].iloc[0]
    current_idx = int(history.index[history["date"] == pd.Timestamp(as_of_date)][0])
    row_5 = history.iloc[max(current_idx - 5, 0)]
    row_10 = history.iloc[max(current_idx - 10, 0)]
    sample_mean = history.mean(numeric_only=True)
    percentile = history[["avg_price", "median_price", "avg_parity", "avg_premium_pct", "avg_ytm_pct"]].rank(pct=True)
    current_pct = percentile.loc[current_idx]

    result = pd.DataFrame(
        {
            "指标": ["均价", "中位数价格", "平价均值", "转股溢价率", "纯债YTM"],
            "当前": [row["avg_price"], row["median_price"], row["avg_parity"], row["avg_premium_pct"], row["avg_ytm_pct"]],
            "5个交易日前": [row_5["avg_price"], row_5["median_price"], row_5["avg_parity"], row_5["avg_premium_pct"], row_5["avg_ytm_pct"]],
            "10个交易日前": [row_10["avg_price"], row_10["median_price"], row_10["avg_parity"], row_10["avg_premium_pct"], row_10["avg_ytm_pct"]],
            "全历史均值": [sample_mean["avg_price"], sample_mean["median_price"], sample_mean["avg_parity"], sample_mean["avg_premium_pct"], sample_mean["avg_ytm_pct"]],
            "全历史分位": [current_pct["avg_price"], current_pct["median_price"], current_pct["avg_parity"], current_pct["avg_premium_pct"], current_pct["avg_ytm_pct"]],
        }
    )
    for column in ["当前", "5个交易日前", "10个交易日前", "全历史均值"]:
        result[column] = result[column].round(2)
    result["全历史分位"] = result["全历史分位"].round(3)
    return result


def _group_review(frame: pd.DataFrame, column: str, label: str) -> pd.DataFrame:
    result = (
        frame.groupby(column, dropna=False)
        .agg(周度收益=("week_return", "mean"), 样本数=("order_book_id", "nunique"), 平均价格=("market_price", "mean"), 平均转股溢价率=("conversion_premium_pct", "mean"))
        .reset_index()
        .rename(columns={column: label})
        .sort_values("周度收益", ascending=False)
    )
    result["周度收益"] = (result["周度收益"] * 100).round(2)
    result["平均价格"] = result["平均价格"].round(2)
    result["平均转股溢价率"] = result["平均转股溢价率"].round(2)
    return result


def build_weekly_review(snapshot: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """生成周度复盘页面的行业、评级和风格汇总表。"""
    return {
        "industry": _group_review(snapshot, "industry_name", "行业").head(12),
        "rating": _group_review(snapshot, "credit_group", "评级").head(8),
        "style": _group_review(snapshot, "style_group", "风格").head(8),
    }


def bucket_snapshot(snapshot: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """按平价和价格分桶，生成估值分层页面所需统计表。"""
    parity_bucket = (
        snapshot.groupby("parity_group", dropna=False)
        .agg(
            样本数=("order_book_id", "nunique"),
            平均价格=("market_price", "mean"),
            平均平价=("conversion_value", "mean"),
            平均转股溢价率=("conversion_premium_pct", "mean"),
            平均双低=("double_low_factor", "mean"),
        )
        .reset_index()
        .rename(columns={"parity_group": "平价分组", "样本数": "样本数", "平均价格": "平均价格", "平均平价": "平均平价", "平均转股溢价率": "平均转股溢价率(%)", "平均双低": "平均双低"})
    )
    parity_bucket = _sort_with_categories(parity_bucket, "平价分组", ["80元以下", "80-95元", "95-110元", "110-125元", "125元以上", "未知"])

    price_bucket = (
        snapshot.groupby("price_group", dropna=False)
        .agg(
            样本数=("order_book_id", "nunique"),
            平均转股溢价率=("conversion_premium_pct", "mean"),
            平均纯债溢价率=("pure_bond_premium_pct", "mean"),
            平均纯债YTM=("yield_to_maturity_pct", "mean"),
        )
        .reset_index()
        .rename(columns={"price_group": "价格分组", "平均转股溢价率": "平均转股溢价率(%)", "平均纯债溢价率": "平均纯债溢价率(%)", "平均纯债YTM": "平均纯债YTM(%)"})
    )
    price_bucket = _sort_with_categories(price_bucket, "价格分组", ["115元以下", "115-125元", "125-150元", "150元以上", "未知"])

    return parity_bucket.round(2), price_bucket.round(2)


def _format_parity_history_columns(history: pd.DataFrame) -> pd.DataFrame:
    """统一平价分组历史宽表列顺序，并标记低平价右轴列名。"""
    history = history.rename(columns={"80元以下": "80元以下（右轴）"})
    columns = ["80-95元", "95-110元", "110-125元", "125元以上", "80元以下（右轴）"]
    return history.reindex(columns=columns).dropna(how="all")


def build_valuation_history_bundle(panel: pd.DataFrame, config: AnalysisConfig) -> dict[str, pd.DataFrame]:
    """生成估值分层页所需的全部平价分组历史时序。

    Parameters
    ----------
    panel
        统一日频分析面板。
    config
        样本过滤与分析配置。

    Returns
    -------
    dict[str, pandas.DataFrame]
        包含转股溢价率、纯债溢价率、纯债YTM和分组券数的历史宽表。

        输出宽表的列统一按平价分组排序，且会将 80 元以下区间重命名为
        “80元以下（右轴）”，供页面直接用双轴方式展示。
    """
    frame = _apply_common_filters(panel, config).copy()
    frame["parity_group"] = frame["conversion_value"].map(_parity_group)
    frame["conversion_premium_pct"] = frame["conversion_premium"] * 100
    frame["pure_bond_premium_pct"] = frame["pure_bond_premium"] * 100
    frame["yield_to_maturity_pct"] = frame["yield_to_maturity"] * 100

    conversion_premium_history = _format_parity_history_columns(
        frame.groupby(["date", "parity_group"])["conversion_premium_pct"].mean().unstack().sort_index()
    )
    pure_bond_premium_history = _format_parity_history_columns(
        frame.groupby(["date", "parity_group"])["pure_bond_premium_pct"].mean().unstack().sort_index()
    )
    ytm_history = _format_parity_history_columns(
        frame.groupby(["date", "parity_group"])["yield_to_maturity_pct"].mean().unstack().sort_index()
    )
    bond_count_history = _format_parity_history_columns(
        frame.groupby(["date", "parity_group"])["order_book_id"].nunique().unstack().sort_index()
    )

    return {
        "conversion_premium": conversion_premium_history,
        "pure_bond_premium": pure_bond_premium_history,
        "ytm": ytm_history,
        "bond_count": bond_count_history,
    }


def build_parity_premium_history(panel: pd.DataFrame, config: AnalysisConfig) -> pd.DataFrame:
    """生成各平价区间平均转股溢价率的历史时序。"""
    return build_valuation_history_bundle(panel, config)["conversion_premium"]


def _assign_quintile(series: pd.Series, ascending: bool) -> pd.Series:
    if series.nunique() < 5:
        return pd.Series(index=series.index, dtype="float64")
    score = series if ascending else -series
    ranks = score.rank(method="first", ascending=True)
    return pd.qcut(ranks, 5, labels=["Q1", "Q2", "Q3", "Q4", "Q5"])


def _compute_factor_panel(panel: pd.DataFrame, config: AnalysisConfig) -> pd.DataFrame:
    frame = _apply_common_filters(panel, config)
    frame = frame[(frame["fwd_return"].notna()) & (frame["conversion_premium"].notna())]
    frame = _attach_snapshot_fields(frame)
    return frame


def _window_return(series: pd.Series) -> float:
    valid = series.dropna()
    if valid.empty:
        return np.nan
    return (1 + valid).prod() - 1


def _build_factor_curves(frame: pd.DataFrame, as_of_date: pd.Timestamp) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """构建因子回测的核心结果。

    对每个因子按日做五分位分组，生成多头、多空和基准净值曲线，并进一步输出
    当月、年内和样本期收益，以及按月份和市场状态拆分的表现对比。
    """
    summary_rows = []
    curves: dict[str, pd.DataFrame] = {}
    stage_tables: dict[str, pd.DataFrame] = {}
    regime_tables: dict[str, pd.DataFrame] = {}

    usable = frame[frame["date"] < pd.Timestamp(as_of_date)].copy()
    if usable.empty:
        return pd.DataFrame(), curves, stage_tables, regime_tables

    benchmark_by_date = usable.groupby("date")["fwd_return"].mean().rename("benchmark_return")
    regime_base = benchmark_by_date.to_frame().reset_index().sort_values("date")
    regime_base["rolling_10d_return"] = regime_base["benchmark_return"].rolling(10, min_periods=5).sum()
    regime_base["rolling_10d_vol"] = regime_base["benchmark_return"].rolling(10, min_periods=5).std()
    return_cut = regime_base["rolling_10d_return"].quantile([0.33, 0.67]).tolist()
    vol_cut = regime_base["rolling_10d_vol"].median()
    regime_base["趋势"] = np.select(
        [regime_base["rolling_10d_return"] <= return_cut[0], regime_base["rolling_10d_return"] >= return_cut[1]],
        ["下行", "上行"],
        default="横盘",
    )
    regime_base["波动"] = np.where(regime_base["rolling_10d_vol"] >= vol_cut, "震荡", "稳定")
    regime_base["市场状态"] = regime_base["趋势"] + "-" + regime_base["波动"]

    current_month = pd.Timestamp(as_of_date).to_period("M")
    current_year = pd.Timestamp(as_of_date).year

    for factor_name, (column, ascending) in FACTOR_SPECS.items():
        factor_frame = usable[["date", "order_book_id", column, "fwd_return"]].dropna().copy()
        if factor_frame.empty:
            continue
        factor_frame["bucket"] = factor_frame.groupby("date")[column].transform(lambda s: _assign_quintile(s, ascending))
        factor_frame = factor_frame.dropna(subset=["bucket"])
        if factor_frame.empty:
            continue

        daily = factor_frame.groupby(["date", "bucket"])["fwd_return"].mean().unstack()
        for bucket in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
            if bucket not in daily.columns:
                daily[bucket] = np.nan
        daily = daily.sort_index()
        daily["benchmark"] = benchmark_by_date
        daily["long_leg_return"] = daily["Q1"]
        daily["long_short_return"] = daily["Q1"] - daily["Q5"]
        daily = daily.reset_index()

        curves[factor_name] = pd.DataFrame(
            {
                "date": daily["date"],
                "long_leg": (1 + daily["long_leg_return"].fillna(0)).cumprod(),
                "benchmark": (1 + daily["benchmark"].fillna(0)).cumprod(),
                "long_short": (1 + daily["long_short_return"].fillna(0)).cumprod(),
            }
        )

        month_mask = daily["date"].dt.to_period("M") == current_month
        year_mask = daily["date"].dt.year == current_year
        summary_rows.append(
            {
                "因子": factor_name,
                "当月多头收益": _window_return(daily.loc[month_mask, "long_leg_return"]),
                "当月多头超额": _window_return(daily.loc[month_mask, "long_leg_return"] - daily.loc[month_mask, "benchmark"]),
                "当月多空收益": _window_return(daily.loc[month_mask, "long_short_return"]),
                "年内多头收益": _window_return(daily.loc[year_mask, "long_leg_return"]),
                "年内多头超额": _window_return(daily.loc[year_mask, "long_leg_return"] - daily.loc[year_mask, "benchmark"]),
                "年内多空收益": _window_return(daily.loc[year_mask, "long_short_return"]),
                "样本期多头收益": _window_return(daily["long_leg_return"]),
                "样本期多头超额": _window_return(daily["long_leg_return"] - daily["benchmark"]),
                "样本期多空收益": _window_return(daily["long_short_return"]),
            }
        )

        stage_source = daily.merge(regime_base[["date", "市场状态"]], on="date", how="left")
        stage_source["月份"] = stage_source["date"].dt.to_period("M").astype(str)
        stages = []
        full_row = {"阶段": "全样本"}
        for bucket in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
            full_row[bucket] = _window_return(daily[bucket])
        stages.append(full_row)
        for month, group in daily.groupby(daily["date"].dt.to_period("M")):
            row = {"阶段": str(month)}
            for bucket in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
                row[bucket] = _window_return(group[bucket])
            stages.append(row)
        stage_tables[factor_name] = pd.DataFrame(stages)

        regimes = []
        for regime, group in stage_source.dropna(subset=["市场状态"]).groupby("市场状态"):
            row = {"市场状态": regime}
            for bucket in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
                row[bucket] = _window_return(group[bucket])
            regimes.append(row)
        regime_tables[factor_name] = pd.DataFrame(regimes).sort_values("市场状态")

    return pd.DataFrame(summary_rows), curves, stage_tables, regime_tables


def build_factor_report(panel: pd.DataFrame, history: pd.DataFrame, as_of_date: pd.Timestamp, config: AnalysisConfig) -> dict[str, object]:
    """汇总因子页全部数据结果。

    Parameters
    ----------
    panel
        统一日频分析面板。
    history
        市场级历史聚合结果。
    as_of_date
        当前分析交易日。
    config
        样本过滤与分析配置。

    Returns
    -------
    dict[str, object]
        包含因子汇总表、净值曲线、分阶段表、分状态表和历史聚合数据的字典。
    """
    factor_panel = _compute_factor_panel(panel, config)
    summary, curves, stage_tables, regime_tables = _build_factor_curves(factor_panel, as_of_date)
    return {
        "summary": summary,
        "curves": curves,
        "stage_tables": stage_tables,
        "regime_tables": regime_tables,
        "history": history,
    }


def format_factor_summary(summary: pd.DataFrame) -> pd.DataFrame:
    """将因子汇总表转换为页面展示格式。"""
    if summary.empty:
        return summary
    formatted = summary.copy()
    for column in formatted.columns[1:]:
        formatted[column] = (formatted[column] * 100).round(2)
    return formatted.sort_values("当月多空收益", ascending=False)


def build_stage_table(stage_tables: dict[str, pd.DataFrame], factor_name: str) -> pd.DataFrame:
    """提取指定因子的分阶段收益表。

    Parameters
    ----------
    stage_tables
        由因子回测模块输出的分阶段表字典。
    factor_name
        当前选中的因子名称。

    Returns
    -------
    pandas.DataFrame
        指定因子的分阶段收益表，收益列已转为百分比。
    """
    table = stage_tables.get(factor_name, pd.DataFrame()).copy()
    for column in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
        if column in table.columns:
            table[column] = (table[column] * 100).round(2)
    return table


def build_regime_table(regime_tables: dict[str, pd.DataFrame], factor_name: str) -> pd.DataFrame:
    """提取指定因子的分市场状态收益表。

    Parameters
    ----------
    regime_tables
        由因子回测模块输出的分状态表字典。
    factor_name
        当前选中的因子名称。

    Returns
    -------
    pandas.DataFrame
        指定因子的分市场状态收益表，收益列已转为百分比。
    """
    table = regime_tables.get(factor_name, pd.DataFrame()).copy()
    for column in ["Q1", "Q2", "Q3", "Q4", "Q5"]:
        if column in table.columns:
            table[column] = (table[column] * 100).round(2)
    return table


def build_detail_table(snapshot: pd.DataFrame) -> pd.DataFrame:
    """生成个券明细页表格。

    Parameters
    ----------
    snapshot
        当前分析日截面快照。

    Returns
    -------
    pandas.DataFrame
        面向页面展示的个券明细表，字段名已转换为中文。
    """
    columns = [
        "symbol",
        "bond_full_name",
        "industry_name",
        "credit_group",
        "market_price",
        "conversion_value",
        "conversion_premium_pct",
        "pure_bond_value",
        "pure_bond_premium_pct",
        "yield_to_maturity_pct",
        "double_low_factor",
        "remaining_size_billion",
        "turnover_rate_pct",
        "week_return_pct",
        "call_risk",
    ]
    detail = snapshot[columns].copy()
    detail = detail.rename(
        columns={
            "symbol": "简称",
            "bond_full_name": "全称",
            "industry_name": "行业",
            "credit_group": "评级组",
            "market_price": "价格",
            "conversion_value": "平价",
            "conversion_premium_pct": "转股溢价率(%)",
            "pure_bond_value": "纯债价值",
            "pure_bond_premium_pct": "纯债溢价率(%)",
            "yield_to_maturity_pct": "纯债YTM(%)",
            "double_low_factor": "双低",
            "remaining_size_billion": "剩余规模(亿元)",
            "turnover_rate_pct": "换手率(%)",
            "week_return_pct": "周度收益(%)",
            "call_risk": "赎回风险",
        }
    )
    return detail.round(2)


def _sort_with_categories(frame: pd.DataFrame, column: str, categories: list[str]) -> pd.DataFrame:
    result = frame.copy()
    result[column] = pd.Categorical(result[column], categories=categories, ordered=True)
    return result.sort_values(column).reset_index(drop=True)


def build_ct_cross_section(snapshot: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """生成财通式截面监控所需的一整套表格。

    Parameters
    ----------
    snapshot
        当前分析日截面快照。

    Returns
    -------
    dict[str, pandas.DataFrame]
        包含价格分布、平价分布、评级统计、行业统计和个券收盘汇总等多张表的字典。
    """
    data = snapshot.copy()

    price_distribution = (
        data.groupby("price_fine_group", dropna=False)
        .agg(数量=("order_book_id", "nunique"))
        .reset_index()
        .rename(columns={"price_fine_group": "价格区间"})
    )
    price_distribution["占比"] = price_distribution["数量"] / max(int(data["order_book_id"].nunique()), 1)
    price_distribution = _sort_with_categories(price_distribution, "价格区间", PRICE_FINE_ORDER)
    price_distribution["占比"] = (price_distribution["占比"] * 100).round(2)

    price_summary = pd.DataFrame(
        {
            "指标": ["价格中位数", "在市个数", "均价", "平均转股溢价率", "偏股平价(>85)平均溢价率"],
            "数值": [
                data["market_price"].median(),
                data["order_book_id"].nunique(),
                data["market_price"].mean(),
                data["conversion_premium_pct"].mean(),
                data.loc[data["conversion_value"] > 85, "conversion_premium_pct"].mean(),
            ],
        }
    ).round(2)

    parity_distribution = (
        data.groupby("parity_fine_group", dropna=False)
        .agg(数量=("order_book_id", "nunique"))
        .reset_index()
        .rename(columns={"parity_fine_group": "平价区间"})
    )
    parity_distribution["占比"] = parity_distribution["数量"] / max(int(data["order_book_id"].nunique()), 1)
    parity_distribution = _sort_with_categories(parity_distribution, "平价区间", PARITY_FINE_ORDER)
    parity_distribution["占比"] = (parity_distribution["占比"] * 100).round(2)

    premium_by_parity = (
        pd.concat(
            [
                pd.DataFrame(
                    {
                        "分类": ["偏股平价(>85)"],
                        "平均转股溢价率(%)": [data.loc[data["conversion_value"] > 85, "conversion_premium_pct"].mean()],
                    }
                ),
                data.groupby("parity_fine_group", dropna=False)["conversion_premium_pct"].mean().reset_index().rename(columns={"parity_fine_group": "分类", "conversion_premium_pct": "平均转股溢价率(%)"}),
            ],
            ignore_index=True,
        )
    )
    premium_by_balance = (
        data.groupby("size_group", dropna=False)["conversion_premium_pct"].mean().reset_index().rename(columns={"size_group": "余额分类", "conversion_premium_pct": "平均转股溢价率(%)"})
    )
    premium_by_balance = _sort_with_categories(premium_by_balance, "余额分类", SIZE_ORDER)

    premium_by_rating = (
        data.groupby("rating_bucket", dropna=False)["conversion_premium_pct"].mean().reset_index().rename(columns={"rating_bucket": "评级分类", "conversion_premium_pct": "平均转股溢价率(%)"})
    )
    premium_by_rating = _sort_with_categories(premium_by_rating, "评级分类", RATING_ORDER)

    turnover_by_rating = (
        data.groupby("rating_bucket", dropna=False)["week_turnover_billion"].sum().reset_index().rename(columns={"rating_bucket": "评级分类", "week_turnover_billion": "周成交额(亿元)"})
    )
    turnover_by_rating = _sort_with_categories(turnover_by_rating, "评级分类", RATING_ORDER)
    turnover_by_size = (
        data.groupby("size_group", dropna=False)["week_turnover_billion"].sum().reset_index().rename(columns={"size_group": "余额分类", "week_turnover_billion": "周成交额(亿元)"})
    )
    turnover_by_size = _sort_with_categories(turnover_by_size, "余额分类", SIZE_ORDER)

    ytm_observation = pd.DataFrame(
        {
            "指标": ["70元以下平均YTM(%)", "90-100元平均YTM(%)", "100-115元平均YTM(%)", "YTM>0只数", "YTM>3%只数", "3%-5%只数", "YTM中位数(%)"],
            "数值": [
                data.loc[data["market_price"] < 70, "yield_to_maturity_pct"].mean(),
                data.loc[(data["market_price"] >= 90) & (data["market_price"] < 100), "yield_to_maturity_pct"].mean(),
                data.loc[(data["market_price"] >= 100) & (data["market_price"] < 115), "yield_to_maturity_pct"].mean(),
                int((data["yield_to_maturity_pct"] > 0).sum()),
                int((data["yield_to_maturity_pct"] > 3).sum()),
                int(((data["yield_to_maturity_pct"] > 3) & (data["yield_to_maturity_pct"] < 5)).sum()),
                data["yield_to_maturity_pct"].median(),
            ],
        }
    ).round(2)

    iv_by_parity = (
        pd.concat(
            [
                pd.DataFrame({"分类": ["全样本中位数"], "隐含波动率(%)": [data["iv_pct"].median()]}),
                data.groupby("parity_fine_group", dropna=False)["iv_pct"].median().reset_index().rename(columns={"parity_fine_group": "分类", "iv_pct": "隐含波动率(%)"}),
            ],
            ignore_index=True,
        )
    ).round(2)

    rating_distribution = (
        data.groupby("rating_bucket", dropna=False)
        .agg(数量=("order_book_id", "nunique"), 平均转股溢价率=("conversion_premium_pct", "mean"))
        .reset_index()
        .rename(columns={"rating_bucket": "评级分类", "平均转股溢价率": "平均转股溢价率(%)"})
    )
    rating_distribution = _sort_with_categories(rating_distribution, "评级分类", RATING_ORDER).round(2)

    rating_price = (
        data.groupby("rating_bucket", dropna=False)["market_price"].mean().reset_index().rename(columns={"rating_bucket": "评级分类", "market_price": "平均价格"})
    )
    rating_price = _sort_with_categories(rating_price, "评级分类", RATING_ORDER).round(2)

    industry_premium = (
        data.loc[data["conversion_value"] > 85]
        .groupby("industry_name", dropna=False)
        .agg(当前偏股溢价率=("conversion_premium_pct", "mean"), 周变化=("week_premium_change", "mean"), 近20日变化=("month_premium_change", "mean"), 样本数=("order_book_id", "nunique"))
        .reset_index()
        .rename(columns={"industry_name": "行业"})
    )
    industry_premium[["周变化", "近20日变化"]] = industry_premium[["周变化", "近20日变化"]] * 100

    industry_price = (
        data.groupby("industry_name", dropna=False)
        .agg(当前均价=("market_price", "mean"), 周涨幅=("week_return", "mean"), 近20日涨幅=("month_return", "mean"), 样本数=("order_book_id", "nunique"))
        .reset_index()
        .rename(columns={"industry_name": "行业"})
    )
    industry_price[["周涨幅", "近20日涨幅"]] = industry_price[["周涨幅", "近20日涨幅"]] * 100

    industry_parity = (
        data.groupby("industry_name", dropna=False)
        .agg(当前平价=("conversion_value", "mean"), 周涨幅=("week_parity_return", "mean"), 近20日涨幅=("month_parity_return", "mean"), 样本数=("order_book_id", "nunique"))
        .reset_index()
        .rename(columns={"industry_name": "行业"})
    )
    industry_parity[["周涨幅", "近20日涨幅"]] = industry_parity[["周涨幅", "近20日涨幅"]] * 100

    closing_summary = data[
        [
            "order_book_id",
            "symbol",
            "stock_code",
            "market_price",
            "week_turnover_billion",
            "conversion_value",
            "conversion_premium_pct",
            "yield_to_maturity_pct",
            "latest_credit",
            "issue_size_billion",
            "remaining_size_billion",
            "unconverted_ratio",
            "latest_conversion_price",
        ]
    ].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "stock_code": "正股代码",
            "market_price": "全价",
            "week_turnover_billion": "周成交额(亿元)",
            "conversion_value": "平价",
            "conversion_premium_pct": "转股溢价率(%)",
            "yield_to_maturity_pct": "YTM(%)",
            "latest_credit": "最新评级",
            "issue_size_billion": "发行总额(亿元)",
            "remaining_size_billion": "债券余额(亿元)",
            "unconverted_ratio": "未转股比例",
            "latest_conversion_price": "最新转股价",
        }
    )
    closing_summary["未转股比例"] = closing_summary["未转股比例"] * 100
    closing_summary = closing_summary.sort_values(["周成交额(亿元)", "全价"], ascending=[False, False]).reset_index(drop=True).round(2)

    return {
        "price_distribution": price_distribution,
        "price_summary": price_summary,
        "parity_distribution": parity_distribution,
        "premium_by_parity": premium_by_parity.round(2),
        "premium_by_balance": premium_by_balance.round(2),
        "premium_by_rating": premium_by_rating.round(2),
        "turnover_by_rating": turnover_by_rating.round(2),
        "turnover_by_size": turnover_by_size.round(2),
        "ytm_observation": ytm_observation,
        "iv_by_parity": iv_by_parity,
        "rating_distribution": rating_distribution,
        "rating_price": rating_price,
        "industry_premium": industry_premium.round(2).sort_values(["样本数", "当前偏股溢价率"], ascending=[False, False]),
        "industry_price": industry_price.round(2).sort_values(["样本数", "当前均价"], ascending=[False, False]),
        "industry_parity": industry_parity.round(2).sort_values(["样本数", "当前平价"], ascending=[False, False]),
        "closing_summary": closing_summary,
    }


def build_ct_history_bundle(panel: pd.DataFrame, config: AnalysisConfig) -> dict[str, pd.DataFrame]:
    """生成财通式截面监控页所需的历史时序结果。

    当前仅生成可由现有可转债日频面板直接回推的历史结构图，不包含需要外部
    持仓或专门口径定义的图表。输出包括平价结构、YTM 数量/余额、成交额结构、
    偏股平价溢价率、市场综合隐波和分价位隐波等序列。
    """
    frame = _attach_snapshot_fields(_apply_common_filters(panel, config).copy())
    frame["price_iv_group"] = frame["market_price"].map(_price_iv_group)

    parity_share_history = (
        frame.groupby(["date", "parity_fine_group"])["order_book_id"]
        .nunique()
        .unstack()
        .reindex(columns=PARITY_FINE_ORDER)
    )
    parity_share_history = parity_share_history.div(parity_share_history.sum(axis=1).replace(0, np.nan), axis=0) * 100

    turnover_share_by_rating_history = (
        frame.groupby(["date", "rating_bucket"])["estimated_turnover_billion"]
        .sum()
        .unstack()
        .reindex(columns=RATING_ORDER)
    )
    turnover_share_by_rating_history = turnover_share_by_rating_history.div(
        turnover_share_by_rating_history.sum(axis=1).replace(0, np.nan),
        axis=0,
    ) * 100

    turnover_share_by_size_history = (
        frame.groupby(["date", "size_group"])["estimated_turnover_billion"]
        .sum()
        .unstack()
        .reindex(columns=SIZE_ORDER)
    )
    turnover_share_by_size_history = turnover_share_by_size_history.div(
        turnover_share_by_size_history.sum(axis=1).replace(0, np.nan),
        axis=0,
    ) * 100

    ytm_count_history = (
        frame.groupby("date")
        .agg(
            YTM大于0只数=("yield_to_maturity_pct", lambda s: int((s > 0).sum())),
            YTM大于3只数=("yield_to_maturity_pct", lambda s: int((s > 3).sum())),
            YTM在3到5只数=("yield_to_maturity_pct", lambda s: int(((s > 3) & (s <= 5)).sum())),
        )
        .reset_index()
    )

    ytm_balance_source = frame.assign(
        ytm_positive_balance=np.where(frame["yield_to_maturity_pct"] > 0, frame["remaining_size_billion"], 0.0),
        ytm_gt_3_balance=np.where(frame["yield_to_maturity_pct"] > 3, frame["remaining_size_billion"], 0.0),
        ytm_3_5_balance=np.where((frame["yield_to_maturity_pct"] > 3) & (frame["yield_to_maturity_pct"] <= 5), frame["remaining_size_billion"], 0.0),
    )
    ytm_balance_history = (
        ytm_balance_source.groupby("date")
        .agg(
            YTM大于0余额=("ytm_positive_balance", "sum"),
            YTM大于3余额=("ytm_gt_3_balance", "sum"),
            YTM在3到5余额=("ytm_3_5_balance", "sum"),
        )
        .reset_index()
        .rename(
            columns={
                "YTM大于0余额": "YTM大于0余额(亿元)",
                "YTM大于3余额": "YTM大于3余额(亿元)",
                "YTM在3到5余额": "YTM在3到5余额(亿元)",
            }
        )
    )

    equity_premium_history = (
        frame.loc[frame["conversion_value"] > 85]
        .groupby("date")["conversion_premium_pct"]
        .mean()
        .rename("偏股平价溢价率(%)")
        .reset_index()
    )

    median_iv_history = (
        frame.groupby("date")["iv_pct"]
        .median()
        .rename("市场综合隐含波动率中位数(%)")
        .reset_index()
    )

    iv_by_price_history = (
        frame.groupby(["date", "price_iv_group"])["iv_pct"]
        .median()
        .unstack()
        .reindex(columns=PRICE_IV_ORDER)
    )
    iv_by_price_count_history = (
        frame.groupby(["date", "price_iv_group"])["iv_pct"]
        .count()
        .unstack()
        .reindex(columns=PRICE_IV_ORDER)
    )
    iv_by_price_history = _apply_min_group_size(iv_by_price_history, iv_by_price_count_history)

    return {
        "parity_share_history": parity_share_history.round(2),
        "turnover_share_by_rating_history": turnover_share_by_rating_history.round(2),
        "turnover_share_by_size_history": turnover_share_by_size_history.round(2),
        "ytm_count_history": ytm_count_history.round(2),
        "ytm_balance_history": ytm_balance_history.round(2),
        "equity_premium_history": equity_premium_history.round(2),
        "median_iv_history": median_iv_history.round(2),
        "iv_by_price_history": iv_by_price_history.round(2),
    }


def build_attachment_chart_bundle(panel: pd.DataFrame, config: AnalysisConfig) -> dict[str, pd.DataFrame]:
    """生成时间序列页使用的补充历史时序结果。"""
    filtered = _attach_snapshot_fields(_apply_common_filters(panel, config).copy())

    trading_dates = filtered["date"].dropna().drop_duplicates().sort_values()
    ytm_price_history = pd.DataFrame({"date": trading_dates.to_numpy()})
    ytm_bucket_specs = [
        ("七十以下平均YTM(%)", filtered["market_price"] < 70),
        ("90-100平均YTM(%)", (filtered["market_price"] >= 90) & (filtered["market_price"] < 100)),
        ("100-115平均YTM(%)", (filtered["market_price"] >= 100) & (filtered["market_price"] < 115)),
    ]
    for column_name, bucket_mask in ytm_bucket_specs:
        bucket = filtered.loc[bucket_mask, ["date", "yield_to_maturity_pct"]]
        bucket_mean = bucket.groupby("date")["yield_to_maturity_pct"].mean()
        bucket_count = bucket.groupby("date")["yield_to_maturity_pct"].count()
        bucket_mean = _apply_min_group_size(bucket_mean, bucket_count)
        ytm_price_history[column_name] = bucket_mean.reindex(ytm_price_history["date"]).to_numpy()

    base_frame = panel.copy()
    base_frame = base_frame[base_frame["market_price"].notna()]
    base_frame = base_frame[(base_frame["listed_date"].isna()) | (base_frame["listed_date"] <= base_frame["date"])]
    base_frame = base_frame[(base_frame["de_listed_date"].isna()) | (base_frame["de_listed_date"] >= base_frame["date"])]
    if config.min_remaining_size_billion > 0:
        base_frame = base_frame[base_frame["remaining_size_billion"].fillna(0) >= config.min_remaining_size_billion]
    base_frame = _attach_snapshot_fields(base_frame)

    abnormal_mask = base_frame["market_price"].ge(config.price_threshold) & base_frame["conversion_premium"].ge(config.premium_threshold)
    abnormal_turnover = (
        base_frame.assign(
            abnormal_turnover_billion=np.where(abnormal_mask, base_frame["estimated_turnover_billion"], 0.0),
        )
        .groupby("date")
        .agg(
            abnormal_turnover_billion=("abnormal_turnover_billion", "sum"),
            total_turnover_billion=("estimated_turnover_billion", "sum"),
        )
        .reset_index()
    )
    abnormal_turnover["abnormal_turnover_share_pct"] = (
        abnormal_turnover["abnormal_turnover_billion"]
        .div(abnormal_turnover["total_turnover_billion"].replace(0, np.nan))
        .mul(100)
    )

    non_bank = filtered.loc[~filtered["industry_name"].fillna("").str.contains("银行", na=False)].copy()
    non_bank_avg_history = (
        non_bank.groupby("date", as_index=False)
        .agg(
            平均价格=("market_price", "mean"),
            平均转股溢价率=("conversion_premium_pct", "mean"),
        )
        .rename(columns={"平均转股溢价率": "平均转股溢价率(%)"})
    )

    non_bank_weighted_price = non_bank.groupby("date").apply(lambda group: _weighted_return(group, "market_price")).rename("加权均价")
    non_bank_weighted_premium = non_bank.groupby("date").apply(lambda group: _weighted_return(group, "conversion_premium_pct")).rename("加权转股溢价率(%)")
    non_bank_weighted_history = (
        pd.concat([non_bank_weighted_price, non_bank_weighted_premium], axis=1)
        .reset_index()
    )

    market_avg_premium = (
        filtered.groupby("date")["conversion_premium_pct"]
        .mean()
        .rename("平均转股溢价率(%)")
    )
    market_weighted_premium = (
        filtered.groupby("date")
        .apply(lambda group: _weighted_return(group, "conversion_premium_pct"))
        .rename("加权转股溢价率(%)")
    )
    market_remaining_size = (
        filtered.groupby("date")["remaining_size_billion"]
        .sum()
        .rename("全市场剩余面额（亿）")
    )
    market_turnover_history = (
        filtered.groupby("date")
        .agg(
            total_turnover_billion=("estimated_turnover_billion", "sum"),
            total_remaining_size_billion=("remaining_size_billion", "sum"),
        )
        .assign(
            全市场换手=lambda frame: frame["total_turnover_billion"].div(
                frame["total_remaining_size_billion"].replace(0, np.nan)
            ) * 100
        )
        ["全市场换手"]
    )
    market_cross_sectional_vol = (
        filtered.groupby("date")["daily_return"]
        .agg(lambda series: series.dropna().std(ddof=0) * 100 if series.notna().any() else np.nan)
        .rename("全市场截面波动(%)")
    )
    market_overview_history = pd.concat(
        [
            market_avg_premium,
            market_weighted_premium,
            market_remaining_size,
            market_turnover_history,
            market_cross_sectional_vol,
        ],
        axis=1,
    ).reset_index()

    return {
        "ytm_price_history": ytm_price_history.round(2),
        "abnormal_turnover_history": abnormal_turnover.round(2),
        "non_bank_avg_history": non_bank_avg_history.round(2),
        "non_bank_weighted_history": non_bank_weighted_history.round(2),
        "market_overview_history": market_overview_history.round(2),
    }


def build_trigger_monitor(snapshot: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """生成赎回、回售和下修触发监控表。

    Parameters
    ----------
    snapshot
        当前分析日截面快照。

    Returns
    -------
    dict[str, pandas.DataFrame]
        包含摘要表、赎回监控、回售监控和下修监控的结果字典。
    """
    data = snapshot.copy()
    base_columns = [
        "symbol",
        "market_price",
        "remaining_size_billion",
        "latest_credit",
        "latest_conversion_price",
    ]

    redemption = data.loc[(data["call_status"].fillna(0) > 0) | data["if_call"].fillna(False), base_columns + ["call_status", "call_qualified_days", "call_trigger_price", "latest_call_exercise_price"]].copy()
    redemption["触发进度"] = redemption["call_qualified_days"].map(_format_trigger_progress)
    redemption = redemption.rename(
        columns={
            "symbol": "转债简称",
            "market_price": "转债价格",
            "remaining_size_billion": "剩余规模(亿元)",
            "latest_credit": "最新评级",
            "latest_conversion_price": "最新转股价",
            "call_status": "赎回状态代码",
            "call_qualified_days": "赎回触发天数",
            "call_trigger_price": "赎回触发价格",
            "latest_call_exercise_price": "赎回价格",
        }
    ).sort_values(["赎回状态代码", "赎回触发天数", "转债价格"], ascending=[False, False, False])

    put_back = data.loc[data["put_status"].fillna(0) > 0, base_columns + ["put_status", "put_qualified_days", "put_trigger_price", "latest_put_exercise_price"]].copy()
    put_back["触发进度"] = put_back["put_qualified_days"].map(_format_trigger_progress)
    put_back = put_back.rename(
        columns={
            "symbol": "转债简称",
            "market_price": "转债价格",
            "remaining_size_billion": "剩余规模(亿元)",
            "latest_credit": "最新评级",
            "latest_conversion_price": "最新转股价",
            "put_status": "回售状态代码",
            "put_qualified_days": "回售触发天数",
            "put_trigger_price": "回售触发价格",
            "latest_put_exercise_price": "回售价格",
        }
    ).sort_values(["回售状态代码", "回售触发天数", "转债价格"], ascending=[False, False, True])

    reset = data.loc[data["conversion_price_reset_status"].fillna(0) > 0, base_columns + ["conversion_price_reset_status", "conversion_price_reset_qualified_days", "conversion_price_reset_trigger_price"]].copy()
    reset["触发进度"] = reset["conversion_price_reset_qualified_days"].map(_format_trigger_progress)
    reset = reset.rename(
        columns={
            "symbol": "转债简称",
            "market_price": "转债价格",
            "remaining_size_billion": "剩余规模(亿元)",
            "latest_credit": "最新评级",
            "latest_conversion_price": "最新转股价",
            "conversion_price_reset_status": "下修状态代码",
            "conversion_price_reset_qualified_days": "下修触发天数",
            "conversion_price_reset_trigger_price": "下修触发价格",
        }
    ).sort_values(["下修状态代码", "下修触发天数", "转债价格"], ascending=[False, False, True])

    summary = pd.DataFrame(
        {
            "项目": ["赎回监控", "回售监控", "下修监控"],
            "样本数": [len(redemption), len(put_back), len(reset)],
            "最高状态代码": [redemption["赎回状态代码"].max() if not redemption.empty else 0, put_back["回售状态代码"].max() if not put_back.empty else 0, reset["下修状态代码"].max() if not reset.empty else 0],
        }
    )

    return {
        "summary": summary,
        "redemption": redemption.round(2),
        "put_back": put_back.round(2),
        "reset": reset.round(2),
    }


def _clean_change_reason(value: object) -> str:
    if pd.isna(value):
        return "未说明"
    return str(value).replace("\\", "").strip() or "未说明"


def _label_conversion_event(previous_price: float | None, current_price: float | None, change_reason: object) -> str:
    reason = _clean_change_reason(change_reason)
    if pd.isna(previous_price):
        return "初始转股价"
    if pd.isna(current_price):
        return "未说明"
    if current_price < previous_price:
        if "下修" in reason or "股票价格" in reason or "股价" in reason:
            return "条款下修"
        if any(keyword in reason for keyword in ["派现", "送转股", "送股", "转增"]):
            return "除权下调"
        return "其他下调"
    if current_price > previous_price:
        return "转股价上调"
    return "持平调整"


def build_conversion_event_report(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    config: AnalysisConfig,
) -> dict[str, pd.DataFrame]:
    """生成转股价变动事件库和下修回溯结果。"""
    events = load_conversion_prices(data_path).copy()
    if events.empty:
        empty = pd.DataFrame()
        return {
            "summary": empty,
            "yearly_down_events": empty,
            "label_stats": empty,
            "recent_down_events": empty,
            "event_library": empty,
        }

    events = events.sort_values(["order_book_id", "effective_date", "info_date"]).reset_index(drop=True)
    events["previous_conversion_price"] = events.groupby("order_book_id")["conversion_price"].shift(1)
    events["change_reason_clean"] = events["change_reason"].map(_clean_change_reason)
    events["事件标签"] = [
        _label_conversion_event(previous_price, current_price, reason)
        for previous_price, current_price, reason in zip(events["previous_conversion_price"], events["conversion_price"], events["change_reason_clean"])
    ]
    events["market_event_date"] = events["effective_date"].combine_first(events["info_date"])
    events = events[events["market_event_date"].notna() & (events["market_event_date"] <= pd.Timestamp(as_of_date))].copy()
    events["转股价变动幅度(%)"] = (events["conversion_price"] / events["previous_conversion_price"] - 1) * 100

    event_source = _attach_snapshot_fields(_apply_common_filters(panel, config).copy())
    event_source = event_source.sort_values(["order_book_id", "date"]).reset_index(drop=True)
    event_source["future_5d_return_pct"] = (event_source.groupby("order_book_id")["market_price"].shift(-5) / event_source["market_price"] - 1) * 100
    event_source["future_20d_return_pct"] = (event_source.groupby("order_book_id")["market_price"].shift(-20) / event_source["market_price"] - 1) * 100
    event_source["future_5d_premium_change_pct"] = event_source.groupby("order_book_id")["conversion_premium_pct"].shift(-5) - event_source["conversion_premium_pct"]
    event_source["future_20d_premium_change_pct"] = event_source.groupby("order_book_id")["conversion_premium_pct"].shift(-20) - event_source["conversion_premium_pct"]
    event_source["future_5d_parity_return_pct"] = (event_source.groupby("order_book_id")["conversion_value"].shift(-5) / event_source["conversion_value"] - 1) * 100
    event_source["future_20d_parity_return_pct"] = (event_source.groupby("order_book_id")["conversion_value"].shift(-20) / event_source["conversion_value"] - 1) * 100

    event_metrics = event_source[
        [
            "order_book_id",
            "date",
            "symbol",
            "industry_name",
            "latest_credit",
            "market_price",
            "conversion_value",
            "conversion_premium_pct",
            "pure_bond_premium_pct",
            "yield_to_maturity_pct",
            "remaining_size_billion",
            "future_5d_return_pct",
            "future_20d_return_pct",
            "future_5d_premium_change_pct",
            "future_20d_premium_change_pct",
            "future_5d_parity_return_pct",
            "future_20d_parity_return_pct",
        ]
    ].sort_values(["order_book_id", "date"])

    aligned = pd.merge_asof(
        events.sort_values(["market_event_date", "order_book_id"]).reset_index(drop=True),
        event_metrics.sort_values(["date", "order_book_id"]).reset_index(drop=True),
        left_on="market_event_date",
        right_on="date",
        by="order_book_id",
        direction="forward",
        allow_exact_matches=True,
    )

    event_library = aligned[
        [
            "order_book_id",
            "symbol",
            "latest_credit",
            "industry_name",
            "info_date",
            "effective_date",
            "事件标签",
            "change_reason_clean",
            "previous_conversion_price",
            "conversion_price",
            "转股价变动幅度(%)",
            "market_price",
            "conversion_value",
            "conversion_premium_pct",
            "future_5d_return_pct",
            "future_20d_return_pct",
            "future_5d_premium_change_pct",
            "future_20d_premium_change_pct",
        ]
    ].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "latest_credit": "最新评级",
            "industry_name": "行业",
            "info_date": "公告日",
            "effective_date": "生效日",
            "change_reason_clean": "变动原因",
            "previous_conversion_price": "调整前转股价",
            "conversion_price": "调整后转股价",
            "market_price": "事件日价格",
            "conversion_value": "事件日平价",
            "conversion_premium_pct": "事件日转股溢价率(%)",
            "future_5d_return_pct": "后5日价格涨跌幅(%)",
            "future_20d_return_pct": "后20日价格涨跌幅(%)",
            "future_5d_premium_change_pct": "后5日溢价率变化(%)",
            "future_20d_premium_change_pct": "后20日溢价率变化(%)",
        }
    )
    event_library = event_library.sort_values(["生效日", "公告日"], ascending=[False, False]).reset_index(drop=True).round(2)

    down_events = aligned[aligned["事件标签"].isin(["条款下修", "除权下调", "其他下调"])].copy()
    yearly_down_events = (
        down_events.assign(年份=down_events["market_event_date"].dt.year)
        .groupby("年份")
        .agg(下调事件数=("order_book_id", "size"), 平均调价幅度=("转股价变动幅度(%)", "mean"))
        .reset_index()
        .round(2)
    )
    label_stats = (
        down_events.groupby("事件标签")
        .agg(
            事件数=("order_book_id", "size"),
            平均调价幅度=("转股价变动幅度(%)", "mean"),
            后5日价格涨跌幅=("future_5d_return_pct", "mean"),
            后20日价格涨跌幅=("future_20d_return_pct", "mean"),
            后20日溢价率变化=("future_20d_premium_change_pct", "mean"),
        )
        .reset_index()
        .round(2)
    )
    recent_down_events = event_library[event_library["事件标签"].isin(["条款下修", "除权下调", "其他下调"])].head(50)

    summary = pd.DataFrame(
        {
            "指标": ["全部转股价事件数", "非初始调整事件数", "下调事件数", "条款下修数", "下调后20日平均涨跌幅(%)"],
            "数值": [
                len(event_library),
                int((event_library["事件标签"] != "初始转股价").sum()),
                len(down_events),
                int((event_library["事件标签"] == "条款下修").sum()),
                round(down_events["future_20d_return_pct"].mean(), 2) if not down_events.empty else np.nan,
            ],
        }
    )

    return {
        "summary": summary,
        "yearly_down_events": yearly_down_events,
        "label_stats": label_stats,
        "recent_down_events": recent_down_events,
        "event_library": event_library,
    }


def build_bond_floor_report(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    config: AnalysisConfig,
) -> dict[str, pd.DataFrame]:
    """生成债底分析页所需的现金流、贴现率和覆盖现金流现值结果。

    注意：当前输出展示的是“覆盖现金流现值”，而不是完整理论债底。
    原因是 cash_flows parquet 在样本尾部只提供已入库的未来支付记录，
    不等同于完整存续期现金流曲线。
    """
    snapshot, _ = prepare_snapshot(panel, data_path, pd.Timestamp(as_of_date), config)
    std_discounts = load_std_discounts(data_path).copy().sort_values(["date", "order_book_id"])
    cash_flows = load_cash_flows(data_path).copy()
    accrued_interest = load_accrued_interest(data_path)
    if snapshot.empty:
        empty = pd.DataFrame()
        return {
            "summary": empty,
            "cross_section": empty,
            "rating_discount": empty,
            "cashflow_schedule": empty,
        }

    if not accrued_interest.empty and not accrued_interest.loc[:pd.Timestamp(as_of_date)].empty:
        accrued_row = accrued_interest.loc[:pd.Timestamp(as_of_date)].iloc[-1]
        snapshot["accrued_interest"] = snapshot["order_book_id"].map(accrued_row.to_dict())
    else:
        snapshot["accrued_interest"] = np.nan

    snapshot["dirty_price_basis"] = snapshot["dirty_price"].combine_first(snapshot["clean_price"] + snapshot["accrued_interest"].fillna(0))
    snapshot["clean_price_basis"] = snapshot["clean_price"].combine_first(snapshot["dirty_price"] - snapshot["accrued_interest"].fillna(0))

    discount_snapshot = pd.merge_asof(
        snapshot[["order_book_id", "date"]].sort_values(["date", "order_book_id"]).reset_index(drop=True),
        std_discounts.reset_index(drop=True),
        on="date",
        by="order_book_id",
        direction="backward",
        allow_exact_matches=True,
    )[["order_book_id", "discount_factor"]]
    snapshot = snapshot.merge(discount_snapshot, on="order_book_id", how="left")
    snapshot["discount_factor_pct"] = snapshot["discount_factor"]

    cash_flows["cash_flow_used"] = cash_flows["cash_flow"].combine_first(cash_flows["cash_flow_pretax"])
    cash_flows["payment_date_used"] = cash_flows["payment_date_act"].combine_first(cash_flows["payment_date"])
    future_cash_flows = cash_flows[cash_flows["payment_date_used"] > pd.Timestamp(as_of_date)].copy()
    future_cash_flows = future_cash_flows.merge(snapshot[["order_book_id", "symbol", "discount_factor"]], on="order_book_id", how="inner")
    future_cash_flows["years_to_payment"] = (future_cash_flows["payment_date_used"] - pd.Timestamp(as_of_date)).dt.days / 365.25
    future_cash_flows["discount_factor"] = future_cash_flows["discount_factor"].clip(lower=0)
    future_cash_flows["present_value"] = future_cash_flows["cash_flow_used"] / np.power(1 + future_cash_flows["discount_factor"] / 100, future_cash_flows["years_to_payment"])
    future_cash_flows = future_cash_flows.sort_values(["order_book_id", "payment_date_used"]).reset_index(drop=True)

    next_cash_flow = future_cash_flows.groupby("order_book_id").first().reset_index()[["order_book_id", "payment_date_used", "cash_flow_used", "principal_payment", "interest_payment"]].rename(
        columns={
            "payment_date_used": "next_payment_date",
            "cash_flow_used": "next_cash_flow",
            "principal_payment": "next_principal_payment",
            "interest_payment": "next_interest_payment",
        }
    )
    floor_agg = (
        future_cash_flows.groupby("order_book_id")
        .agg(
            theoretical_bond_floor=("present_value", "sum"),
            remaining_cashflow_count=("payment_date_used", "count"),
            total_remaining_cash_flow=("cash_flow_used", "sum"),
        )
        .reset_index()
    )
    floor_agg = floor_agg.merge(next_cash_flow, on="order_book_id", how="left")
    floor_agg.loc[floor_agg["theoretical_bond_floor"] <= 0, "theoretical_bond_floor"] = np.nan

    cross_section = snapshot.merge(floor_agg, on="order_book_id", how="left")
    cross_section["cashflow_covered"] = cross_section["theoretical_bond_floor"].notna()
    cross_section["dirty_floor_premium_pct"] = (cross_section["dirty_price_basis"] / cross_section["theoretical_bond_floor"] - 1) * 100
    cross_section["clean_floor_premium_pct"] = (cross_section["clean_price_basis"] / cross_section["theoretical_bond_floor"] - 1) * 100
    cross_section["dirty_option_value"] = cross_section["dirty_price_basis"] - cross_section["theoretical_bond_floor"]
    cross_section["clean_option_value"] = cross_section["clean_price_basis"] - cross_section["theoretical_bond_floor"]
    cross_section["indicator_floor_gap_pct"] = (cross_section["pure_bond_value"] / cross_section["theoretical_bond_floor"] - 1) * 100
    cross_section["years_to_maturity"] = (cross_section["maturity_date"] - pd.Timestamp(as_of_date)).dt.days / 365.25
    covered = cross_section[cross_section["cashflow_covered"]].copy()

    summary = pd.DataFrame(
        {
            "指标": ["样本券数", "现金流覆盖券数", "现金流覆盖率(%)", "平均标准贴现率(%)", "平均应计利息", "平均覆盖现金流现值", "平均指标纯债价值", "低于覆盖现金流现值只数", "平均全价覆盖现金流溢价率(%)"],
            "数值": [
                int(cross_section["order_book_id"].nunique()),
                int(covered["order_book_id"].nunique()),
                round(covered["order_book_id"].nunique() / max(cross_section["order_book_id"].nunique(), 1) * 100, 2),
                round(cross_section["discount_factor_pct"].mean(), 2),
                round(cross_section["accrued_interest"].mean(), 2),
                round(covered["theoretical_bond_floor"].mean(), 2),
                round(covered["pure_bond_value"].mean(), 2),
                int((covered["dirty_price_basis"] < covered["theoretical_bond_floor"]).sum()),
                round(covered["dirty_floor_premium_pct"].mean(), 2),
            ],
        }
    )

    rating_discount = (
        covered.groupby("rating_bucket", dropna=False)
        .agg(
            样本数=("order_book_id", "nunique"),
            平均标准贴现率=("discount_factor_pct", "mean"),
            平均覆盖现金流现值=("theoretical_bond_floor", "mean"),
            平均全价覆盖现金流溢价率=("dirty_floor_premium_pct", "mean"),
            平均净价覆盖现金流溢价率=("clean_floor_premium_pct", "mean"),
        )
        .reset_index()
        .rename(columns={"rating_bucket": "评级分类", "平均标准贴现率": "平均标准贴现率(%)", "平均覆盖现金流现值": "平均覆盖现金流现值", "平均全价覆盖现金流溢价率": "平均全价覆盖现金流溢价率(%)", "平均净价覆盖现金流溢价率": "平均净价覆盖现金流溢价率(%)"})
    )
    rating_discount = _sort_with_categories(rating_discount, "评级分类", RATING_ORDER).round(2)

    cashflow_schedule = future_cash_flows.merge(
        snapshot[["order_book_id", "market_price", "pure_bond_value", "accrued_interest", "dirty_price_basis", "clean_price_basis"]],
        on="order_book_id",
        how="left",
    )[[
        "order_book_id",
        "symbol",
        "payment_date_used",
        "record_date",
        "cash_flow_used",
        "principal_payment",
        "interest_payment",
        "years_to_payment",
        "discount_factor",
        "present_value",
        "market_price",
        "pure_bond_value",
        "accrued_interest",
        "dirty_price_basis",
        "clean_price_basis",
    ]].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "payment_date_used": "支付日",
            "record_date": "登记日",
            "cash_flow_used": "现金流",
            "principal_payment": "本金偿付",
            "interest_payment": "利息偿付",
            "years_to_payment": "距支付年限",
            "discount_factor": "标准贴现率",
            "present_value": "现值",
            "market_price": "当前价格",
            "pure_bond_value": "指标纯债价值",
            "accrued_interest": "应计利息",
            "dirty_price_basis": "当前全价",
            "clean_price_basis": "当前净价",
        }
    )
    cashflow_schedule = cashflow_schedule.round(2)

    cross_section = cross_section[
        [
            "order_book_id",
            "symbol",
            "cashflow_covered",
            "latest_credit",
            "industry_name",
            "market_price",
            "clean_price_basis",
            "dirty_price_basis",
            "accrued_interest",
            "pure_bond_value",
            "theoretical_bond_floor",
            "dirty_floor_premium_pct",
            "clean_floor_premium_pct",
            "dirty_option_value",
            "clean_option_value",
            "indicator_floor_gap_pct",
            "discount_factor_pct",
            "yield_to_maturity_pct",
            "remaining_size_billion",
            "years_to_maturity",
            "remaining_cashflow_count",
            "next_payment_date",
            "next_cash_flow",
        ]
    ].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "cashflow_covered": "现金流覆盖",
            "latest_credit": "最新评级",
            "industry_name": "行业",
            "market_price": "价格",
            "clean_price_basis": "当前净价",
            "dirty_price_basis": "当前全价",
            "accrued_interest": "应计利息",
            "pure_bond_value": "指标纯债价值",
            "theoretical_bond_floor": "覆盖现金流现值",
            "dirty_floor_premium_pct": "全价覆盖现金流溢价率(%)",
            "clean_floor_premium_pct": "净价覆盖现金流溢价率(%)",
            "dirty_option_value": "全价债性拆解残差",
            "clean_option_value": "净价债性拆解残差",
            "indicator_floor_gap_pct": "指标债底偏离(%)",
            "discount_factor_pct": "标准贴现率(%)",
            "yield_to_maturity_pct": "纯债YTM(%)",
            "remaining_size_billion": "剩余规模(亿元)",
            "years_to_maturity": "剩余年限",
            "remaining_cashflow_count": "剩余现金流笔数",
            "next_payment_date": "下一支付日",
            "next_cash_flow": "下一笔现金流",
        }
    ).sort_values(["全价覆盖现金流溢价率(%)", "标准贴现率(%)"], ascending=[True, False]).reset_index(drop=True).round(2)

    return {
        "summary": summary,
        "cross_section": cross_section,
        "rating_discount": rating_discount,
        "cashflow_schedule": cashflow_schedule,
    }


def build_mr_pricing_report(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    config: AnalysisConfig,
    risk_free_rate: float = MR_DEFAULT_RISK_FREE_RATE,
    recovery_rate: float = MR_DEFAULT_RECOVERY_RATE,
    step_count: int = MR_DEFAULT_STEPS,
    hist_vol_window: int = MR_HIST_VOL_WINDOW,
    volatility_source: str = "hv90",
    manual_volatility: float | None = None,
) -> dict[str, pd.DataFrame]:
    """基于 MR 文档缺省参数与现有数据复现定价/估值代理口径。"""
    from .pricer import PricingKernelConfig, run_mr_proxy_pricer

    return run_mr_proxy_pricer(
        panel,
        data_path,
        as_of_date,
        config,
        PricingKernelConfig(
            risk_free_rate=risk_free_rate,
            recovery_rate=recovery_rate,
            step_count=step_count,
            hist_vol_window=hist_vol_window,
            volatility_source=volatility_source,
            manual_volatility=manual_volatility,
        ),
    )


def build_mr_single_bond_detail(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    config: AnalysisConfig,
    selected_code: str,
    risk_free_rate: float = MR_DEFAULT_RISK_FREE_RATE,
    recovery_rate: float = MR_DEFAULT_RECOVERY_RATE,
    step_count: int = MR_DEFAULT_STEPS,
    hist_vol_window: int = MR_HIST_VOL_WINDOW,
    volatility_source: str = "hv90",
    manual_volatility: float | None = None,
) -> dict[str, pd.DataFrame]:
    """返回 MR 页单券树定价细节、校准结果和敏感性分析。"""
    from .pricer import PricingKernelConfig, run_mr_single_bond_detail

    return run_mr_single_bond_detail(
        panel,
        data_path,
        as_of_date,
        config,
        PricingKernelConfig(
            risk_free_rate=risk_free_rate,
            recovery_rate=recovery_rate,
            step_count=step_count,
            hist_vol_window=hist_vol_window,
            volatility_source=volatility_source,
            manual_volatility=manual_volatility,
        ),
        selected_code,
    )


def find_latest_bond_floor_coverage_date(
    panel: pd.DataFrame,
    data_path: str,
    target_date: pd.Timestamp,
    config: AnalysisConfig,
) -> pd.Timestamp | None:
    """向前查找最近一个存在现金流覆盖样本的交易日。"""
    date_list = [date for date in available_dates(panel) if date <= pd.Timestamp(target_date)]
    if not date_list:
        return None

    for current_date in reversed(date_list):
        report = build_bond_floor_report(panel, data_path, current_date, config)
        if not report["cross_section"].empty and bool(report["cross_section"]["现金流覆盖"].any()):
            return current_date
    return None