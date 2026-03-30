"""数据装载与预处理层。

本模块负责从 RQData 导出的 parquet 文件中读取原始数据，并拼接为统一的
可转债日频分析面板。当前项目已完全切换为 parquet-only 数据方案。

它承担的核心职责包括：

1. 读取价格、估值、行业、评级、条款、转股价、现金流和贴现率等原始表。
2. 通过文件时间戳和文件大小构造缓存键，保证同一路径的数据更新后能自动失效。
3. 在进入分析层之前完成字段清洗、口径回填和常用衍生列计算，减少页面层重复逻辑。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_DATA_PATH = r"D:\data\parquet\raw\rqdatac\daily\cbonds"
MIN_VALID_IV = 1e-4

DATA_FILES = [
    "cbond_instruments.parquet",
    "cbond_instrument_industrys.parquet",
    "cbond_credit_ratings.parquet",
    "cbond_call_announcements.parquet",
    "cbond_accrued_interest_eod.parquet",
    "cbond_conversion_prices.parquet",
    "cbond_conversion_infos.parquet",
    "cbond_cash_flows.parquet",
    "cbond_put_infos.parquet",
    "cbond_call_infos.parquet",
    "cbond_is_suspended.parquet",
    "cbond_close_prices.parquet",
    "cbond_indicators.parquet",
    "cbond_std_discounts.parquet",
]

DATE_COLUMNS = [
    "value_date",
    "listed_date",
    "maturity_date",
    "early_maturity_date",
    "de_listed_date",
    "conversion_start_date",
    "conversion_end_date",
    "stop_trading_date",
    "list_announcement_date",
    "pref_allocation_registration_date",
    "pref_allocation_payment_end_date",
]


def _path(data_path: str | Path, name: str) -> Path:
    """返回数据文件绝对路径，并在缺失时给出明确报错。"""
    path = Path(data_path)
    if not path.exists():
        raise FileNotFoundError(f"数据目录不存在: {path}")
    file_path = path / name
    if not file_path.exists():
        raise FileNotFoundError(f"缺少数据文件: {file_path}")
    return file_path


def _cache_token(file_path: Path) -> tuple[int, int]:
    """提取文件缓存标识。

    使用修改时间纳秒值和文件大小的组合，兼顾缓存命中率与变更敏感度。
    """
    stat = file_path.stat()
    return stat.st_mtime_ns, stat.st_size


def _dataset_cache_token(data_path: str | Path) -> tuple[tuple[str, tuple[int, int]], ...]:
    """为整套数据文件生成统一缓存键。"""
    return tuple((name, _cache_token(_path(data_path, name))) for name in DATA_FILES)


# ---------------------------------------------------------------------------
# 通用 Loader 工厂
# ---------------------------------------------------------------------------

from typing import Callable, Sequence

_CACHED_LOADERS: list[Callable] = []


def _make_cached_loader(
    filename: str,
    transform: Callable[[pd.DataFrame], pd.DataFrame],
    *,
    read_kwargs: dict | None = None,
) -> Callable[[str | Path], pd.DataFrame]:
    """创建带 LRU 缓存的 parquet 加载器。

    Parameters
    ----------
    filename
        DATA_FILES 中的文件名，如 ``"cbond_instruments.parquet"``。
    transform
        读取后的处理函数，接收原始 DataFrame 并返回处理后的 DataFrame。
    read_kwargs
        传递给 ``pd.read_parquet`` 的额外关键字参数。
    """
    _read_kwargs = read_kwargs or {}

    @lru_cache(maxsize=4)
    def _cached(file_path: str, cache_token: tuple) -> pd.DataFrame:
        frame = pd.read_parquet(file_path, **_read_kwargs)
        return transform(frame)

    def loader(data_path: str | Path) -> pd.DataFrame:
        file_path = _path(data_path, filename)
        return _cached(str(file_path), _cache_token(file_path))

    loader._cached = _cached  # type: ignore[attr-defined]
    _CACHED_LOADERS.append(loader)
    return loader


def _parse_dates(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """将指定列转换为 datetime，缺失列自动跳过。"""
    for col in columns:
        if col in frame.columns:
            frame[col] = pd.to_datetime(frame[col], errors="coerce")
    return frame


def _latest_per_bond(
    frame: pd.DataFrame,
    sort_by: Sequence[str],
    keep_columns: Sequence[str],
    rename: dict[str, str] | None = None,
    date_columns: Sequence[str] = (),
) -> pd.DataFrame:
    """取每只转债最新一条记录的通用逻辑。"""
    frame = frame.reset_index()
    frame = _parse_dates(frame, date_columns or [c for c in sort_by if "date" in c])
    frame = frame.sort_values(list(sort_by)).groupby("order_book_id").tail(1)
    frame = frame[list(keep_columns)]
    if rename:
        frame = frame.rename(columns=rename)
    return frame


# ---------------------------------------------------------------------------
# 各表加载器
# ---------------------------------------------------------------------------

load_instruments = _make_cached_loader(
    "cbond_instruments.parquet",
    lambda f: _parse_dates(f, DATE_COLUMNS).rename(columns={"full_name": "bond_full_name"}),
)

load_industries = _make_cached_loader(
    "cbond_instrument_industrys.parquet",
    lambda f: f.reset_index().rename(columns={"first_industry_name": "industry_name"}),
)

load_latest_ratings = _make_cached_loader(
    "cbond_credit_ratings.parquet",
    lambda f: _latest_per_bond(
        f,
        sort_by=["order_book_id", "credit_date", "rice_create_tm"],
        keep_columns=["order_book_id", "credit", "institution", "credit_date"],
        rename={"credit": "latest_credit"},
        date_columns=["credit_date"],
    ),
)

load_latest_call_announcements = _make_cached_loader(
    "cbond_call_announcements.parquet",
    lambda f: _latest_per_bond(
        f,
        sort_by=["order_book_id", "info_date"],
        keep_columns=["order_book_id", "if_call", "if_issuer_call", "call_price", "info_date"],
        rename={"info_date": "latest_call_date"},
        date_columns=["info_date"],
    ),
)

load_latest_conversion_infos = _make_cached_loader(
    "cbond_conversion_infos.parquet",
    lambda f: _latest_per_bond(
        f,
        sort_by=["order_book_id", "info_date"],
        keep_columns=["order_book_id", "info_date", "conversion_price", "remaining_amount"],
        rename={
            "info_date": "latest_conversion_info_date",
            "conversion_price": "latest_conversion_price",
            "remaining_amount": "latest_remaining_amount",
        },
        date_columns=["info_date"],
    ),
)

load_latest_put_infos = _make_cached_loader(
    "cbond_put_infos.parquet",
    lambda f: _latest_per_bond(
        f,
        sort_by=["order_book_id", "info_date"],
        keep_columns=["order_book_id", "info_date", "exercise_price", "enrollment_start_date", "enrollment_end_date"],
        rename={
            "info_date": "latest_put_info_date",
            "exercise_price": "latest_put_exercise_price",
            "enrollment_start_date": "latest_put_start_date",
            "enrollment_end_date": "latest_put_end_date",
        },
        date_columns=["info_date", "enrollment_start_date", "enrollment_end_date", "payment_date"],
    ),
)

load_latest_call_infos = _make_cached_loader(
    "cbond_call_infos.parquet",
    lambda f: _latest_per_bond(
        f,
        sort_by=["order_book_id", "info_date"],
        keep_columns=["order_book_id", "info_date", "exercise_date", "exercise_price"],
        rename={
            "info_date": "latest_call_info_date",
            "exercise_date": "latest_call_exercise_date",
            "exercise_price": "latest_call_exercise_price",
        },
        date_columns=["info_date", "exercise_date", "record_date"],
    ),
)

load_suspension_flags = _make_cached_loader(
    "cbond_is_suspended.parquet",
    lambda f: f.set_axis(pd.to_datetime(f.index, errors="coerce")).rename_axis("date"),
)

load_close_prices = _make_cached_loader(
    "cbond_close_prices.parquet",
    lambda f: _parse_dates(f.reset_index(), ["date"]),
)

_INDICATOR_COLUMNS = [
    "call_qualified_days", "call_status", "call_trigger_price",
    "conversion_premium", "conversion_price_reset_qualified_days",
    "conversion_price_reset_status", "conversion_price_reset_trigger_price",
    "conversion_value", "delta", "double_low_factor", "iv", "pb_ratio",
    "put_qualified_days", "put_status", "put_trigger_price",
    "pure_bond_value_1", "pure_bond_value", "pure_bond_value_premium_1",
    "pure_bond_value_premium", "pure_bond_value_premium_pretax",
    "remaining_size", "turnover_rate",
    "yield_to_maturity", "yield_to_maturity_pretax",
]

load_indicators = _make_cached_loader(
    "cbond_indicators.parquet",
    lambda f: _parse_dates(f.reset_index(), ["date"]),
    read_kwargs={"columns": _INDICATOR_COLUMNS},
)

load_conversion_prices = _make_cached_loader(
    "cbond_conversion_prices.parquet",
    lambda f: _parse_dates(f.reset_index(), ["info_date", "effective_date"]),
)

load_accrued_interest = _make_cached_loader(
    "cbond_accrued_interest_eod.parquet",
    lambda f: f.set_axis(pd.to_datetime(f.index, errors="coerce")).rename_axis("date"),
)

load_cash_flows = _make_cached_loader(
    "cbond_cash_flows.parquet",
    lambda f: _parse_dates(f.reset_index(), ["payment_date", "record_date", "payment_date_act"]),
)

load_std_discounts = _make_cached_loader(
    "cbond_std_discounts.parquet",
    lambda f: _parse_dates(f.reset_index(), ["date"]),
)


@lru_cache(maxsize=4)
def _load_panel_cached(data_path: str, cache_token: tuple[tuple[str, tuple[int, int]], ...]) -> pd.DataFrame:
    """构建统一分析面板。

    合并价格、估值、行业、评级、赎回/回售/下修等多张表，并补充页面分析所需的
    常用衍生字段，例如市场价格、双低、估算成交额、未转股比例、日收益和次日收益。
    """
    close_prices = load_close_prices(data_path)
    indicators = load_indicators(data_path)
    instruments = load_instruments(data_path)
    industries = load_industries(data_path)
    ratings = load_latest_ratings(data_path)
    calls = load_latest_call_announcements(data_path)
    conversion_infos = load_latest_conversion_infos(data_path)
    put_infos = load_latest_put_infos(data_path)
    call_infos = load_latest_call_infos(data_path)

    panel = close_prices.merge(indicators, on=["order_book_id", "date"], how="outer")
    panel = panel.merge(instruments, on="order_book_id", how="left")
    panel = panel.merge(industries[["order_book_id", "industry_name"]], on="order_book_id", how="left")
    panel = panel.merge(ratings, on="order_book_id", how="left")
    panel = panel.merge(calls, on="order_book_id", how="left")
    panel = panel.merge(conversion_infos, on="order_book_id", how="left")
    panel = panel.merge(put_infos, on="order_book_id", how="left")
    panel = panel.merge(call_infos, on="order_book_id", how="left")

    numeric_columns = [
        "dirty_price",
        "clean_price",
        "conversion_premium",
        "pure_bond_value_1",
        "pure_bond_value",
        "pure_bond_value_premium_1",
        "pure_bond_value_premium",
        "pure_bond_value_premium_pretax",
        "yield_to_maturity",
        "yield_to_maturity_pretax",
        "conversion_value",
        "double_low_factor",
        "iv",
        "remaining_size",
        "total_issue_size",
        "turnover_rate",
        "latest_remaining_amount",
    ]
    for column in numeric_columns:
        if column in panel.columns:
            panel[column] = pd.to_numeric(panel[column], errors="coerce")

    panel = panel.replace([np.inf, -np.inf], np.nan)
    for column in ["yield_to_maturity", "yield_to_maturity_pretax"]:
        if column in panel.columns:
            panel.loc[panel[column].abs() > 1, column] = np.nan
    if "iv" in panel.columns:
        panel.loc[(panel["iv"] <= 0) | (panel["iv"] < MIN_VALID_IV), "iv"] = np.nan

    panel["pure_bond_value"] = panel["pure_bond_value"].combine_first(panel["pure_bond_value_1"])
    panel["market_price"] = panel["dirty_price"].combine_first(panel["clean_price"])
    panel["pure_bond_premium"] = (
        panel["pure_bond_value_premium"]
        .combine_first(panel["pure_bond_value_premium_1"])
        .combine_first(panel["pure_bond_value_premium_pretax"])
    )
    panel["remaining_size_billion"] = panel["remaining_size"] / 1e8
    panel["issue_size_billion"] = panel["total_issue_size"] / 1e8
    panel["estimated_turnover_billion"] = panel["remaining_size"].fillna(panel["total_issue_size"]) * panel["turnover_rate"].fillna(0) / 1e8
    panel["unconverted_ratio"] = panel["remaining_size"].fillna(panel["latest_remaining_amount"]) / panel["total_issue_size"]

    panel = panel.sort_values(["order_book_id", "date"]).reset_index(drop=True)
    panel["daily_return"] = panel.groupby("order_book_id")["market_price"].pct_change()
    panel["fwd_return"] = panel.groupby("order_book_id")["market_price"].pct_change().shift(-1)
    return panel


def load_panel(data_path: str | Path) -> pd.DataFrame:
    """读取完整日频面板，是页面层最核心的数据入口。

    Parameters
    ----------
    data_path
        本地数据目录，目录下需包含项目依赖的 parquet 文件。

    Returns
    -------
    pandas.DataFrame
        已完成多表拼接、字段清洗、口径回填和衍生列计算的统一日频分析面板。

        关键统一口径包括：
        - market_price 优先 dirty_price，缺失时回退 clean_price。
        - pure_bond_value 缺失时回填 pure_bond_value_1。
        - pure_bond_premium 优先使用主列，再回填 _1 和 pretax 版本。
        - estimated_turnover_billion 使用 remaining_size 或 total_issue_size 与 turnover_rate 近似计算。
    """
    return _load_panel_cached(str(Path(data_path)), _dataset_cache_token(data_path))


def clear_data_caches() -> None:
    """清空数据层的 LRU 缓存。

    该函数与 Streamlit 侧的 cache_data 配合使用，用于用户主动要求重新装载数据时
    彻底清理内存中的旧结果。
    """
    for loader in _CACHED_LOADERS:
        loader._cached.cache_clear()  # type: ignore[attr-defined]
    _load_panel_cached.cache_clear()


def available_dates(panel: pd.DataFrame) -> list[pd.Timestamp]:
    """返回面板中的全部可用交易日，按时间升序排列。

    Parameters
    ----------
    panel
        统一日频分析面板。

    Returns
    -------
    list[pandas.Timestamp]
        面板中实际存在数据的交易日列表。
    """
    dates = panel["date"].dropna().drop_duplicates().sort_values().tolist()
    return [pd.Timestamp(value) for value in dates]


def latest_complete_data_date(
    panel: pd.DataFrame,
    target_date: pd.Timestamp | None = None,
    anchor_column: str = "conversion_value",
) -> pd.Timestamp | None:
    """返回最近一个核心指标已齐全的交易日。

    当前数据更新可能出现 close_prices 先更新、indicators 后更新的情况。
    当某一日仅有价格而核心指标整日缺失时，该函数会回退到最近一个指标已就绪的交易日。
    """
    dates = available_dates(panel)
    if target_date is not None:
        dates = [date for date in dates if date <= pd.Timestamp(target_date)]
    if not dates:
        return None

    for candidate in reversed(dates):
        frame = panel[panel["date"] == candidate]
        if frame.empty or anchor_column not in frame.columns:
            continue
        valid_count = int(frame[anchor_column].notna().sum())
        min_required = max(5, int(len(frame) * 0.2))
        if valid_count >= min_required:
            return pd.Timestamp(candidate)
    return pd.Timestamp(dates[-1])


def data_overview(panel: pd.DataFrame, data_path: str | Path) -> dict[str, object]:
    """生成数据概览摘要，供页面和文档展示。

    Parameters
    ----------
    panel
        统一日频分析面板。
    data_path
        当前使用的数据目录。

    Returns
    -------
    dict[str, object]
        包含数据目录、样本起止、交易日数量、历史跨度和累计转债只数的摘要信息。
    """
    dates = available_dates(panel)
    history_years = round((dates[-1] - dates[0]).days / 365.25, 1) if len(dates) >= 2 else 0.0
    return {
        "data_path": str(data_path),
        "start_date": dates[0].date() if dates else None,
        "end_date": dates[-1].date() if dates else None,
        "trading_days": len(dates),
        "history_years": history_years,
        "bond_count": int(panel["order_book_id"].nunique()),
    }