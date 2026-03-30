"""可复用的可转债定价内核。

当前项目仍缺少完整合约文本和逐条款精确参数，因此这里实现的是一个可执行的
二叉树条款代理框架：

1. 以覆盖现金流现值或指标纯债价值作为债性锚。
2. 以反推正股价格和转股价构建股价二叉树。
3. 在节点回溯中比较继续持有、转股、回售、赎回和下修代理值。
4. 额外提供隐含波动率和隐含 OAS 的反解能力。

目标是把“MR 定价复现”从报表逻辑提升为可复用、可解释、可扩展的定价层。

依赖分工说明：

1. dataclasses.dataclass
    用来定义 PricingKernelConfig，把定价参数集中成不可变配置对象，避免函数间
    传递大量零散参数。
2. math.ceil / math.comb / math.erf
    ceil 用于观察窗天数与步数换算；comb 用于树节点概率展示；erf 用于自己实现
    标准正态分布函数，避免为一个 CDF 额外引入更重的依赖。
3. numpy
    负责数值向量化、路径模拟、线性回归和树回溯中的批量数组运算，是整个定价
    模块的数值计算核心。
4. pandas
    负责截面表、历史表和页面展示数据结构；定价内核的输出最终都要整理成 DataFrame
    才能被 app.py 和图表层直接消费。
5. analysis 模块
    提供 prepare_snapshot、build_bond_floor_report 等上游装配能力，负责把页面分析日
    的快照、筛选条件和债底结果准备好。
6. data 模块
    提供 available_dates、latest_complete_data_date、load_conversion_prices，负责
    日期可用性判断和转股价时间序列读取。

阅读这份代码时，可以把它分成四层：

1. 基础数学工具：正态分布、BS 价值、波动率与 OAS 反解。
2. 输入整理层：历史窗口、快照合并、有效定价日回退。
3. 单券定价层：树法、状态树、LSM。
4. 页面交付层：全市场报表和单券明细结果的组装。

几个实现细节需要先记住：

1. 这里的树法和 LSM 都是“条款代理模型”，目标是稳定复现和横向比较，不是逐条
    法律文本逐现金流的精确合同引擎。
2. 模块大量使用 np.nan 作为“无法定价”或“条款不适用”的统一占位，后续比较时都先
    用 np.isfinite 过滤，避免 NaN 直接污染 max/argmax 逻辑。
3. 债性锚、正股价格、波动率、转股价都允许缺失回退，原因是最新原始数据经常不同步。
4. 页面层需要稳定 schema，所以很多返回字典即使失败也会带齐 key，只是值为 NaN
    或空 DataFrame。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, comb, erf

import numpy as np
import pandas as pd

from .analysis import AnalysisConfig, _apply_common_filters, build_bond_floor_report, prepare_snapshot
from .data import available_dates, latest_complete_data_date, load_conversion_prices


MR_DEFAULT_RISK_FREE_RATE = 0.02
MR_DEFAULT_RECOVERY_RATE = 0.40
MR_DEFAULT_STEPS = 150
MR_HIST_VOL_WINDOW = 90
MR_TRADING_DAYS_PER_YEAR = 252
TREE_MIN_STEPS = 25
TREE_MAX_STEPS = 300
IMPLIED_VOL_MIN = 0.01
IMPLIED_VOL_MAX = 3.00
IMPLIED_OAS_MIN = -0.05
IMPLIED_OAS_MAX = 0.20
CALL_TRIGGER_REQUIRED_DAYS = 15
PUT_TRIGGER_REQUIRED_DAYS = 30
RESET_TRIGGER_REQUIRED_DAYS = 15
DEFAULT_TRIGGER_WINDOW_DAYS = 30

VOLATILITY_SOURCE_LABELS = {
    "hv90": "HV90",
    "iv": "指标IV",
    "manual": "手动波动率",
}


@dataclass(frozen=True)
class PricingKernelConfig:
    """定价内核参数。

    这里把“模型假设”与“代码流程”分开：

    1. risk_free_rate / recovery_rate 控制时间价值和最差回收假设。
    2. step_count 控制树和状态树的离散精度；过小会失真，过大则会明显拖慢页面。
    3. hist_vol_window / volatility_source / manual_volatility 控制波动率口径。
    4. reset_* / call_* / put_* 控制条款代理规则的观察窗、门槛和候选数。
    5. lsm_path_count / lsm_random_seed 控制 Monte Carlo 采样稳定性与耗时。
    6. implied_* 控制隐含波动率和隐含 OAS 反解的数值容忍度。

    frozen=True 的目的，是避免页面缓存命中后配置对象被就地修改，导致结果不一致。
    """

    risk_free_rate: float = MR_DEFAULT_RISK_FREE_RATE
    recovery_rate: float = MR_DEFAULT_RECOVERY_RATE
    step_count: int = MR_DEFAULT_STEPS
    hist_vol_window: int = MR_HIST_VOL_WINDOW
    volatility_source: str = "hv90"
    manual_volatility: float | None = None
    reset_conversion_premium_ratio: float = 1.10
    reset_candidate_count: int = 4
    reset_reference_window_days: int = 20
    lsm_path_count: int = 800
    lsm_random_seed: int = 20260315
    call_trigger_window_days: int = DEFAULT_TRIGGER_WINDOW_DAYS
    put_trigger_window_days: int = DEFAULT_TRIGGER_WINDOW_DAYS
    reset_trigger_window_days: int = DEFAULT_TRIGGER_WINDOW_DAYS
    call_trigger_required_days: int = CALL_TRIGGER_REQUIRED_DAYS
    put_trigger_required_days: int = PUT_TRIGGER_REQUIRED_DAYS
    reset_trigger_required_days: int = RESET_TRIGGER_REQUIRED_DAYS
    implied_max_iterations: int = 30
    implied_tolerance: float = 1e-4


def _norm_cdf(values: pd.Series | np.ndarray) -> np.ndarray:
    """标准正态分布累积分布函数。"""
    array = np.asarray(values, dtype=float)
    flat = array.reshape(-1)
    result = np.array(
        [0.5 * (1 + erf(value / np.sqrt(2))) if np.isfinite(value) else np.nan for value in flat],
        dtype=float,
    )
    return result.reshape(array.shape)


def black_scholes_call_value(
    spot: pd.Series,
    strike: pd.Series,
    time_to_maturity: pd.Series,
    risk_free_rate: float,
    volatility: pd.Series,
) -> pd.Series:
    """计算欧式看涨期权价格，作为股性价值代理。

    这里实现的是标准 Black-Scholes 欧式看涨公式：

    $$
    C = S N(d_1) - K e^{-rT} N(d_2)
    $$

    其中

    $$
    d_1 = \frac{\ln(S/K) + (r + \sigma^2 / 2)T}{\sigma \sqrt{T}},
    \quad
    d_2 = d_1 - \sigma \sqrt{T}
    $$

    在本项目里它不是最终转债定价模型，而是用来构造“股性腿代理值”：

    1. MR(HV90) / MR(IV) 直接把 BS 股性腿与债性锚相加。
    2. _prepare_pricing_history 会把它写回历史表，供单券历史对比使用。

    细节处理：

    1. 只对 S、K、T、sigma 都有效且严格为正的样本套用完整公式。
    2. 对接近到期或波动率缺失但仍有基本输入的样本，退化成贴现后的内在价值，
       避免因为分母接近 0 直接返回异常值。
    3. 返回类型维持为 Series，方便后面直接按原 index merge 回表。
    """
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


def _volatility_source_label(source: str) -> str:
    return VOLATILITY_SOURCE_LABELS.get(source, source)


def _resolve_pricing_input_date(panel: pd.DataFrame, target_date: pd.Timestamp) -> pd.Timestamp:
    """返回最近一个指标字段已就绪的交易日。"""
    resolved_date = latest_complete_data_date(panel, target_date=target_date, anchor_column="conversion_value")
    return pd.Timestamp(target_date) if resolved_date is None else pd.Timestamp(resolved_date)


def _select_active_volatility(frame: pd.DataFrame, pricing_config: PricingKernelConfig) -> tuple[pd.Series, str]:
    """为当前树定价选择执行波动率口径。"""
    source = pricing_config.volatility_source.lower().strip()
    if source == "iv":
        return frame["iv"], _volatility_source_label(source)
    if source == "manual":
        manual_value = pricing_config.manual_volatility / 100 if pricing_config.manual_volatility is not None else np.nan
        return pd.Series(manual_value, index=frame.index, dtype=float), _volatility_source_label(source)
    return frame["hist_vol_90d"], _volatility_source_label("hv90")


def _prepare_pricing_history(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    analysis_config: AnalysisConfig,
    hist_vol_window: int,
    reset_reference_window_days: int,
    risk_free_rate: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """构建定价窗口历史与分析日输入切片。

    这一步是 MR / 树法 / LSM 共享的历史输入预处理层，职责有三类：

    1. 确定样本池：仅保留当前分析日快照中仍然活跃的转债，避免在历史窗口中
       为已经被过滤掉的样本浪费计算。
    2. 重建核心输入：按日期回溯有效转股价，重新计算反推正股价格、历史波动率、
       下修参考价、BS 股性价值等定价必需字段。
    3. 形成双视图：既返回完整 history_window 供单券历史图复用，也返回分析日
       history_as_of 供后续 snapshot_inputs 直接 merge。
    """
    snapshot, _ = prepare_snapshot(panel, data_path, pd.Timestamp(as_of_date), analysis_config)
    active_codes = snapshot["order_book_id"].dropna().unique().tolist()
    valid_dates = [date for date in available_dates(panel) if date <= pd.Timestamp(as_of_date)]
    lookback_days = max(hist_vol_window + 30, 140)
    history_start = valid_dates[-lookback_days] if len(valid_dates) >= lookback_days else valid_dates[0]

    history_window = _apply_common_filters(panel, analysis_config)
    history_window = history_window[
        (history_window["date"] >= history_start)
        & (history_window["date"] <= pd.Timestamp(as_of_date))
        & (history_window["order_book_id"].isin(active_codes))
    ].copy()

    conversion_prices = load_conversion_prices(data_path).copy()
    conversion_prices = conversion_prices[
        conversion_prices["order_book_id"].isin(active_codes)
        & conversion_prices["effective_date"].notna()
        & conversion_prices["conversion_price"].notna()
    ].sort_values(["effective_date", "order_book_id"]).reset_index(drop=True)

    # 转股价是时点生效字段，历史窗口中需要按“截至当日最近一次生效值”回填。
    history_window = history_window.sort_values(["date", "order_book_id"]).reset_index(drop=True)
    history_window = pd.merge_asof(
        history_window,
        conversion_prices[["order_book_id", "effective_date", "conversion_price"]],
        left_on="date",
        right_on="effective_date",
        by="order_book_id",
        direction="backward",
        allow_exact_matches=True,
    )
    history_window["effective_conversion_price"] = history_window["conversion_price"].combine_first(history_window["latest_conversion_price"])
    history_window["par_value_used"] = history_window["par_value"].replace(0, np.nan).fillna(100.0)
    history_window["inferred_stock_price"] = history_window["conversion_value"] * history_window["effective_conversion_price"] / history_window["par_value_used"]
    history_window["stock_log_return"] = history_window.groupby("order_book_id")["inferred_stock_price"].transform(
        lambda series: np.log(series / series.shift(1))
    )
    # 下修代理需要一个更平滑的参考股价，这里沿用滚动均价口径作为 reset reference。
    history_window["reset_reference_stock_price"] = history_window.groupby("order_book_id")["inferred_stock_price"].transform(
        lambda series: series.rolling(
            max(int(reset_reference_window_days), 5),
            min_periods=max(min(int(reset_reference_window_days // 2), 5), 3),
        ).mean()
    )
    # HV90 基于反推正股价格的对数收益率滚动计算，而不是直接使用转债价格波动。
    history_window["hist_vol_90d"] = history_window.groupby("order_book_id")["stock_log_return"].transform(
        lambda series: series.rolling(hist_vol_window, min_periods=max(20, hist_vol_window // 3)).std() * np.sqrt(MR_TRADING_DAYS_PER_YEAR)
    )
    history_window["hist_vol_90d_pct"] = history_window["hist_vol_90d"] * 100
    history_window["iv_pct"] = history_window["iv"] * 100
    history_window["dirty_price_basis"] = history_window["dirty_price"].combine_first(
        history_window["clean_price"].combine_first(history_window["market_price"])
    )

    maturity_date_used = history_window["early_maturity_date"].where(
        history_window["early_maturity_date"].notna()
        & (history_window["maturity_date"].isna() | (history_window["early_maturity_date"] < history_window["maturity_date"])),
        history_window["maturity_date"],
    )
    history_window["years_to_maturity_model"] = ((maturity_date_used - history_window["date"]).dt.days / 365.25).clip(lower=0)
    history_window["conversion_ratio"] = history_window["par_value_used"] / history_window["effective_conversion_price"]
    history_window["bs_call_per_share_hist"] = black_scholes_call_value(
        history_window["inferred_stock_price"],
        history_window["effective_conversion_price"],
        history_window["years_to_maturity_model"],
        risk_free_rate,
        history_window["hist_vol_90d"],
    )
    history_window["bs_call_per_share_iv"] = black_scholes_call_value(
        history_window["inferred_stock_price"],
        history_window["effective_conversion_price"],
        history_window["years_to_maturity_model"],
        risk_free_rate,
        history_window["iv"],
    )
    history_window["bs_equity_value_hist"] = history_window["conversion_ratio"] * history_window["bs_call_per_share_hist"]
    history_window["bs_equity_value_iv"] = history_window["conversion_ratio"] * history_window["bs_call_per_share_iv"]
    # 这里的 proxy theoretical value 仅用于历史回看，不含树法/LSM 条款最优决策。
    history_window["market_equity_value_proxy"] = history_window["dirty_price_basis"] - history_window["pure_bond_value"]
    history_window["proxy_theoretical_value_hist"] = history_window["pure_bond_value"] + history_window["bs_equity_value_hist"]
    history_window["proxy_theoretical_value_iv"] = history_window["pure_bond_value"] + history_window["bs_equity_value_iv"]
    history_window["pricing_gap_hist_pct"] = (history_window["dirty_price_basis"] / history_window["proxy_theoretical_value_hist"] - 1) * 100
    history_window["pricing_gap_iv_pct"] = (history_window["dirty_price_basis"] / history_window["proxy_theoretical_value_iv"] - 1) * 100

    history_as_of = history_window[history_window["date"] == pd.Timestamp(as_of_date)].copy()
    history_as_of = history_as_of[
        [
            "order_book_id",
            "effective_conversion_price",
            "inferred_stock_price",
            "reset_reference_stock_price",
            "hist_vol_90d",
            "hist_vol_90d_pct",
            "iv",
            "iv_pct",
        ]
    ]
    return history_window, history_as_of


def _build_stock_lattice(spot: float, up_factor: float, down_factor: float, step_count: int) -> list[np.ndarray]:
    """构建股价树。"""
    lattice: list[np.ndarray] = []
    for level in range(step_count + 1):
        up_moves = np.arange(level + 1, dtype=float)
        down_moves = level - up_moves
        prices = spot * np.power(up_factor, up_moves) * np.power(down_factor, down_moves)
        lattice.append(prices)
    return lattice


def _normalize_clause_price(value: object, fallback: float) -> float:
    if pd.isna(value):
        return fallback
    result = float(value)
    if not np.isfinite(result) or result <= 0:
        return fallback
    return result


def _normalize_qualified_days(value: object) -> int:
    if pd.isna(value):
        return 0
    result = int(max(float(value), 0))
    return result


def _stock_meets_upper_trigger(stock_price: float, trigger_price: float | None) -> bool:
    return trigger_price is None or stock_price >= trigger_price


def _stock_meets_lower_trigger(stock_price: float, trigger_price: float | None) -> bool:
    return trigger_price is None or stock_price <= trigger_price


def _advance_window_hit_count(previous_count: int, condition_met: bool, window_days: int, step_days: int) -> int:
    """近似推进滚动观察窗内的命中日数。"""
    if window_days <= 0:
        return 0
    step_days = max(step_days, 1)
    if condition_met:
        return int(min(window_days, previous_count + step_days))
    return int(max(previous_count - step_days, 0))


def _advance_window_hit_count_array(previous_count: np.ndarray, condition_met: np.ndarray, window_days: int, step_days: int) -> np.ndarray:
    """向量化推进滚动观察窗命中日数。"""
    if window_days <= 0:
        return np.zeros_like(previous_count, dtype=int)
    step_days = max(step_days, 1)
    hit_values = np.minimum(window_days, previous_count + step_days)
    miss_values = np.maximum(previous_count - step_days, 0)
    return np.where(condition_met, hit_values, miss_values).astype(int)


def _estimate_step_observation_days(maturity: float, step_count: int) -> int:
    """将树的一步近似映射为交易日数。"""
    if not np.isfinite(maturity) or maturity <= 0 or step_count <= 0:
        return 1
    total_trading_days = max(int(round(maturity * MR_TRADING_DAYS_PER_YEAR)), 1)
    return max(int(round(total_trading_days / step_count)), 1)


def _build_lsm_regression_features(
    stock_prices: np.ndarray,
    strikes: np.ndarray,
    call_hits: np.ndarray,
    put_hits: np.ndarray,
    reset_hits: np.ndarray,
    pricing_config: PricingKernelConfig,
    par_value: float,
) -> np.ndarray:
    """构建 LSM 回归基函数。"""
    safe_strikes = np.where(np.isfinite(strikes) & (strikes > 0), strikes, np.nan)
    conversion_ratio = np.where(np.isfinite(safe_strikes), par_value / safe_strikes, 0.0)
    moneyness = np.divide(stock_prices, safe_strikes, out=np.zeros_like(stock_prices, dtype=float), where=np.isfinite(safe_strikes))
    return np.column_stack(
        [
            np.ones_like(stock_prices, dtype=float),
            stock_prices,
            np.square(stock_prices),
            conversion_ratio,
            np.square(conversion_ratio),
            moneyness,
            np.square(moneyness),
            call_hits / max(pricing_config.call_trigger_required_days, 1),
            put_hits / max(pricing_config.put_trigger_required_days, 1),
            reset_hits / max(pricing_config.reset_trigger_required_days, 1),
        ]
    )


def _fit_lsm_continuation(features: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """拟合 LSM continuation 回归系数。"""
    valid = np.isfinite(targets) & np.all(np.isfinite(features), axis=1)
    if valid.sum() < features.shape[1]:
        mean_value = float(np.nanmean(targets[valid])) if valid.any() else 0.0
        coef = np.zeros(features.shape[1], dtype=float)
        coef[0] = mean_value
        return coef
    coef, *_ = np.linalg.lstsq(features[valid], targets[valid], rcond=None)
    return coef


def _simulate_stock_paths(
    spot: float,
    risk_free_rate: float,
    volatility: float,
    maturity: float,
    step_count: int,
    path_count: int,
    random_seed: int,
) -> np.ndarray:
    """模拟风险中性股价路径。"""
    effective_paths = max(int(path_count), 100)
    dt = maturity / step_count
    drift = (risk_free_rate - 0.5 * volatility * volatility) * dt
    diffusion = volatility * np.sqrt(dt)
    pair_count = (effective_paths + 1) // 2
    rng = np.random.default_rng(random_seed)
    shocks = rng.normal(size=(pair_count, step_count))
    shocks = np.vstack([shocks, -shocks])[:effective_paths]
    log_paths = np.cumsum(drift + diffusion * shocks, axis=1)
    prices = np.empty((step_count + 1, effective_paths), dtype=float)
    prices[0, :] = spot
    prices[1:, :] = spot * np.exp(log_paths.T)
    return prices


def _evaluate_lsm_reset_value(
    regression_coef: np.ndarray,
    stock_prices: np.ndarray,
    strikes: np.ndarray,
    call_hits: np.ndarray,
    put_hits: np.ndarray,
    reset_hits: np.ndarray,
    pricing_config: PricingKernelConfig,
    par_value: float,
    reset_reference_prices: np.ndarray,
    straight_floor: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """在 LSM 中评估下修动作的代理值。

    这段逻辑解决的问题是：在某条模拟路径、某个时点已经触发下修条件后，
    “如果现在允许改一个更低的转股价，持有人最值钱的选择是什么”。

    实现方式不是再嵌一层 Monte Carlo，而是：

    1. 先枚举候选新转股价集合 $\mathcal{K}_t$。
    2. 对每个候选价重建回归特征，但复用当前时点已经拟合好的 continuation 系数。
    3. 对每个候选价计算
       $V_t(K'_t) = \max(C_t(K'_t), V_t^{conv}(K'_t), V_t^{bond})$。
    4. 取候选集合里的最大值，作为该路径此时的下修代理价值。

    这样做的取舍是：

    1. 优点是快，能把下修纳入 LSM 而不至于页面不可用。
    2. 代价是把“下修后未来分布变化”的一部分影响压缩进同一步的回归近似，
       精度不如重新完整重跑一遍路径模拟，但足够稳。
    """
    path_count = stock_prices.shape[0]
    best_values = np.full(path_count, np.nan, dtype=float)
    best_strikes = np.full(path_count, np.nan, dtype=float)
    best_counts = np.zeros(path_count, dtype=int)
    best_floors = np.full(path_count, np.nan, dtype=float)
    for path_index in range(path_count):
        candidates, floor_strike = _summarize_reset_candidates(float(strikes[path_index]), float(reset_reference_prices[path_index]), pricing_config)
        best_counts[path_index] = len(candidates)
        best_floors[path_index] = floor_strike if floor_strike is not None else np.nan
        if not candidates:
            continue
        candidate_strikes = np.asarray(candidates, dtype=float)
        candidate_stock = np.full(candidate_strikes.shape, stock_prices[path_index], dtype=float)
        candidate_features = _build_lsm_regression_features(
            candidate_stock,
            candidate_strikes,
            np.full(candidate_strikes.shape, call_hits[path_index], dtype=float),
            np.full(candidate_strikes.shape, put_hits[path_index], dtype=float),
            np.full(candidate_strikes.shape, reset_hits[path_index], dtype=float),
            pricing_config,
            par_value,
        )
        candidate_values = candidate_features @ regression_coef
        candidate_intrinsic = par_value / candidate_strikes * candidate_stock
        candidate_values = np.maximum(candidate_values, np.maximum(candidate_intrinsic, straight_floor))
        winner = int(np.nanargmax(candidate_values))
        best_values[path_index] = float(candidate_values[winner])
        best_strikes[path_index] = float(candidate_strikes[winner])
    return best_values, best_strikes, best_counts, best_floors


# ---------------------------------------------------------------------------
# 单券输入提取：三套定价函数共享的字段解析与验证
# ---------------------------------------------------------------------------

@dataclass
class RowInputs:
    """从 snapshot 单行中提取的公共定价输入。

    集中了 _run_tree_proxy_for_row / _run_tree_state_detail_for_row /
    _run_lsm_proxy_for_row 三个函数共用的字段解析和校验逻辑。
    """

    spot: float
    strike: float
    maturity: float
    par_value: float
    volatility: float
    debt_anchor: float
    debt_anchor_source: str
    current_price: float
    conversion_ratio: float
    oas_proxy_rate: float
    discount_rate: float
    call_active: bool
    call_trigger_price: float | None
    call_price: float
    call_qualified_days: int
    put_active: bool
    put_trigger_price: float | None
    put_price: float
    put_qualified_days: int
    reset_active: bool
    reset_trigger_price: float | None
    reset_qualified_days: int
    history_reset_reference_price: float

    @property
    def is_valid(self) -> bool:
        return (
            np.isfinite(self.spot)
            and np.isfinite(self.strike)
            and np.isfinite(self.maturity)
            and np.isfinite(self.volatility)
            and self.spot > 0
            and self.strike > 0
            and self.maturity > 0
            and self.volatility > 0
        )


def _extract_row_inputs(
    row: pd.Series,
    pricing_config: PricingKernelConfig,
    volatility: float,
) -> RowInputs:
    """从 snapshot 行提取并验证所有公共定价字段。"""
    spot = float(row.get("inferred_stock_price", np.nan))
    strike = float(row.get("effective_conversion_price", np.nan))
    maturity = float(row.get("years_to_maturity_model", np.nan))
    par_value = float(row.get("par_value_used", 100.0))
    if not np.isfinite(par_value) or par_value <= 0:
        par_value = 100.0

    debt_anchor = float(row.get("bond_floor", np.nan))
    debt_anchor_source = "覆盖现金流现值"
    if not np.isfinite(debt_anchor) or debt_anchor <= 0:
        debt_anchor = float(row.get("pure_bond_value_current", np.nan))
        debt_anchor_source = "指标纯债价值"
    if not np.isfinite(debt_anchor) or debt_anchor <= 0:
        debt_anchor = par_value
        debt_anchor_source = "面值回退"

    current_price = float(row.get("current_dirty_price", np.nan))

    conversion_ratio = float(row.get("conversion_ratio", par_value / strike if np.isfinite(strike) and strike > 0 else np.nan))
    if not np.isfinite(conversion_ratio) or conversion_ratio <= 0:
        conversion_ratio = par_value / strike if np.isfinite(strike) and strike > 0 else np.nan

    oas_proxy_rate = float(row.get("discount_factor_pct", pricing_config.risk_free_rate * 100)) / 100 - pricing_config.risk_free_rate
    if not np.isfinite(oas_proxy_rate):
        oas_proxy_rate = 0.0
    discount_rate = max(pricing_config.risk_free_rate + oas_proxy_rate, -0.02)

    call_qualified_days = _normalize_qualified_days(row.get("call_qualified_days", np.nan))
    put_qualified_days = _normalize_qualified_days(row.get("put_qualified_days", np.nan))
    reset_qualified_days = _normalize_qualified_days(row.get("conversion_price_reset_qualified_days", np.nan))
    call_active = bool(row.get("call_status", 0) > 0 or row.get("if_call", False) or call_qualified_days > 0)
    put_active = bool(row.get("put_status", 0) > 0 or put_qualified_days > 0)
    reset_active = bool(row.get("conversion_price_reset_status", 0) > 0 or reset_qualified_days > 0)

    call_trigger_price = _normalize_clause_price(row.get("call_trigger_price", np.nan), np.nan)
    put_trigger_price = _normalize_clause_price(row.get("put_trigger_price", np.nan), np.nan)
    reset_trigger_price = _normalize_clause_price(row.get("conversion_price_reset_trigger_price", np.nan), np.nan)
    call_trigger_price = call_trigger_price if np.isfinite(call_trigger_price) else None
    put_trigger_price = put_trigger_price if np.isfinite(put_trigger_price) else None
    reset_trigger_price = reset_trigger_price if np.isfinite(reset_trigger_price) else None

    call_price = _normalize_clause_price(row.get("latest_call_exercise_price", np.nan), par_value)
    put_price = _normalize_clause_price(row.get("latest_put_exercise_price", np.nan), par_value)

    return RowInputs(
        spot=spot,
        strike=strike,
        maturity=maturity,
        par_value=par_value,
        volatility=volatility,
        debt_anchor=debt_anchor,
        debt_anchor_source=debt_anchor_source,
        current_price=current_price,
        conversion_ratio=conversion_ratio,
        oas_proxy_rate=oas_proxy_rate,
        discount_rate=discount_rate,
        call_active=call_active,
        call_trigger_price=call_trigger_price,
        call_price=call_price,
        call_qualified_days=call_qualified_days,
        put_active=put_active,
        put_trigger_price=put_trigger_price,
        put_price=put_price,
        put_qualified_days=put_qualified_days,
        reset_active=reset_active,
        reset_trigger_price=reset_trigger_price,
        reset_qualified_days=reset_qualified_days,
        history_reset_reference_price=float(row.get("reset_reference_stock_price", np.nan)),
    )


def _run_lsm_proxy_for_row(
    row: pd.Series,
    pricing_config: PricingKernelConfig,
    volatility: float,
) -> dict[str, object]:
    """对单只转债运行 LSM 蒙特卡洛代理定价。

    回溯主线对应 Longstaff-Schwartz 最优停时框架：
    1. 先在风险中性测度下生成股价路径 $S_{t+\Delta t}$。
    2. 在每个时点用最小二乘回归逼近继续持有价值
       $C_t \approx \mathbb{E}^Q[e^{-r_d \Delta t} V_{t+\Delta t} \mid \mathcal{F}_t]$。
    3. 将继续持有价值与转股、回售、下修、赎回等即时动作价值逐路径比较，
       得到路径层面的最优动作与现金流。
    4. 根节点价值取回溯后全部路径现金流的均值。
    """
    inp = _extract_row_inputs(row, pricing_config, volatility)
    if not inp.is_valid:
        return {
            "lsm_theoretical_value": np.nan,
            "lsm_equity_value": np.nan,
            "lsm_pricing_gap_pct": np.nan,
            "lsm_root_action": "无有效路径",
            "lsm_reset_candidate_count": 0,
            "lsm_reset_floor_strike": np.nan,
            "lsm_reset_strike": np.nan,
        }

    spot, strike, maturity, par_value = inp.spot, inp.strike, inp.maturity, inp.par_value
    debt_anchor, current_price = inp.debt_anchor, inp.current_price
    discount_rate = inp.discount_rate
    step_count = int(np.clip(pricing_config.step_count, TREE_MIN_STEPS, TREE_MAX_STEPS))
    dt = maturity / step_count
    discount_factor = np.exp(-discount_rate * dt)
    step_observation_days = _estimate_step_observation_days(maturity, step_count)
    call_trigger_price, put_trigger_price, reset_trigger_price = inp.call_trigger_price, inp.put_trigger_price, inp.reset_trigger_price
    call_active, put_active, reset_active = inp.call_active, inp.put_active, inp.reset_active
    call_price, put_price = inp.call_price, inp.put_price
    history_reset_reference_price = inp.history_reset_reference_price
    call_hits = np.zeros((step_count + 1, pricing_config.lsm_path_count), dtype=int)
    put_hits = np.zeros((step_count + 1, pricing_config.lsm_path_count), dtype=int)
    reset_hits = np.zeros((step_count + 1, pricing_config.lsm_path_count), dtype=int)
    initial_call_hits = min(pricing_config.call_trigger_window_days, inp.call_qualified_days)
    initial_put_hits = min(pricing_config.put_trigger_window_days, inp.put_qualified_days)
    initial_reset_hits = min(pricing_config.reset_trigger_window_days, inp.reset_qualified_days)
    call_hits[0, :] = initial_call_hits
    put_hits[0, :] = initial_put_hits
    reset_hits[0, :] = initial_reset_hits
    code_seed = sum(ord(char) for char in str(row.get("order_book_id", "")))
    simulated_paths = _simulate_stock_paths(
        spot,
        pricing_config.risk_free_rate,
        volatility,
        maturity,
        step_count,
        pricing_config.lsm_path_count,
        pricing_config.lsm_random_seed + code_seed,
    )
    path_count = simulated_paths.shape[1]
    if call_hits.shape[1] != path_count:
        call_hits = np.tile(call_hits[:, :1], (1, path_count))
        put_hits = np.tile(put_hits[:, :1], (1, path_count))
        reset_hits = np.tile(reset_hits[:, :1], (1, path_count))
        call_hits[0, :] = initial_call_hits
        put_hits[0, :] = initial_put_hits
        reset_hits[0, :] = initial_reset_hits
    for step in range(1, step_count + 1):
        stock_now = simulated_paths[step, :]
        call_mask = np.ones(path_count, dtype=bool) if call_trigger_price is None else stock_now >= call_trigger_price
        put_mask = np.ones(path_count, dtype=bool) if put_trigger_price is None else stock_now <= put_trigger_price
        reset_mask = np.ones(path_count, dtype=bool) if reset_trigger_price is None else stock_now <= reset_trigger_price
        call_hits[step, :] = _advance_window_hit_count_array(
            call_hits[step - 1, :],
            np.full(path_count, call_active, dtype=bool) & call_mask,
            pricing_config.call_trigger_window_days,
            step_observation_days,
        )
        put_hits[step, :] = _advance_window_hit_count_array(
            put_hits[step - 1, :],
            np.full(path_count, put_active, dtype=bool) & put_mask,
            pricing_config.put_trigger_window_days,
            step_observation_days,
        )
        reset_hits[step, :] = _advance_window_hit_count_array(
            reset_hits[step - 1, :],
            np.full(path_count, reset_active, dtype=bool) & reset_mask,
            pricing_config.reset_trigger_window_days,
            step_observation_days,
        )

    straight_terminal_value = max(par_value * pricing_config.recovery_rate, debt_anchor * np.exp(discount_rate * maturity))
    current_strikes = np.full(path_count, strike, dtype=float)
    terminal_conversion = par_value / current_strikes * simulated_paths[-1, :]
    # 到期节点只剩两类终值：
    # 1) 转股价值 V_T^{conv} = N / K_T * S_T
    # 2) 债性兑付价值 V_T^{bond}
    # 终值取两者较大值，相当于到期时持有人拥有一次最终转股选择权。
    cashflow = np.maximum(terminal_conversion, straight_terminal_value)
    action_codes = np.where(terminal_conversion >= straight_terminal_value, 1, 0)

    for step in range(step_count - 1, -1, -1):
        # 先把下一步最优现金流贴现回当前时点：
        # \hat{V}_{t+1 \to t} = e^{-r_d \Delta t} V_{t+\Delta t}
        # 这是 LSM 回归的目标变量，也是在“不立刻执行条款”时的候选价值来源。
        cashflow = cashflow * discount_factor
        stock_now = simulated_paths[step, :]
        features = _build_lsm_regression_features(
            stock_now,
            current_strikes,
            call_hits[step, :],
            put_hits[step, :],
            reset_hits[step, :],
            pricing_config,
            par_value,
        )
        regression_coef = _fit_lsm_continuation(features, cashflow)
        # continuation_value 是条件期望的截面近似：
        # C_t(S_t, K_t, state_t) \approx X_t \beta
        # 其中 X_t 含股价、转股价、价内程度和触发窗口命中数等状态变量。
        # 再与 straight_terminal_value 取 max，避免回归噪声把继续持有价值压到
        # 明显低于债性保底的水平。
        continuation_value = np.maximum(features @ regression_coef, straight_terminal_value)
        # 即时转股价值：V_t^{conv} = N / K_t * S_t
        conversion_value = par_value / current_strikes * stock_now
        # 回售价值：若回售条件满足，则持有人可在 put_price 与转股价值之间取优。
        put_value = np.where(
            put_active
            & (put_hits[step, :] >= pricing_config.put_trigger_required_days)
            & (np.ones(path_count, dtype=bool) if put_trigger_price is None else (stock_now <= put_trigger_price)),
            np.maximum(put_price, conversion_value),
            np.nan,
        )
        reset_reference_prices = np.full(path_count, np.nan, dtype=float)
        if reset_active:
            # 下修参考价取“条款触发价 / 当前股价 / 历史参考均价”中的较保守者，
            # 使下修候选不会建立在过低的参考基准上。
            trigger_array = np.full(path_count, reset_trigger_price if reset_trigger_price is not None else np.nan, dtype=float)
            history_array = np.full(path_count, history_reset_reference_price, dtype=float)
            combined = np.vstack([trigger_array, stock_now, history_array])
            reset_reference_prices = np.nanmax(combined, axis=0)
        reset_value = np.full(path_count, np.nan, dtype=float)
        reset_strikes = np.full(path_count, np.nan, dtype=float)
        reset_counts = np.zeros(path_count, dtype=int)
        reset_floors = np.full(path_count, np.nan, dtype=float)
        reset_eligible = reset_active & (reset_hits[step, :] >= pricing_config.reset_trigger_required_days) & (np.ones(path_count, dtype=bool) if reset_trigger_price is None else (stock_now <= reset_trigger_price))
        if reset_eligible.any():
            # 对每条满足下修条件的路径，枚举候选新转股价 K'_t，
            # 用同一套 continuation 回归系数估计下修后的持有价值，求
            # V_t^{reset} = max_{K'_t \in \mathcal{K}_t} max(C_t(S_t, K'_t), N / K'_t * S_t, V_t^{bond})。
            eligible_values, eligible_strikes, eligible_counts, eligible_floors = _evaluate_lsm_reset_value(
                regression_coef,
                stock_now[reset_eligible],
                current_strikes[reset_eligible],
                call_hits[step, :][reset_eligible],
                put_hits[step, :][reset_eligible],
                reset_hits[step, :][reset_eligible],
                pricing_config,
                par_value,
                reset_reference_prices[reset_eligible],
                straight_terminal_value,
            )
            reset_value[reset_eligible] = eligible_values
            reset_strikes[reset_eligible] = eligible_strikes
            reset_counts[reset_eligible] = eligible_counts
            reset_floors[reset_eligible] = eligible_floors

        # 持有人侧先在“转股 / 回售 / 下修”三个动作里做一次截面最优选择。
        holder_exercise = np.vstack([
            conversion_value,
            np.where(np.isfinite(put_value), put_value, -np.inf),
            np.where(np.isfinite(reset_value), reset_value, -np.inf),
        ])
        holder_choice = np.argmax(holder_exercise, axis=0)
        holder_value = holder_exercise[holder_choice, np.arange(path_count)]
        # 与 continuation 比较后，得到美式最优停时判据：
        # V_t = max(C_t, H_t)，其中 H_t 是持有人立即执行条款后的最优价值。
        immediate_exercise = holder_value > continuation_value
        path_action = np.where(holder_choice == 0, 1, np.where(holder_choice == 1, 2, 3))
        # 赎回是发行人上界约束而不是持有人收益增强项：
        # 若条款触发且节点价值高于赎回支付，则价值被 cap 在
        # V_t^{call} = max(call_price, V_t^{conv})。
        call_cap = np.where(
            call_active
            & (call_hits[step, :] >= pricing_config.call_trigger_required_days)
            & (np.ones(path_count, dtype=bool) if call_trigger_price is None else (stock_now >= call_trigger_price)),
            np.maximum(call_price, conversion_value),
            np.nan,
        )
        call_forced = np.isfinite(call_cap) & (np.maximum(holder_value, continuation_value) > call_cap)
        # Bellman 更新顺序是：先比较持有人立即执行与继续持有，再施加发行人赎回上界。
        cashflow = np.where(call_forced, call_cap, np.where(immediate_exercise, holder_value, cashflow))
        action_codes = np.where(call_forced, 4, np.where(immediate_exercise, path_action, action_codes))

    lsm_value = float(np.nanmean(cashflow)) if np.isfinite(cashflow).any() else np.nan
    lsm_equity_value = lsm_value - debt_anchor if np.isfinite(lsm_value) else np.nan
    lsm_gap = (current_price / lsm_value - 1) * 100 if np.isfinite(current_price) and np.isfinite(lsm_value) and lsm_value > 0 else np.nan
    reset_reference_price = _resolve_reset_reference_price(reset_trigger_price, spot, history_reset_reference_price)
    _, lsm_reset_floor = _summarize_reset_candidates(strike, reset_reference_price, pricing_config)
    lsm_reset_count = max(int(np.nanmax(reset_counts)), 0) if reset_active else 0
    lsm_reset_strike = float(np.nanmean(reset_strikes[np.isfinite(reset_strikes)])) if np.isfinite(reset_strikes).any() else np.nan
    action_map = {0: "到期兑付", 1: "转股", 2: "回售", 3: "下修", 4: "赎回"}
    dominant_action = action_map.get(int(np.nanargmax(np.bincount(action_codes.astype(int), minlength=5))), "无有效路径") if len(action_codes) else "无有效路径"
    return {
        "lsm_theoretical_value": lsm_value,
        "lsm_equity_value": lsm_equity_value,
        "lsm_pricing_gap_pct": lsm_gap,
        "lsm_root_action": dominant_action,
        "lsm_reset_candidate_count": lsm_reset_count,
        "lsm_reset_floor_strike": lsm_reset_floor,
        "lsm_reset_strike": lsm_reset_strike,
    }


def _build_path_decomposition(path_nodes: pd.DataFrame) -> pd.DataFrame:
    """将最优路径节点转换成价值贡献分解表。"""
    if path_nodes.empty:
        return pd.DataFrame()
    frame = path_nodes.copy()
    frame["转股相对继续持有"] = frame["转股价值"] - frame["继续持有价值"]
    frame["回售支撑"] = frame["回售价值"] - frame[["继续持有价值", "转股价值"]].max(axis=1)
    frame["下修支撑"] = frame["下修价值"] - frame[["继续持有价值", "转股价值"]].max(axis=1)
    frame["赎回压制"] = frame["节点价值"] - frame[["继续持有价值", "转股价值", "回售价值", "下修价值"]].max(axis=1)
    frame["价值主导项"] = frame[["继续持有价值", "转股价值", "回售价值", "下修价值"]].idxmax(axis=1)
    return frame[
        [
            "层级",
            "节点",
            "动作",
            "节点价值",
            "继续持有价值",
            "转股价值",
            "回售价值",
            "下修价值",
            "下修执行转股价",
            "节点下修候选数",
            "节点下修下界",
            "赎回约束",
            "转股相对继续持有",
            "回售支撑",
            "下修支撑",
            "赎回压制",
            "价值主导项",
            "赎回累计天数",
            "回售累计天数",
            "下修累计天数",
        ]
    ]


def _build_reset_candidate_strikes(
    strike: float,
    reset_reference_price: float,
    pricing_config: PricingKernelConfig,
) -> list[float]:
    """构建下修候选新转股价集合。"""
    if not np.isfinite(strike) or strike <= 0 or not np.isfinite(reset_reference_price) or reset_reference_price <= 0:
        return []
    lower_bound = min(strike, pricing_config.reset_conversion_premium_ratio * reset_reference_price)
    if not np.isfinite(lower_bound) or lower_bound <= 0:
        return []
    candidate_count = max(int(pricing_config.reset_candidate_count), 1)
    candidate_grid = np.linspace(lower_bound, strike, candidate_count + 1)
    filtered = sorted({round(float(value), 6) for value in candidate_grid if np.isfinite(value) and 0 < value < strike})
    return filtered


def _resolve_reset_reference_price(
    reset_trigger_price: float | None,
    current_stock_price: float | None,
    history_reference_stock_price: float | None,
) -> float | None:
    """综合触发价、节点股价与历史窗口均价，得到更保守的下修参考股价。"""
    candidates = [
        float(value)
        for value in (reset_trigger_price, current_stock_price, history_reference_stock_price)
        if value is not None and np.isfinite(value) and float(value) > 0
    ]
    if not candidates:
        return None
    return max(candidates)


def _summarize_reset_candidates(
    strike: float,
    reset_reference_price: float | None,
    pricing_config: PricingKernelConfig,
) -> tuple[list[float], float | None]:
    """返回下修候选价集合及其最低候选。"""
    if reset_reference_price is None or reset_reference_price <= 0:
        return [], None
    candidates = _build_reset_candidate_strikes(strike, reset_reference_price, pricing_config)
    if not candidates:
        return [], None
    return candidates, float(candidates[0])


def _choose_best_reset_lattice(
    stock_lattice: list[np.ndarray],
    strike: float,
    reset_reference_price: float | None,
    par_value: float,
    straight_terminal_value: float,
    pricing_config: PricingKernelConfig,
    discount_rate: float,
    volatility: float,
    maturity: float,
    call_active: bool,
    call_trigger_price: float | None,
    call_price: float,
    put_active: bool,
    put_trigger_price: float | None,
    put_price: float,
) -> tuple[list[np.ndarray] | None, float | None]:
    """在一组候选下修价里选择对持有人最优的候选树。

    这里的输入不是单个节点，而是“若今天立刻下修，整棵后续树该怎么走”。
    代码会对每个候选新转股价分别重跑一遍不含再次下修的树回溯，然后比较根节点值：

    $$
    V_0^{reset} = \max_{K' \in \mathcal{K}} V_0(K')
    $$

    之所以返回整张 best_lattice，而不仅仅是 best_root_value，是因为主树回溯后面
    还要在每个层级直接读取“如果此处执行下修，继续往后最优值是多少”。
    """
    if reset_reference_price is None or reset_reference_price <= 0:
        return None, None
    best_lattice: list[np.ndarray] | None = None
    best_root_value = -np.inf
    best_reset_strike: float | None = None
    for candidate_strike in _build_reset_candidate_strikes(strike, reset_reference_price, pricing_config):
        candidate_ratio = par_value / candidate_strike
        candidate_root_value, _, _, _, _, candidate_lattice = _rollback_convertible_tree(
            stock_lattice,
            candidate_ratio,
            straight_terminal_value,
            pricing_config.risk_free_rate,
            discount_rate,
            volatility,
            maturity,
            call_active,
            call_trigger_price,
            call_price,
            0,
            put_active,
            put_trigger_price,
            put_price,
            0,
            reset_candidate_lattice=None,
            reset_trigger_price=None,
            reset_activation_level=0,
            store_levels=0,
        )
        if np.isfinite(candidate_root_value) and candidate_root_value > best_root_value:
            best_root_value = candidate_root_value
            best_lattice = candidate_lattice
            best_reset_strike = candidate_strike
    if best_lattice is None:
        return None, None
    return best_lattice, best_reset_strike


def _extract_subtree_stock_lattice(
    stock_lattice: list[np.ndarray],
    start_level: int,
    start_node: int,
) -> list[np.ndarray]:
    """截取从指定节点出发的子树股价路径。"""
    subtree: list[np.ndarray] = []
    max_remaining_steps = len(stock_lattice) - 1 - start_level
    for offset in range(max_remaining_steps + 1):
        subtree.append(np.asarray(stock_lattice[start_level + offset][start_node : start_node + offset + 1], dtype=float))
    return subtree


def _evaluate_node_local_reset_value(
    stock_lattice: list[np.ndarray],
    level: int,
    node_index: int,
    current_stock_price: float,
    strike: float,
    par_value: float,
    straight_terminal_value: float,
    pricing_config: PricingKernelConfig,
    discount_rate: float,
    volatility: float,
    step_maturity: float,
    history_reference_stock_price: float | None,
    call_active: bool,
    call_trigger_price: float | None,
    call_price: float,
    call_qualified_days: int,
    put_active: bool,
    put_trigger_price: float | None,
    put_price: float,
    put_qualified_days: int,
) -> tuple[float, float | None, int, float | None]:
    """在显式状态树的单个节点上，对下修候选价做局部子树择优。

    与 _choose_best_reset_lattice 的区别在于：

    1. 那个函数站在根节点视角，预先算“现在就下修”的整树价值。
    2. 这个函数站在状态树中某个局部节点视角，算“走到这里再下修”的局部最优值。

    做法是从当前节点截出一棵子树 subtree，再对每个候选新转股价重跑这棵子树：

    $$
    V_{t,i,state}^{reset} = \max_{K'_t \in \mathcal{K}_{t,i}} V_{subtree}(K'_t)
    $$

    这里还会把 call_qualified_days / put_qualified_days 映射成子树上的最早可执行层级，
    这是一个很关键的细节。否则从全树中途截出来后，条款触发进度会被错误清零。
    """
    reset_reference_price = _resolve_reset_reference_price(None, current_stock_price, history_reference_stock_price)
    candidates, floor_strike = _summarize_reset_candidates(strike, reset_reference_price, pricing_config)
    if not candidates:
        return np.nan, None, 0, None

    subtree = _extract_subtree_stock_lattice(stock_lattice, level, node_index)
    remaining_steps = len(subtree) - 1
    remaining_maturity = max(step_maturity * remaining_steps, 0)
    call_activation_level = _trigger_activation_level(
        remaining_steps,
        remaining_maturity,
        call_qualified_days,
        pricing_config.call_trigger_required_days,
    )
    put_activation_level = _trigger_activation_level(
        remaining_steps,
        remaining_maturity,
        put_qualified_days,
        pricing_config.put_trigger_required_days,
    )

    best_value = -np.inf
    best_strike: float | None = None
    for candidate_strike in candidates:
        candidate_ratio = par_value / candidate_strike
        candidate_value, _, _, _, _, _ = _rollback_convertible_tree(
            subtree,
            candidate_ratio,
            straight_terminal_value,
            pricing_config.risk_free_rate,
            discount_rate,
            volatility,
            remaining_maturity,
            call_active,
            call_trigger_price,
            call_price,
            call_activation_level,
            put_active,
            put_trigger_price,
            put_price,
            put_activation_level,
            reset_candidate_lattice=None,
            reset_trigger_price=None,
            reset_activation_level=0,
            store_levels=0,
        )
        if np.isfinite(candidate_value) and candidate_value > best_value:
            best_value = float(candidate_value)
            best_strike = float(candidate_strike)
    if not np.isfinite(best_value):
        return np.nan, None, len(candidates), floor_strike
    return best_value, best_strike, len(candidates), floor_strike


def _trigger_activation_level(step_count: int, maturity: float, qualified_days: int, required_days: int) -> int:
    """将已累计触发天数转换成树中的最早可执行层级。"""
    remaining_days = max(required_days - qualified_days, 0)
    if remaining_days <= 0:
        return 0
    if not np.isfinite(maturity) or maturity <= 0:
        return step_count + 1
    estimated_steps = ceil(remaining_days / max(maturity * MR_TRADING_DAYS_PER_YEAR, 1) * step_count)
    return int(np.clip(estimated_steps, 0, step_count + 1))


def _build_tree_visual_frames(
    stock_lattice: list[np.ndarray],
    value_lattice: list[np.ndarray],
    action_lattice: list[np.ndarray],
    probability_up: float,
    store_levels: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """构建用于页面可视化的树节点和连线数据。"""
    max_level = min(len(stock_lattice) - 1, max(store_levels, 0))
    node_rows: list[dict[str, object]] = []
    edge_rows: list[dict[str, object]] = []

    for level in range(max_level + 1):
        stock_values = stock_lattice[level]
        node_values = value_lattice[level] if level < len(value_lattice) else np.array([], dtype=float)
        action_values = action_lattice[level] if level < len(action_lattice) else np.array([], dtype=object)
        for node_index in range(level + 1):
            node_rows.append(
                {
                    "层级": level,
                    "节点": node_index,
                    "股价": float(stock_values[node_index]),
                    "节点价值": float(node_values[node_index]) if node_index < len(node_values) else np.nan,
                    "动作": str(action_values[node_index]) if node_index < len(action_values) else "-",
                    "节点概率": float(comb(level, node_index) * (probability_up ** node_index) * ((1 - probability_up) ** (level - node_index))),
                }
            )

    for level in range(max_level):
        for node_index in range(level + 1):
            parent_price = float(stock_lattice[level][node_index])
            edge_rows.append(
                {
                    "父层级": level,
                    "父节点": node_index,
                    "子层级": level + 1,
                    "子节点": node_index,
                    "x0": level,
                    "y0": parent_price,
                    "x1": level + 1,
                    "y1": float(stock_lattice[level + 1][node_index]),
                    "分支": "下行",
                }
            )
            edge_rows.append(
                {
                    "父层级": level,
                    "父节点": node_index,
                    "子层级": level + 1,
                    "子节点": node_index + 1,
                    "x0": level,
                    "y0": parent_price,
                    "x1": level + 1,
                    "y1": float(stock_lattice[level + 1][node_index + 1]),
                    "分支": "上行",
                }
            )

    return pd.DataFrame(node_rows), pd.DataFrame(edge_rows)


def _build_trigger_timeline(
    current_stock: float,
    call_active: bool,
    call_trigger_price: float | None,
    call_qualified_days: int,
    call_required_days: int,
    call_window_days: int,
    put_active: bool,
    put_trigger_price: float | None,
    put_qualified_days: int,
    put_required_days: int,
    put_window_days: int,
    reset_active: bool,
    reset_trigger_price: float | None,
    reset_qualified_days: int,
    reset_required_days: int,
    reset_window_days: int,
) -> pd.DataFrame:
    """构建单券条款触发时间轴。"""
    rows: list[dict[str, object]] = []
    clause_specs = [
        ("赎回", call_active, call_trigger_price, call_qualified_days, call_required_days, call_window_days, _stock_meets_upper_trigger(current_stock, call_trigger_price)),
        ("回售", put_active, put_trigger_price, put_qualified_days, put_required_days, put_window_days, _stock_meets_lower_trigger(current_stock, put_trigger_price)),
        ("下修", reset_active, reset_trigger_price, reset_qualified_days, reset_required_days, reset_window_days, _stock_meets_lower_trigger(current_stock, reset_trigger_price)),
    ]
    for clause_name, is_active, trigger_price, qualified_days, required_days, window_days, condition_met in clause_specs:
        rows.append(
            {
                "条款": clause_name,
                "是否启用": bool(is_active),
                "触发价格": trigger_price,
                "当前价格条件满足": bool(condition_met) if is_active else False,
                "窗口命中日": int(min(qualified_days, window_days)),
                "触发门槛日": int(required_days),
                "观察窗日": int(window_days),
                "剩余命中日": int(max(required_days - qualified_days, 0)),
                "触发进度(%)": float(min(qualified_days / required_days, 1.0) * 100) if required_days > 0 else np.nan,
            }
        )
    return pd.DataFrame(rows)


def _rollback_convertible_tree(
    stock_lattice: list[np.ndarray],
    conversion_ratio: float,
    straight_terminal_value: float,
    risk_free_rate: float,
    discount_rate: float,
    volatility: float,
    maturity: float,
    call_active: bool,
    call_trigger_price: float | None,
    call_price: float,
    call_activation_level: int,
    put_active: bool,
    put_trigger_price: float | None,
    put_price: float,
    put_activation_level: int,
    reset_candidate_lattice: list[np.ndarray] | None = None,
    reset_trigger_price: float | None = None,
    reset_activation_level: int = 0,
    store_levels: int = 0,
) -> tuple[float, str, pd.DataFrame, pd.DataFrame, pd.DataFrame, list[np.ndarray]]:
    """在节点上执行继续持有、转股、回售、赎回和下修比较。

    这是简化二叉树版本的 Bellman 递推：
    1. 用 CRR 树生成风险中性股价格点。
    2. 在每个节点先算继续持有价值
       $C_t = e^{-r_d \Delta t} (p V_{t+\Delta t}^{up} + (1-p) V_{t+\Delta t}^{down})$。
    3. 再与转股、回售、下修等持有人动作比较取最大值。
    4. 最后施加赎回上界，反映发行人可强制结束合约。
    """
    step_count = len(stock_lattice) - 1
    if step_count <= 0 or maturity <= 0 or not np.isfinite(volatility) or volatility <= 0:
        empty = pd.DataFrame()
        return np.nan, "无有效树", empty, empty, empty, []

    dt = maturity / step_count
    growth = np.exp(risk_free_rate * dt)
    up_factor = np.exp(volatility * np.sqrt(dt))
    down_factor = 1 / up_factor
    denominator = up_factor - down_factor
    if denominator <= 0:
        empty = pd.DataFrame()
        return np.nan, "无有效树", empty, empty, empty, []

    probability_up = (growth - down_factor) / denominator
    probability_up = float(np.clip(probability_up, 1e-6, 1 - 1e-6))
    discount_factor = np.exp(-discount_rate * dt)

    terminal_stock = stock_lattice[-1]
    terminal_conversion = conversion_ratio * terminal_stock
    terminal_straight = np.full_like(terminal_stock, straight_terminal_value, dtype=float)
    # 到期价值：V_T = max(V_T^{conv}, V_T^{bond})。
    terminal_values = np.maximum(terminal_conversion, terminal_straight)
    terminal_actions = np.where(terminal_conversion >= terminal_straight, "到期转股", "到期兑付").astype(object)

    sample_rows: list[dict[str, object]] = []
    next_values = terminal_values
    value_lattice: list[np.ndarray] = [np.array([], dtype=float) for _ in range(step_count + 1)]
    action_lattice: list[np.ndarray] = [np.array([], dtype=object) for _ in range(step_count + 1)]
    value_lattice[step_count] = terminal_values.copy()
    action_lattice[step_count] = terminal_actions.copy()
    root_action = "到期兑付"

    for level in range(step_count - 1, -1, -1):
        current_stock = stock_lattice[level]
        # 风险中性继续持有价值：
        # C_t(i) = e^{-r_d \Delta t} [p V_{t+1}(i+1) + (1-p) V_{t+1}(i)]
        # 这里使用 discount_rate 而非无风险利率贴现，是为了把 OAS/信用利差
        # 近似压进债性腿的时间价值里。
        continuation = discount_factor * (
            probability_up * next_values[1 : level + 2] + (1 - probability_up) * next_values[0 : level + 1]
        )
        # 立即转股价值：V_t^{conv}(i) = conversion_ratio * S_t(i)
        conversion = conversion_ratio * current_stock
        # 第一层 Bellman 比较：持有人若只考虑“继续持有 vs 立即转股”，
        # 节点价值先写成 max(C_t, V_t^{conv})。
        node_values = np.maximum(continuation, conversion)
        action_labels = np.where(conversion > continuation, "转股", "继续持有").astype(object)
        put_eligible = np.zeros(level + 1, dtype=bool)
        reset_eligible = np.zeros(level + 1, dtype=bool)
        call_eligible = np.zeros(level + 1, dtype=bool)

        put_floor = np.full(level + 1, np.nan, dtype=float)
        if put_active and level >= put_activation_level:
            put_eligible = np.ones(level + 1, dtype=bool) if put_trigger_price is None else current_stock <= put_trigger_price
            put_mask = put_eligible
            # 回售条款给持有人一层向下保护：
            # V_t^{put} = max(put_price, V_t^{conv})。
            # 若其高于当前节点价值，则回售成为新的最优动作。
            put_floor = np.where(put_mask, np.maximum(put_price, conversion), np.nan)
            better_put = np.isfinite(put_floor) & (put_floor > node_values)
            node_values = np.where(better_put, put_floor, node_values)
            action_labels = np.where(better_put, "回售", action_labels)

        reset_value = np.full(level + 1, np.nan, dtype=float)
        if reset_candidate_lattice is not None and level >= reset_activation_level:
            reset_eligible = np.ones(level + 1, dtype=bool) if reset_trigger_price is None else current_stock <= reset_trigger_price
            reset_mask = reset_eligible
            # reset_candidate_lattice[level] 已经提前把“该节点若立即下修，再继续最优回溯”
            # 的结果算好，因此这里相当于比较
            # V_t^{reset} 与当前 node_values，保留更高者。
            reset_value = np.where(reset_mask, reset_candidate_lattice[level], np.nan)
            better_reset = np.isfinite(reset_value) & (reset_value > node_values)
            node_values = np.where(better_reset, reset_value, node_values)
            action_labels = np.where(better_reset, "下修", action_labels)

        call_cap = np.full(level + 1, np.nan, dtype=float)
        if call_active and level >= call_activation_level:
            call_eligible = np.ones(level + 1, dtype=bool) if call_trigger_price is None else current_stock >= call_trigger_price
            call_mask = call_eligible
            # 赎回与回售相反，不是价值下限，而是发行人的价值上界：
            # V_t \leftarrow min(V_t, V_t^{call}),
            # 其中 V_t^{call} = max(call_price, V_t^{conv})。
            call_cap = np.where(call_mask, np.maximum(call_price, conversion), np.nan)
            call_bound = np.isfinite(call_cap) & (node_values > call_cap)
            node_values = np.where(call_bound, call_cap, node_values)
            action_labels = np.where(call_bound, "赎回", action_labels)

        if level < store_levels:
            sample_rows.extend(
                {
                    "层级": level,
                    "节点": node_index,
                    "股价": float(current_stock[node_index]),
                    "转股价值": float(conversion[node_index]),
                    "继续持有价值": float(continuation[node_index]),
                    "回售价值": float(put_floor[node_index]) if np.isfinite(put_floor[node_index]) else np.nan,
                    "下修价值": float(reset_value[node_index]) if np.isfinite(reset_value[node_index]) else np.nan,
                    "赎回约束": float(call_cap[node_index]) if np.isfinite(call_cap[node_index]) else np.nan,
                    "节点价值": float(node_values[node_index]),
                    "节点概率": float(comb(level, node_index) * (probability_up ** node_index) * ((1 - probability_up) ** (level - node_index))),
                    "回售可执行": bool(put_eligible[node_index]),
                    "下修可执行": bool(reset_eligible[node_index]),
                    "赎回可执行": bool(call_eligible[node_index]),
                    "动作": str(action_labels[node_index]),
                }
                for node_index in range(level + 1)
            )

        if level == 0:
            root_action = str(action_labels[0])
        value_lattice[level] = node_values.copy()
        action_lattice[level] = action_labels.copy()
        next_values = node_values

    lattice_detail = pd.DataFrame(sample_rows)
    tree_nodes, tree_edges = _build_tree_visual_frames(stock_lattice, value_lattice, action_lattice, probability_up, store_levels)
    return float(next_values[0]), root_action, lattice_detail, tree_nodes, tree_edges, value_lattice


def _run_tree_state_detail_for_row(
    row: pd.Series,
    pricing_config: PricingKernelConfig,
    volatility: float,
    store_levels: int = 6,
) -> dict[str, object]:
    """对单券运行显式观察天数状态树，用于明细和可视化。"""
    _EMPTY_TREE_RESULT = {
        "tree_theoretical_value": np.nan,
        "tree_equity_value": np.nan,
        "tree_pricing_gap_pct": np.nan,
        "tree_root_action": "无有效树",
        "tree_lattice": pd.DataFrame(),
        "tree_nodes": pd.DataFrame(),
        "tree_edges": pd.DataFrame(),
        "tree_path_nodes": pd.DataFrame(),
        "tree_path_edges": pd.DataFrame(),
        "tree_path_decomposition": pd.DataFrame(),
        "trigger_timeline": pd.DataFrame(),
        "tree_oas_proxy_bp": np.nan,
        "tree_debt_anchor": np.nan,
        "tree_debt_anchor_source": "无有效输入",
        "tree_reset_strike": np.nan,
        "tree_reset_floor_strike": np.nan,
        "tree_reset_candidate_count": 0,
    }

    inp = _extract_row_inputs(row, pricing_config, volatility)
    if not inp.is_valid:
        return _EMPTY_TREE_RESULT

    spot, strike, maturity, par_value = inp.spot, inp.strike, inp.maturity, inp.par_value
    debt_anchor, debt_anchor_source = inp.debt_anchor, inp.debt_anchor_source
    current_price = inp.current_price
    conversion_ratio = inp.conversion_ratio
    oas_proxy_rate = inp.oas_proxy_rate
    discount_rate = inp.discount_rate
    step_count = int(np.clip(pricing_config.step_count, TREE_MIN_STEPS, TREE_MAX_STEPS))
    dt = maturity / step_count
    up_factor = np.exp(volatility * np.sqrt(dt))
    down_factor = 1 / up_factor
    growth = np.exp(pricing_config.risk_free_rate * dt)
    denominator = up_factor - down_factor
    if denominator <= 0:
        _EMPTY_TREE_RESULT["tree_debt_anchor"] = debt_anchor
        _EMPTY_TREE_RESULT["tree_debt_anchor_source"] = debt_anchor_source
        return _EMPTY_TREE_RESULT
    probability_up = float(np.clip((growth - down_factor) / denominator, 1e-6, 1 - 1e-6))
    discount_factor = np.exp(-discount_rate * dt)
    step_observation_days = _estimate_step_observation_days(maturity, step_count)
    stock_lattice = _build_stock_lattice(spot, up_factor, down_factor, step_count)
    straight_terminal_value = max(par_value * pricing_config.recovery_rate, debt_anchor * np.exp(discount_rate * maturity))

    call_active, put_active, reset_active = inp.call_active, inp.put_active, inp.reset_active
    call_trigger_price, put_trigger_price, reset_trigger_price = inp.call_trigger_price, inp.put_trigger_price, inp.reset_trigger_price
    call_price, put_price = inp.call_price, inp.put_price
    call_qualified_days, put_qualified_days, reset_qualified_days = inp.call_qualified_days, inp.put_qualified_days, inp.reset_qualified_days
    history_reset_reference_price = inp.history_reset_reference_price
    initial_state = (
        min(pricing_config.call_trigger_window_days, call_qualified_days),
        min(pricing_config.put_trigger_window_days, put_qualified_days),
        min(pricing_config.reset_trigger_window_days, reset_qualified_days),
    )

    reset_lattice: list[np.ndarray] | None = None
    selected_reset_strike: float | None = None
    reset_reference_price = _resolve_reset_reference_price(reset_trigger_price, spot, history_reset_reference_price)
    reset_candidates, reset_floor_strike = _summarize_reset_candidates(strike, reset_reference_price, pricing_config)
    if reset_active and reset_trigger_price is not None and reset_trigger_price > 0:
        reset_lattice, selected_reset_strike = _choose_best_reset_lattice(
            stock_lattice,
            strike,
            reset_reference_price,
            par_value,
            straight_terminal_value,
            pricing_config,
            discount_rate,
            volatility,
            maturity,
            call_active,
            call_trigger_price,
            call_price,
            put_active,
            put_trigger_price,
            put_price,
        )
    step_maturity = maturity / step_count
    local_reset_cache: dict[tuple[int, int, int, int], tuple[float, float | None, int, float | None]] = {}

    reachable_states: list[list[set[tuple[int, int, int]]]] = [[set() for _ in range(level + 1)] for level in range(step_count + 1)]
    reachable_states[0][0].add(initial_state)
    for level in range(step_count):
        for node_index in range(level + 1):
            for state in reachable_states[level][node_index]:
                down_stock = float(stock_lattice[level + 1][node_index])
                down_state = (
                    _advance_window_hit_count(state[0], call_active and _stock_meets_upper_trigger(down_stock, call_trigger_price), pricing_config.call_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[1], put_active and _stock_meets_lower_trigger(down_stock, put_trigger_price), pricing_config.put_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[2], reset_active and _stock_meets_lower_trigger(down_stock, reset_trigger_price), pricing_config.reset_trigger_window_days, step_observation_days),
                )
                up_stock = float(stock_lattice[level + 1][node_index + 1])
                up_state = (
                    _advance_window_hit_count(state[0], call_active and _stock_meets_upper_trigger(up_stock, call_trigger_price), pricing_config.call_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[1], put_active and _stock_meets_lower_trigger(up_stock, put_trigger_price), pricing_config.put_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[2], reset_active and _stock_meets_lower_trigger(up_stock, reset_trigger_price), pricing_config.reset_trigger_window_days, step_observation_days),
                )
                reachable_states[level + 1][node_index].add(down_state)
                reachable_states[level + 1][node_index + 1].add(up_state)

    state_values: list[list[dict[tuple[int, int, int], float]]] = [[dict() for _ in range(level + 1)] for level in range(step_count + 1)]
    state_policy: list[list[dict[tuple[int, int, int], dict[str, object]]]] = [[dict() for _ in range(level + 1)] for level in range(step_count + 1)]
    terminal_stock = stock_lattice[-1]
    terminal_conversion = conversion_ratio * terminal_stock
    terminal_straight = np.full_like(terminal_stock, straight_terminal_value, dtype=float)
    terminal_values = np.maximum(terminal_conversion, terminal_straight)
    terminal_actions = np.where(terminal_conversion >= terminal_straight, "到期转股", "到期兑付")
    for node_index in range(step_count + 1):
        for state in reachable_states[step_count][node_index]:
            state_values[step_count][node_index][state] = float(terminal_values[node_index])
            state_policy[step_count][node_index][state] = {"action": str(terminal_actions[node_index]), "branch": None, "next_state": None, "next_node": None}

    best_state_rows: list[dict[str, object]] = []
    max_store_level = min(store_levels, step_count)
    for level in range(step_count - 1, -1, -1):
        current_stock = stock_lattice[level]
        for node_index in range(level + 1):
            for state in reachable_states[level][node_index]:
                down_stock = float(stock_lattice[level + 1][node_index])
                up_stock = float(stock_lattice[level + 1][node_index + 1])
                down_state = (
                    _advance_window_hit_count(state[0], call_active and _stock_meets_upper_trigger(down_stock, call_trigger_price), pricing_config.call_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[1], put_active and _stock_meets_lower_trigger(down_stock, put_trigger_price), pricing_config.put_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[2], reset_active and _stock_meets_lower_trigger(down_stock, reset_trigger_price), pricing_config.reset_trigger_window_days, step_observation_days),
                )
                up_state = (
                    _advance_window_hit_count(state[0], call_active and _stock_meets_upper_trigger(up_stock, call_trigger_price), pricing_config.call_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[1], put_active and _stock_meets_lower_trigger(up_stock, put_trigger_price), pricing_config.put_trigger_window_days, step_observation_days),
                    _advance_window_hit_count(state[2], reset_active and _stock_meets_lower_trigger(up_stock, reset_trigger_price), pricing_config.reset_trigger_window_days, step_observation_days),
                )
                down_value = state_values[level + 1][node_index][down_state]
                up_value = state_values[level + 1][node_index + 1][up_state]
                continuation = discount_factor * (probability_up * up_value + (1 - probability_up) * down_value)
                conversion = conversion_ratio * float(current_stock[node_index])
                node_value = max(continuation, conversion)
                action = "转股" if conversion > continuation else "继续持有"
                branch = "上行" if probability_up * up_value >= (1 - probability_up) * down_value else "下行"
                next_state = up_state if branch == "上行" else down_state
                next_node = node_index + 1 if branch == "上行" else node_index

                put_value = np.nan
                if put_active and state[1] >= pricing_config.put_trigger_required_days and _stock_meets_lower_trigger(float(current_stock[node_index]), put_trigger_price):
                    put_value = max(put_price, conversion)
                    if put_value > node_value:
                        node_value = put_value
                        action = "回售"
                        branch = None
                        next_state = None
                        next_node = None

                reset_value = np.nan
                reset_selected_strike = np.nan
                reset_node_candidate_count = 0
                reset_node_floor = np.nan
                if reset_active and state[2] >= pricing_config.reset_trigger_required_days and _stock_meets_lower_trigger(float(current_stock[node_index]), reset_trigger_price):
                    cache_key = (level, node_index, int(state[0]), int(state[1]))
                    if cache_key not in local_reset_cache:
                        local_reset_cache[cache_key] = _evaluate_node_local_reset_value(
                            stock_lattice,
                            level,
                            node_index,
                            float(current_stock[node_index]),
                            strike,
                            par_value,
                            straight_terminal_value,
                            pricing_config,
                            discount_rate,
                            volatility,
                            step_maturity,
                            history_reset_reference_price,
                            call_active,
                            call_trigger_price,
                            call_price,
                            int(state[0]),
                            put_active,
                            put_trigger_price,
                            put_price,
                            int(state[1]),
                        )
                    reset_value, reset_selected_strike, reset_node_candidate_count, reset_node_floor = local_reset_cache[cache_key]
                    if reset_value > node_value:
                        node_value = reset_value
                        action = "下修"
                        branch = None
                        next_state = None
                        next_node = None

                call_cap = np.nan
                if call_active and state[0] >= pricing_config.call_trigger_required_days and _stock_meets_upper_trigger(float(current_stock[node_index]), call_trigger_price):
                    call_cap = max(call_price, conversion)
                    if node_value > call_cap:
                        node_value = call_cap
                        action = "赎回"
                        branch = None
                        next_state = None
                        next_node = None

                state_values[level][node_index][state] = float(node_value)
                state_policy[level][node_index][state] = {
                    "action": action,
                    "branch": branch,
                    "next_state": next_state,
                    "next_node": next_node,
                    "continuation": float(continuation),
                    "conversion": float(conversion),
                    "put_value": float(put_value) if np.isfinite(put_value) else np.nan,
                    "reset_value": float(reset_value) if np.isfinite(reset_value) else np.nan,
                    "reset_strike": float(reset_selected_strike) if np.isfinite(reset_selected_strike) else np.nan,
                    "reset_candidate_count": int(reset_node_candidate_count),
                    "reset_floor_strike": float(reset_node_floor) if np.isfinite(reset_node_floor) else np.nan,
                    "call_cap": float(call_cap) if np.isfinite(call_cap) else np.nan,
                }

            if level <= max_store_level and state_values[level][node_index]:
                best_state, best_value = max(state_values[level][node_index].items(), key=lambda item: item[1])
                best_policy = state_policy[level][node_index][best_state]
                best_state_rows.append(
                    {
                        "层级": level,
                        "节点": node_index,
                        "股价": float(current_stock[node_index]),
                        "节点价值": float(best_value),
                        "动作": str(best_policy["action"]),
                        "节点概率": float(comb(level, node_index) * (probability_up ** node_index) * ((1 - probability_up) ** (level - node_index))),
                        "赎回累计天数": int(best_state[0]),
                        "回售累计天数": int(best_state[1]),
                        "下修累计天数": int(best_state[2]),
                        "继续持有价值": float(best_policy["continuation"]),
                        "转股价值": float(best_policy["conversion"]),
                        "回售价值": float(best_policy["put_value"]) if np.isfinite(best_policy["put_value"]) else np.nan,
                        "下修价值": float(best_policy["reset_value"]) if np.isfinite(best_policy["reset_value"]) else np.nan,
                        "下修执行转股价": float(best_policy["reset_strike"]) if np.isfinite(best_policy["reset_strike"]) else np.nan,
                        "节点下修候选数": int(best_policy["reset_candidate_count"]),
                        "节点下修下界": float(best_policy["reset_floor_strike"]) if np.isfinite(best_policy["reset_floor_strike"]) else np.nan,
                        "赎回约束": float(best_policy["call_cap"]) if np.isfinite(best_policy["call_cap"]) else np.nan,
                    }
                )

    path_nodes: list[dict[str, object]] = []
    path_edges: list[dict[str, object]] = []
    current_level = 0
    current_node = 0
    current_state = initial_state
    while True:
        policy = state_policy[current_level][current_node].get(current_state)
        current_value = state_values[current_level][current_node].get(current_state)
        if policy is None or current_value is None:
            break
        current_stock_value = float(stock_lattice[current_level][current_node])
        path_nodes.append(
            {
                "层级": current_level,
                "节点": current_node,
                "股价": current_stock_value,
                "节点价值": float(current_value),
                "动作": str(policy["action"]),
                "赎回累计天数": int(current_state[0]),
                "回售累计天数": int(current_state[1]),
                "下修累计天数": int(current_state[2]),
                "继续持有价值": float(policy.get("continuation", np.nan)),
                "转股价值": float(policy.get("conversion", np.nan)),
                "回售价值": float(policy.get("put_value", np.nan)) if np.isfinite(policy.get("put_value", np.nan)) else np.nan,
                "下修价值": float(policy.get("reset_value", np.nan)) if np.isfinite(policy.get("reset_value", np.nan)) else np.nan,
                "下修执行转股价": float(policy.get("reset_strike", np.nan)) if np.isfinite(policy.get("reset_strike", np.nan)) else np.nan,
                "节点下修候选数": int(policy.get("reset_candidate_count", 0)),
                "节点下修下界": float(policy.get("reset_floor_strike", np.nan)) if np.isfinite(policy.get("reset_floor_strike", np.nan)) else np.nan,
                "赎回约束": float(policy.get("call_cap", np.nan)) if np.isfinite(policy.get("call_cap", np.nan)) else np.nan,
            }
        )
        if policy["branch"] is None or current_level >= step_count:
            break
        next_level = current_level + 1
        next_node = int(policy["next_node"])
        next_state = policy["next_state"]
        next_stock_value = float(stock_lattice[next_level][next_node])
        path_edges.append(
            {
                "父层级": current_level,
                "父节点": current_node,
                "子层级": next_level,
                "子节点": next_node,
                "x0": current_level,
                "y0": current_stock_value,
                "x1": next_level,
                "y1": next_stock_value,
                "分支": str(policy["branch"]),
            }
        )
        current_level = next_level
        current_node = next_node
        current_state = next_state

    edge_rows: list[dict[str, object]] = []
    for level in range(max_store_level):
        for node_index in range(level + 1):
            parent_price = float(stock_lattice[level][node_index])
            edge_rows.append({"父层级": level, "父节点": node_index, "子层级": level + 1, "子节点": node_index, "x0": level, "y0": parent_price, "x1": level + 1, "y1": float(stock_lattice[level + 1][node_index]), "分支": "下行"})
            edge_rows.append({"父层级": level, "父节点": node_index, "子层级": level + 1, "子节点": node_index + 1, "x0": level, "y0": parent_price, "x1": level + 1, "y1": float(stock_lattice[level + 1][node_index + 1]), "分支": "上行"})

    root_value = state_values[0][0].get(initial_state, np.nan)
    root_policy = state_policy[0][0].get(initial_state, {})
    tree_gap = (current_price / root_value - 1) * 100 if np.isfinite(current_price) and np.isfinite(root_value) and root_value > 0 else np.nan
    trigger_timeline = _build_trigger_timeline(
        spot,
        call_active,
        call_trigger_price,
        call_qualified_days,
        pricing_config.call_trigger_required_days,
        pricing_config.call_trigger_window_days,
        put_active,
        put_trigger_price,
        put_qualified_days,
        pricing_config.put_trigger_required_days,
        pricing_config.put_trigger_window_days,
        reset_active,
        reset_trigger_price,
        reset_qualified_days,
        pricing_config.reset_trigger_required_days,
        pricing_config.reset_trigger_window_days,
    )
    if not trigger_timeline.empty:
        trigger_timeline["单步折算交易日"] = step_observation_days
    best_state_frame = pd.DataFrame(best_state_rows)
    path_frame = pd.DataFrame(path_nodes)
    path_decomposition = _build_path_decomposition(path_frame)
    return {
        "tree_theoretical_value": float(root_value) if np.isfinite(root_value) else np.nan,
        "tree_equity_value": float(root_value - debt_anchor) if np.isfinite(root_value) else np.nan,
        "tree_pricing_gap_pct": tree_gap,
        "tree_root_action": str(root_policy.get("action", "无有效树")),
        "tree_lattice": best_state_frame.copy(),
        "tree_nodes": best_state_frame[["层级", "节点", "股价", "节点价值", "动作", "节点概率", "赎回累计天数", "回售累计天数", "下修累计天数"]].copy() if not best_state_frame.empty else pd.DataFrame(),
        "tree_edges": pd.DataFrame(edge_rows),
        "tree_path_nodes": path_frame,
        "tree_path_edges": pd.DataFrame(path_edges),
        "tree_path_decomposition": path_decomposition,
        "trigger_timeline": trigger_timeline,
        "tree_oas_proxy_bp": oas_proxy_rate * 10000,
        "tree_debt_anchor": debt_anchor,
        "tree_debt_anchor_source": debt_anchor_source,
        "tree_reset_strike": selected_reset_strike,
        "tree_reset_floor_strike": reset_floor_strike,
        "tree_reset_candidate_count": len(reset_candidates),
    }


def _run_tree_proxy_for_row(
    row: pd.Series,
    pricing_config: PricingKernelConfig,
    volatility: float,
    store_levels: int = 0,
) -> dict[str, object]:
    """对单只转债运行二叉树条款代理定价。"""
    inp = _extract_row_inputs(row, pricing_config, volatility)
    if not inp.is_valid:
        return {
            "tree_theoretical_value": np.nan,
            "tree_equity_value": np.nan,
            "tree_pricing_gap_pct": np.nan,
            "tree_root_action": "无有效树",
            "tree_lattice": pd.DataFrame(),
            "tree_nodes": pd.DataFrame(),
            "tree_edges": pd.DataFrame(),
            "tree_path_nodes": pd.DataFrame(),
            "tree_path_edges": pd.DataFrame(),
            "tree_path_decomposition": pd.DataFrame(),
            "trigger_timeline": pd.DataFrame(),
            "tree_oas_proxy_bp": np.nan,
            "tree_debt_anchor": np.nan,
            "tree_debt_anchor_source": "无有效输入",
            "tree_reset_strike": np.nan,
            "tree_reset_floor_strike": np.nan,
            "tree_reset_candidate_count": 0,
        }

    spot, strike, maturity, par_value = inp.spot, inp.strike, inp.maturity, inp.par_value
    bond_floor, debt_anchor_source = inp.debt_anchor, inp.debt_anchor_source
    current_price = inp.current_price
    conversion_ratio = inp.conversion_ratio
    oas_proxy_rate = inp.oas_proxy_rate
    discount_rate = inp.discount_rate

    step_count = int(np.clip(pricing_config.step_count, TREE_MIN_STEPS, TREE_MAX_STEPS))

    dt = maturity / step_count
    up_factor = np.exp(volatility * np.sqrt(dt))
    down_factor = 1 / up_factor
    stock_lattice = _build_stock_lattice(spot, up_factor, down_factor, step_count)
    straight_terminal_value = max(
        par_value * pricing_config.recovery_rate,
        bond_floor * np.exp(discount_rate * maturity),
    )

    call_active, put_active, reset_active = inp.call_active, inp.put_active, inp.reset_active
    call_trigger_price, put_trigger_price, reset_trigger_price = inp.call_trigger_price, inp.put_trigger_price, inp.reset_trigger_price
    call_price, put_price = inp.call_price, inp.put_price
    call_qualified_days, put_qualified_days, reset_qualified_days = inp.call_qualified_days, inp.put_qualified_days, inp.reset_qualified_days
    history_reset_reference_price = inp.history_reset_reference_price
    call_activation_level = _trigger_activation_level(step_count, maturity, call_qualified_days, pricing_config.call_trigger_required_days)
    put_activation_level = _trigger_activation_level(step_count, maturity, put_qualified_days, pricing_config.put_trigger_required_days)
    reset_activation_level = _trigger_activation_level(step_count, maturity, reset_qualified_days, pricing_config.reset_trigger_required_days)

    reset_lattice: list[np.ndarray] | None = None
    selected_reset_strike: float | None = None
    reset_reference_price = _resolve_reset_reference_price(reset_trigger_price, spot, history_reset_reference_price)
    reset_candidates, reset_floor_strike = _summarize_reset_candidates(strike, reset_reference_price, pricing_config)
    if reset_active and reset_trigger_price is not None and reset_trigger_price > 0:
        reset_lattice, selected_reset_strike = _choose_best_reset_lattice(
            stock_lattice,
            strike,
            reset_reference_price,
            par_value,
            straight_terminal_value,
            pricing_config,
            discount_rate,
            volatility,
            maturity,
            call_active,
            call_trigger_price,
            call_price,
            put_active,
            put_trigger_price,
            put_price,
        )

    tree_value, root_action, lattice_detail, tree_nodes, tree_edges, _ = _rollback_convertible_tree(
        stock_lattice,
        conversion_ratio,
        straight_terminal_value,
        pricing_config.risk_free_rate,
        discount_rate,
        volatility,
        maturity,
        call_active,
        call_trigger_price,
        call_price,
        call_activation_level,
        put_active,
        put_trigger_price,
        put_price,
        put_activation_level,
        reset_candidate_lattice=reset_lattice,
        reset_trigger_price=reset_trigger_price,
        reset_activation_level=reset_activation_level,
        store_levels=store_levels,
    )

    tree_equity_value = tree_value - bond_floor if np.isfinite(tree_value) else np.nan
    tree_gap = (current_price / tree_value - 1) * 100 if np.isfinite(current_price) and np.isfinite(tree_value) and tree_value > 0 else np.nan
    return {
        "tree_theoretical_value": tree_value,
        "tree_equity_value": tree_equity_value,
        "tree_pricing_gap_pct": tree_gap,
        "tree_root_action": root_action,
        "tree_lattice": lattice_detail,
        "tree_nodes": tree_nodes,
        "tree_edges": tree_edges,
        "tree_path_nodes": pd.DataFrame(),
        "tree_path_edges": pd.DataFrame(),
        "tree_path_decomposition": pd.DataFrame(),
        "trigger_timeline": _build_trigger_timeline(
            spot,
            call_active,
            call_trigger_price,
            call_qualified_days,
            pricing_config.call_trigger_required_days,
            pricing_config.call_trigger_window_days,
            put_active,
            put_trigger_price,
            put_qualified_days,
            pricing_config.put_trigger_required_days,
            pricing_config.put_trigger_window_days,
            reset_active,
            reset_trigger_price,
            reset_qualified_days,
            pricing_config.reset_trigger_required_days,
            pricing_config.reset_trigger_window_days,
        ),
        "tree_oas_proxy_bp": oas_proxy_rate * 10000,
        "tree_debt_anchor": bond_floor,
        "tree_debt_anchor_source": debt_anchor_source,
        "tree_reset_strike": selected_reset_strike,
        "tree_reset_floor_strike": reset_floor_strike,
        "tree_reset_candidate_count": len(reset_candidates),
    }


def _solve_implied_volatility(row: pd.Series, pricing_config: PricingKernelConfig, target_price: float) -> float:
    """在固定 OAS 代理下反解隐含波动率。

    目标是找到一个波动率 $\sigma^*$，使树理论价格逼近市场价格：

    $$
    V_{tree}(\sigma^*) \approx P_{mkt}
    $$

    这里使用二分法而不是牛顿法，原因很直接：

    1. 树法在条款切换点附近不一定光滑，数值导数不稳定。
    2. 二分法只要求目标函数在区间内单调且可夹住根，鲁棒性更好。

    代码先检查 low/high 两端的树理论价是否能把 target_price 夹住；夹不住就直接
    返回 NaN，避免给出看似精确但实际上无解的“隐含波动率”。
    """
    if not np.isfinite(target_price) or target_price <= 0:
        return np.nan

    low = IMPLIED_VOL_MIN
    high = IMPLIED_VOL_MAX
    low_value = _run_tree_proxy_for_row(row, pricing_config, low)["tree_theoretical_value"]
    high_value = _run_tree_proxy_for_row(row, pricing_config, high)["tree_theoretical_value"]
    if not np.isfinite(low_value) or not np.isfinite(high_value):
        return np.nan
    if target_price < low_value or target_price > high_value:
        return np.nan

    for _ in range(pricing_config.implied_max_iterations):
        mid = (low + high) / 2
        mid_value = _run_tree_proxy_for_row(row, pricing_config, mid)["tree_theoretical_value"]
        if not np.isfinite(mid_value):
            return np.nan
        if abs(mid_value - target_price) <= pricing_config.implied_tolerance:
            return mid
        if mid_value < target_price:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def _solve_implied_oas(row: pd.Series, pricing_config: PricingKernelConfig, target_price: float, volatility: float) -> float:
    """在固定波动率下反解隐含 OAS。

    目标是固定股性波动率后，反推一个信用利差样的贴现补偿 $oas^*$，满足：

    $$
    V_{tree}(oas^*; \sigma) \approx P_{mkt}
    $$

    这段代码的关键认知是：OAS 上升会压低理论价格，所以目标函数相对波动率方向相反。
    因此区间夹逼判断写成

    $$
    V(high) \le P_{mkt} \le V(low)
    $$

    而不是像隐含波动率那样直接比较 low/high 与 target 的大小关系。

    返回值最终转成 bp，是为了和页面上的信用利差展示口径一致。
    """
    if not np.isfinite(target_price) or target_price <= 0 or not np.isfinite(volatility) or volatility <= 0:
        return np.nan

    low = IMPLIED_OAS_MIN
    high = IMPLIED_OAS_MAX
    low_row = row.copy()
    high_row = row.copy()
    low_row["discount_factor_pct"] = (pricing_config.risk_free_rate + low) * 100
    high_row["discount_factor_pct"] = (pricing_config.risk_free_rate + high) * 100
    low_value = _run_tree_proxy_for_row(low_row, pricing_config, volatility)["tree_theoretical_value"]
    high_value = _run_tree_proxy_for_row(high_row, pricing_config, volatility)["tree_theoretical_value"]
    if not np.isfinite(low_value) or not np.isfinite(high_value):
        return np.nan
    if not (high_value <= target_price <= low_value):
        return np.nan

    for _ in range(pricing_config.implied_max_iterations):
        mid = (low + high) / 2
        mid_row = row.copy()
        mid_row["discount_factor_pct"] = (pricing_config.risk_free_rate + mid) * 100
        mid_value = _run_tree_proxy_for_row(mid_row, pricing_config, volatility)["tree_theoretical_value"]
        if not np.isfinite(mid_value):
            return np.nan
        if abs(mid_value - target_price) <= pricing_config.implied_tolerance:
            return mid * 10000
        if mid_value > target_price:
            low = mid
        else:
            high = mid
    return (low + high) / 2 * 10000


def _build_sensitivity_table(row: pd.Series, pricing_config: PricingKernelConfig, active_volatility: float) -> pd.DataFrame:
    """构建单券参数敏感性表。"""
    scenarios: list[dict[str, object]] = []
    step_candidates = sorted({max(TREE_MIN_STEPS, pricing_config.step_count // 2), pricing_config.step_count, min(TREE_MAX_STEPS, pricing_config.step_count * 2)})
    rf_candidates = [pricing_config.risk_free_rate - 0.005, pricing_config.risk_free_rate, pricing_config.risk_free_rate + 0.005]
    vol_candidates = [
        max(IMPLIED_VOL_MIN, active_volatility - 0.05),
        active_volatility,
        min(IMPLIED_VOL_MAX, active_volatility + 0.05),
    ]

    for step_value in step_candidates:
        scenario_config = PricingKernelConfig(
            risk_free_rate=pricing_config.risk_free_rate,
            recovery_rate=pricing_config.recovery_rate,
            step_count=step_value,
            hist_vol_window=pricing_config.hist_vol_window,
            volatility_source=pricing_config.volatility_source,
            manual_volatility=pricing_config.manual_volatility,
            reset_conversion_premium_ratio=pricing_config.reset_conversion_premium_ratio,
            reset_candidate_count=pricing_config.reset_candidate_count,
            reset_reference_window_days=pricing_config.reset_reference_window_days,
            lsm_path_count=pricing_config.lsm_path_count,
            lsm_random_seed=pricing_config.lsm_random_seed,
            call_trigger_window_days=pricing_config.call_trigger_window_days,
            put_trigger_window_days=pricing_config.put_trigger_window_days,
            reset_trigger_window_days=pricing_config.reset_trigger_window_days,
            call_trigger_required_days=pricing_config.call_trigger_required_days,
            put_trigger_required_days=pricing_config.put_trigger_required_days,
            reset_trigger_required_days=pricing_config.reset_trigger_required_days,
            implied_max_iterations=pricing_config.implied_max_iterations,
            implied_tolerance=pricing_config.implied_tolerance,
        )
        tree_result = _run_tree_proxy_for_row(row, scenario_config, active_volatility)
        lsm_result = _run_lsm_proxy_for_row(row, scenario_config, active_volatility)
        scenarios.append(
            {
                "情景": f"步数 {step_value}",
                "树理论价格": tree_result["tree_theoretical_value"],
                "树定价偏离(%)": tree_result["tree_pricing_gap_pct"],
                "LSM理论价格": lsm_result["lsm_theoretical_value"],
                "LSM定价偏离(%)": lsm_result["lsm_pricing_gap_pct"],
                "树LSM价差": tree_result["tree_theoretical_value"] - lsm_result["lsm_theoretical_value"]
                if np.isfinite(tree_result["tree_theoretical_value"]) and np.isfinite(lsm_result["lsm_theoretical_value"])
                else np.nan,
            }
        )

    for rf_value in rf_candidates:
        scenario_config = PricingKernelConfig(
            risk_free_rate=rf_value,
            recovery_rate=pricing_config.recovery_rate,
            step_count=pricing_config.step_count,
            hist_vol_window=pricing_config.hist_vol_window,
            volatility_source=pricing_config.volatility_source,
            manual_volatility=pricing_config.manual_volatility,
            reset_conversion_premium_ratio=pricing_config.reset_conversion_premium_ratio,
            reset_candidate_count=pricing_config.reset_candidate_count,
            reset_reference_window_days=pricing_config.reset_reference_window_days,
            lsm_path_count=pricing_config.lsm_path_count,
            lsm_random_seed=pricing_config.lsm_random_seed,
            call_trigger_window_days=pricing_config.call_trigger_window_days,
            put_trigger_window_days=pricing_config.put_trigger_window_days,
            reset_trigger_window_days=pricing_config.reset_trigger_window_days,
            call_trigger_required_days=pricing_config.call_trigger_required_days,
            put_trigger_required_days=pricing_config.put_trigger_required_days,
            reset_trigger_required_days=pricing_config.reset_trigger_required_days,
            implied_max_iterations=pricing_config.implied_max_iterations,
            implied_tolerance=pricing_config.implied_tolerance,
        )
        tree_result = _run_tree_proxy_for_row(row, scenario_config, active_volatility)
        lsm_result = _run_lsm_proxy_for_row(row, scenario_config, active_volatility)
        scenarios.append(
            {
                "情景": f"无风险 {rf_value * 100:.2f}%",
                "树理论价格": tree_result["tree_theoretical_value"],
                "树定价偏离(%)": tree_result["tree_pricing_gap_pct"],
                "LSM理论价格": lsm_result["lsm_theoretical_value"],
                "LSM定价偏离(%)": lsm_result["lsm_pricing_gap_pct"],
                "树LSM价差": tree_result["tree_theoretical_value"] - lsm_result["lsm_theoretical_value"]
                if np.isfinite(tree_result["tree_theoretical_value"]) and np.isfinite(lsm_result["lsm_theoretical_value"])
                else np.nan,
            }
        )

    for vol_value in vol_candidates:
        tree_result = _run_tree_proxy_for_row(row, pricing_config, vol_value)
        lsm_result = _run_lsm_proxy_for_row(row, pricing_config, vol_value)
        scenarios.append(
            {
                "情景": f"波动率 {vol_value * 100:.2f}%",
                "树理论价格": tree_result["tree_theoretical_value"],
                "树定价偏离(%)": tree_result["tree_pricing_gap_pct"],
                "LSM理论价格": lsm_result["lsm_theoretical_value"],
                "LSM定价偏离(%)": lsm_result["lsm_pricing_gap_pct"],
                "树LSM价差": tree_result["tree_theoretical_value"] - lsm_result["lsm_theoretical_value"]
                if np.isfinite(tree_result["tree_theoretical_value"]) and np.isfinite(lsm_result["lsm_theoretical_value"])
                else np.nan,
            }
        )

    return pd.DataFrame(scenarios).round(4)


def _build_pricing_state(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    analysis_config: AnalysisConfig,
    pricing_config: PricingKernelConfig,
) -> dict[str, object]:
    """构建 MR 定价所需的统一输入状态。

    这是定价模块最核心的“输入装配器”。它会把页面分析日转换成后续树法、LSM、
    MR 代理都能复用的一套 snapshot_inputs，主要包含三类处理：

    1. 日期解析：若最新交易日只有 close_prices，尚未同步到 indicators，则自动回退
       到最近一个“指标就绪日”。
    2. 债性输入拼装：从债底页结果中抽取覆盖现金流现值、标准贴现率、纯债价值和
       剩余规模，统一成定价内核所需字段名。
    3. 股性输入拼装：从历史窗口中抽取反推正股价格、有效转股价、HV90、IV，并按
       当前波动率口径生成 active_volatility 和 BS 股性价值代理。
    """
    requested_as_of_date = pd.Timestamp(as_of_date)
    pricing_input_date = _resolve_pricing_input_date(panel, requested_as_of_date)
    snapshot, _ = prepare_snapshot(panel, data_path, pricing_input_date, analysis_config)
    if snapshot.empty:
        return {
            "snapshot": snapshot,
            "inputs": pd.DataFrame(),
            "history_window": pd.DataFrame(),
            "vol_source_label": _volatility_source_label(pricing_config.volatility_source),
            "requested_as_of_date": requested_as_of_date,
            "pricing_input_date": pricing_input_date,
        }

    # 债底页结果直接复用为树法 / LSM 的债性锚候选，避免重复计算现金流现值。
    bond_floor_report = build_bond_floor_report(panel, data_path, pricing_input_date, analysis_config)
    floor_cross_section = bond_floor_report["cross_section"].copy()
    history_window, history_as_of = _prepare_pricing_history(
        panel,
        data_path,
        pricing_input_date,
        analysis_config,
        pricing_config.hist_vol_window,
        pricing_config.reset_reference_window_days,
        pricing_config.risk_free_rate,
    )

    floor_inputs = floor_cross_section[
        [
            "转债代码",
            "当前全价",
            "覆盖现金流现值",
            "标准贴现率(%)",
            "指标纯债价值",
            "剩余规模(亿元)",
            "剩余年限",
        ]
    ].rename(
        columns={
            "转债代码": "order_book_id",
            "当前全价": "current_dirty_price",
            "覆盖现金流现值": "bond_floor",
            "标准贴现率(%)": "discount_factor_pct",
            "指标纯债价值": "pure_bond_value_current",
            "剩余规模(亿元)": "remaining_size_billion_current",
            "剩余年限": "years_to_maturity_display",
        }
    )

    # snapshot 侧保留“条款状态 + 静态展示字段”，后面会再与债性输入、股性输入 merge。
    maturity_date_used = snapshot["early_maturity_date"].where(
        snapshot["early_maturity_date"].notna()
        & (snapshot["maturity_date"].isna() | (snapshot["early_maturity_date"] < snapshot["maturity_date"])),
        snapshot["maturity_date"],
    )
    snapshot_inputs = snapshot[
        [
            "order_book_id",
            "symbol",
            "latest_credit",
            "industry_name",
            "delta",
            "par_value",
            "conversion_value",
            "if_call",
            "call_status",
            "call_qualified_days",
            "call_trigger_price",
            "latest_call_exercise_price",
            "put_status",
            "put_qualified_days",
            "put_trigger_price",
            "latest_put_exercise_price",
            "conversion_price_reset_status",
            "conversion_price_reset_qualified_days",
            "conversion_price_reset_trigger_price",
        ]
    ].copy()
    snapshot_inputs["maturity_date_used"] = maturity_date_used
    snapshot_inputs["years_to_maturity_model"] = (
        (snapshot_inputs["maturity_date_used"] - pricing_input_date).dt.days / 365.25
    ).clip(lower=0)
    # history_as_of 提供股性侧输入，floor_inputs 提供债性侧输入；两者共同构成定价快照。
    # 这里的 merge 顺序有意保持“条款状态 -> 股性 -> 债性”的阅读逻辑：
    # 1) 先知道这只券今天处于什么合同状态。
    # 2) 再知道模型如何刻画其股性来源。
    # 3) 最后补上债性锚与市场价格口径。
    snapshot_inputs = snapshot_inputs.merge(history_as_of, on="order_book_id", how="left")
    snapshot_inputs = snapshot_inputs.merge(floor_inputs, on="order_book_id", how="left")
    # effective_conversion_price / inferred_stock_price / par_value_used 这三列是定价主轴：
    # 转股价决定转股比例，平价与转股价一起决定反推正股价，面值则统一缩放口径。
    snapshot_inputs["effective_conversion_price"] = snapshot_inputs["effective_conversion_price"].combine_first(snapshot["latest_conversion_price"])
    snapshot_inputs["par_value_used"] = snapshot_inputs["par_value"].replace(0, np.nan).fillna(100.0)
    snapshot_inputs["inferred_stock_price"] = snapshot_inputs["inferred_stock_price"].combine_first(
        snapshot_inputs["conversion_value"] * snapshot_inputs["effective_conversion_price"] / snapshot_inputs["par_value_used"]
    )
    snapshot_inputs["hist_vol_90d_pct"] = snapshot_inputs["hist_vol_90d_pct"].combine_first(snapshot_inputs["hist_vol_90d"] * 100)
    snapshot_inputs["iv_pct"] = snapshot_inputs["iv_pct"].combine_first(snapshot_inputs["iv"] * 100)
    snapshot_inputs["conversion_ratio"] = snapshot_inputs["par_value_used"] / snapshot_inputs["effective_conversion_price"]
    snapshot_inputs["delta_pct"] = snapshot_inputs["delta"] * 100
    # BS 股性腿是 MR(HV90) / MR(IV) 的直接组成部分，同时也用于给树法 / LSM 提供
    # 一个更轻量的对照口径，方便解释“完整模型值”和“简化股性腿”之间的差异。
    snapshot_inputs["bs_call_per_share_hist"] = black_scholes_call_value(
        snapshot_inputs["inferred_stock_price"],
        snapshot_inputs["effective_conversion_price"],
        snapshot_inputs["years_to_maturity_model"],
        pricing_config.risk_free_rate,
        snapshot_inputs["hist_vol_90d"],
    )
    snapshot_inputs["bs_call_per_share_iv"] = black_scholes_call_value(
        snapshot_inputs["inferred_stock_price"],
        snapshot_inputs["effective_conversion_price"],
        snapshot_inputs["years_to_maturity_model"],
        pricing_config.risk_free_rate,
        snapshot_inputs["iv"],
    )
    snapshot_inputs["bs_equity_value_hist"] = snapshot_inputs["conversion_ratio"] * snapshot_inputs["bs_call_per_share_hist"]
    snapshot_inputs["bs_equity_value_iv"] = snapshot_inputs["conversion_ratio"] * snapshot_inputs["bs_call_per_share_iv"]
    # active_volatility 是后续树法 / LSM 的统一入口，页面切换波动率口径时只需要改这一列。
    snapshot_inputs["active_volatility"], vol_source_label = _select_active_volatility(snapshot_inputs, pricing_config)
    snapshot_inputs["active_volatility_pct"] = snapshot_inputs["active_volatility"] * 100
    return {
        "snapshot": snapshot,
        "inputs": snapshot_inputs,
        "history_window": history_window,
        "floor_cross_section": floor_cross_section,
        "vol_source_label": vol_source_label,
        "requested_as_of_date": requested_as_of_date,
        "pricing_input_date": pricing_input_date,
    }


def run_mr_proxy_pricer(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    analysis_config: AnalysisConfig,
    pricing_config: PricingKernelConfig | None = None,
) -> dict[str, pd.DataFrame]:
    """运行 MR 报表口径的定价内核。

    这是“全市场模式”入口：

    1. 先构建统一 snapshot_inputs。
    2. 再对每只券分别跑树法与 LSM。
    3. 最后把树法、LSM、MR(HV90)、MR(IV) 四套口径整理成页面可直接渲染的
       cross_section / history / diagnostics。

    注意这里返回的 MR(HV90) 与 MR(IV) 是“债性锚 + BS 股性腿”的代理口径，
    主要用于快速横向比较；真正显式纳入条款最优决策的是树法与 LSM。
    """
    pricing_config = pricing_config or PricingKernelConfig()
    state = _build_pricing_state(panel, data_path, as_of_date, analysis_config, pricing_config)
    snapshot_inputs = state["inputs"]
    history_window = state["history_window"]
    vol_source_label = str(state["vol_source_label"])

    if snapshot_inputs.empty:
        empty = pd.DataFrame()
        return {
            "summary": empty,
            "assumptions": empty,
            "cross_section": empty,
            "history": empty,
            "diagnostics": empty,
            "requested_as_of_date": state.get("requested_as_of_date"),
            "pricing_input_date": state.get("pricing_input_date"),
        }

    # 全市场模式的主要耗时在这里：逐券运行树法与 LSM，因此页面层才需要“单券优先”模式。
    tree_results = snapshot_inputs.apply(
        lambda row: pd.Series(_run_tree_proxy_for_row(row, pricing_config, float(row["active_volatility"]))),
        axis=1,
    )
    lsm_results = snapshot_inputs.apply(
        lambda row: pd.Series(_run_lsm_proxy_for_row(row, pricing_config, float(row["active_volatility"]))),
        axis=1,
    )
    snapshot_inputs = pd.concat(
        [snapshot_inputs.reset_index(drop=True), tree_results.reset_index(drop=True), lsm_results.reset_index(drop=True)],
        axis=1,
    )

    # cross_section 是页面最核心的横截面结果表：后续散点图、低估表、单券选择器都依赖它。
    cross_section = snapshot_inputs[
        [
            "order_book_id",
            "symbol",
            "latest_credit",
            "industry_name",
            "current_dirty_price",
            "bond_floor",
            "discount_factor_pct",
            "effective_conversion_price",
            "inferred_stock_price",
            "hist_vol_90d_pct",
            "iv_pct",
            "active_volatility_pct",
            "delta_pct",
            "conversion_ratio",
            "years_to_maturity_model",
            "bs_equity_value_hist",
            "bs_equity_value_iv",
            "tree_equity_value",
            "tree_theoretical_value",
            "tree_pricing_gap_pct",
            "tree_root_action",
            "lsm_equity_value",
            "lsm_theoretical_value",
            "lsm_pricing_gap_pct",
            "lsm_root_action",
            "tree_oas_proxy_bp",
            "tree_debt_anchor",
            "tree_debt_anchor_source",
            "tree_reset_candidate_count",
            "tree_reset_floor_strike",
            "tree_reset_strike",
            "lsm_reset_candidate_count",
            "lsm_reset_floor_strike",
            "lsm_reset_strike",
            "remaining_size_billion_current",
            "years_to_maturity_display",
        ]
    ].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "latest_credit": "最新评级",
            "industry_name": "行业",
            "current_dirty_price": "当前全价",
            "bond_floor": "覆盖现金流现值",
            "discount_factor_pct": "标准贴现率(%)",
            "effective_conversion_price": "模型转股价",
            "inferred_stock_price": "反推正股价格",
            "hist_vol_90d_pct": "HV90(%)",
            "iv_pct": "指标IV(%)",
            "active_volatility_pct": "执行波动率(%)",
            "delta_pct": "Delta(%)",
            "conversion_ratio": "转股比例",
            "years_to_maturity_model": "模型剩余年限",
            "bs_equity_value_hist": "BS股性价值(HV90)",
            "bs_equity_value_iv": "BS股性价值(IV)",
            "tree_equity_value": "树股性价值",
            "tree_theoretical_value": "树理论价格",
            "tree_pricing_gap_pct": "树定价偏离(%)",
            "tree_root_action": "树根节点动作",
            "lsm_equity_value": "LSM股性价值",
            "lsm_theoretical_value": "LSM理论价格",
            "lsm_pricing_gap_pct": "LSM定价偏离(%)",
            "lsm_root_action": "LSM主导动作",
            "tree_oas_proxy_bp": "树OAS代理(bp)",
            "tree_debt_anchor": "树债性锚",
            "tree_debt_anchor_source": "债性锚来源",
            "tree_reset_candidate_count": "下修候选数",
            "tree_reset_floor_strike": "下修候选下界",
            "tree_reset_strike": "选中下修转股价",
            "lsm_reset_candidate_count": "LSM下修候选数",
            "lsm_reset_floor_strike": "LSM下修候选下界",
            "lsm_reset_strike": "LSM选中下修转股价",
            "remaining_size_billion_current": "剩余规模(亿元)",
            "years_to_maturity_display": "剩余年限",
        }
    )
    cross_section["执行波动率来源"] = vol_source_label
    cross_section["市场股性价值"] = cross_section["当前全价"] - cross_section["树债性锚"]
    cross_section["MR理论价格(HV90)"] = cross_section["树债性锚"] + cross_section["BS股性价值(HV90)"]
    cross_section["MR理论价格(IV)"] = cross_section["树债性锚"] + cross_section["BS股性价值(IV)"]
    cross_section["HV90股性偏离"] = cross_section["市场股性价值"] - cross_section["BS股性价值(HV90)"]
    cross_section["IV股性偏离"] = cross_section["市场股性价值"] - cross_section["BS股性价值(IV)"]
    cross_section["HV90定价偏离(%)"] = (cross_section["当前全价"] / cross_section["MR理论价格(HV90)"] - 1) * 100
    cross_section["IV定价偏离(%)"] = (cross_section["当前全价"] / cross_section["MR理论价格(IV)"] - 1) * 100
    cross_section["债性占比(树)"] = cross_section["树债性锚"] / cross_section["树理论价格"]
    cross_section["股性占比(树)"] = cross_section["树股性价值"] / cross_section["树理论价格"]
    cross_section["树LSM价差"] = cross_section["树理论价格"] - cross_section["LSM理论价格"]
    cross_section["树LSM价差(%)"] = cross_section["树LSM价差"] / cross_section["树理论价格"] * 100
    cross_section = cross_section.sort_values(["树定价偏离(%)", "树OAS代理(bp)"], ascending=[True, False]).reset_index(drop=True)

    tree_sample = cross_section[cross_section["树理论价格"].notna()].copy()
    lsm_sample = cross_section[cross_section["LSM理论价格"].notna()].copy()
    summary = pd.DataFrame(
        {
            "指标": [
                "样本券数",
                "有债底覆盖券数",
                "有树模型券数",
                "执行波动率来源",
                "平均执行波动率(%)",
                "平均树理论价格",
                "平均树定价偏离(%)",
                "平均LSM理论价格",
                "平均LSM定价偏离(%)",
                "平均树LSM价差",
                "树口径低估只数",
                "树口径高估只数",
            ],
            "数值": [
                int(cross_section["转债代码"].nunique()),
                int(cross_section["覆盖现金流现值"].notna().sum()),
                int(cross_section["树理论价格"].notna().sum()),
                vol_source_label,
                round(cross_section["执行波动率(%)"].mean(), 2),
                round(cross_section["树理论价格"].mean(), 2),
                round(tree_sample["树定价偏离(%)"].mean(), 2),
                round(cross_section["LSM理论价格"].mean(), 2),
                round(lsm_sample["LSM定价偏离(%)"].mean(), 2),
                round(cross_section["树LSM价差"].mean(), 2),
                int((tree_sample["树定价偏离(%)"] < 0).sum()),
                int((tree_sample["树定价偏离(%)"] > 0).sum()),
            ],
        }
    )
    assumptions = pd.DataFrame(
        {
            "参数": [
                "定价路径",
                "无风险利率",
                "Recovery Rate",
                "树步数",
                "执行波动率口径",
                "LSM路径数",
                "OAS口径",
                "下修代理",
                "债底口径",
            ],
            "取值": [
                "二叉树回溯 + 转股/回售/赎回/下修比较",
                f"{pricing_config.risk_free_rate * 100:.2f}%",
                f"{pricing_config.recovery_rate * 100:.0f}%",
                str(pricing_config.step_count),
                vol_source_label if pricing_config.volatility_source != "manual" else f"手动 {pricing_config.manual_volatility:.2f}%",
                str(pricing_config.lsm_path_count),
                "标准贴现率 - 无风险利率",
                f"树法用子树择优；LSM 用 continuation 回归外推候选 K。最低候选 = min(K, {pricing_config.reset_conversion_premium_ratio * 100:.0f}% * max(reset_trigger_price, 节点股价, {pricing_config.reset_reference_window_days}日均价))",
                "coverage cashflow PV，缺失时回退指标纯债价值",
            ],
        }
    )

    history = history_window.copy()
    history["当前全价"] = history["dirty_price_basis"]
    history["输入平价偏离(%)"] = (history["inferred_stock_price"] / history["effective_conversion_price"] - 1) * 100
    history["波动率差(%)"] = history["hist_vol_90d_pct"] - history["iv_pct"]
    history = history[
        [
            "order_book_id",
            "symbol",
            "date",
            "effective_conversion_price",
            "inferred_stock_price",
            "hist_vol_90d_pct",
            "iv_pct",
            "当前全价",
            "pure_bond_value",
            "market_equity_value_proxy",
            "bs_equity_value_hist",
            "bs_equity_value_iv",
            "proxy_theoretical_value_hist",
            "proxy_theoretical_value_iv",
            "pricing_gap_hist_pct",
            "pricing_gap_iv_pct",
            "输入平价偏离(%)",
            "波动率差(%)",
        ]
    ].rename(
        columns={
            "order_book_id": "转债代码",
            "symbol": "转债简称",
            "effective_conversion_price": "模型转股价",
            "inferred_stock_price": "反推正股价格",
            "hist_vol_90d_pct": "HV90(%)",
            "iv_pct": "指标IV(%)",
            "pure_bond_value": "指标纯债价值",
            "market_equity_value_proxy": "市场股性价值代理",
            "bs_equity_value_hist": "BS股性价值(HV90)",
            "bs_equity_value_iv": "BS股性价值(IV)",
            "proxy_theoretical_value_hist": "历史代理理论价(HV90)",
            "proxy_theoretical_value_iv": "历史代理理论价(IV)",
            "pricing_gap_hist_pct": "历史HV90定价偏离(%)",
            "pricing_gap_iv_pct": "历史IV定价偏离(%)",
        }
    )

    # diagnostics 只保留页面解读最需要的字段，避免前端直接承受整张 snapshot_inputs 的复杂度。
    diagnostics = cross_section[
        [
            "转债代码",
            "转债简称",
            "当前全价",
            "覆盖现金流现值",
            "市场股性价值",
            "树债性锚",
            "树股性价值",
            "树理论价格",
            "树定价偏离(%)",
            "树根节点动作",
            "LSM股性价值",
            "LSM理论价格",
            "LSM定价偏离(%)",
            "LSM主导动作",
            "树LSM价差",
            "树LSM价差(%)",
            "下修候选数",
            "下修候选下界",
            "选中下修转股价",
            "LSM下修候选数",
            "LSM下修候选下界",
            "LSM选中下修转股价",
            "债性占比(树)",
            "股性占比(树)",
            "执行波动率(%)",
            "执行波动率来源",
            "债性锚来源",
        ]
    ].copy()
    diagnostics["理论价缺口"] = diagnostics["当前全价"] - diagnostics["树理论价格"]
    diagnostics["股性解释率(树)"] = diagnostics["树股性价值"] / diagnostics["市场股性价值"]
    diagnostics = diagnostics.round(4)

    return {
        "summary": summary,
        "assumptions": assumptions,
        "cross_section": cross_section.round(2),
        "history": history.round(4),
        "diagnostics": diagnostics.round(4),
        "requested_as_of_date": state.get("requested_as_of_date"),
        "pricing_input_date": state.get("pricing_input_date"),
    }


def run_mr_single_bond_detail(
    panel: pd.DataFrame,
    data_path: str,
    as_of_date: pd.Timestamp,
    analysis_config: AnalysisConfig,
    pricing_config: PricingKernelConfig,
    selected_code: str,
) -> dict[str, pd.DataFrame]:
    """返回单券树定价细节、反解结果和敏感性分析。

    这是“单券优先模式”入口。与 run_mr_proxy_pricer 的区别在于：

    1. 仍然复用同一套 _build_pricing_state，保证口径一致。
    2. 只对 selected_code 这一只券运行树法 / LSM，而不是整张截面逐券循环。
    3. 额外组装 summary_row、history、diagnostics，确保页面在不跑全市场报表时
       仍能展示方法对比、历史轨迹和诊断信息。
    """
    state = _build_pricing_state(panel, data_path, as_of_date, analysis_config, pricing_config)
    snapshot_inputs = state["inputs"]
    history_window = state.get("history_window", pd.DataFrame())
    vol_source_label = str(state["vol_source_label"])
    if snapshot_inputs.empty:
        empty = pd.DataFrame()
        return {
            "inputs": empty,
            "calibration": empty,
            "lattice": empty,
            "sensitivity": empty,
            "summary_row": empty,
            "history": empty,
            "diagnostics": empty,
            "requested_as_of_date": state.get("requested_as_of_date"),
            "pricing_input_date": state.get("pricing_input_date"),
        }

    selected_row = snapshot_inputs[snapshot_inputs["order_book_id"] == selected_code]
    if selected_row.empty:
        empty = pd.DataFrame()
        return {
            "inputs": empty,
            "calibration": empty,
            "lattice": empty,
            "sensitivity": empty,
            "summary_row": empty,
            "history": empty,
            "diagnostics": empty,
            "requested_as_of_date": state.get("requested_as_of_date"),
            "pricing_input_date": state.get("pricing_input_date"),
        }

    row = selected_row.iloc[0].copy()
    # 单券模式只计算当前选中样本，因此这里之后的树法 / LSM / 隐含参数都是单券级结果。
    active_volatility = float(row.get("active_volatility", np.nan))
    tree_result = _run_tree_state_detail_for_row(row, pricing_config, active_volatility, store_levels=min(8, max(4, pricing_config.step_count // 20)))
    lsm_result = _run_lsm_proxy_for_row(row, pricing_config, active_volatility)
    implied_volatility = _solve_implied_volatility(row, pricing_config, float(row.get("current_dirty_price", np.nan)))
    implied_oas_bp = _solve_implied_oas(row, pricing_config, float(row.get("current_dirty_price", np.nan)), active_volatility)
    sensitivity = _build_sensitivity_table(row, pricing_config, active_volatility)
    tree_reset_strike = tree_result.get("tree_reset_strike", np.nan)
    if tree_reset_strike is None:
        tree_reset_strike = np.nan
    lsm_reset_strike = lsm_result.get("lsm_reset_strike", np.nan)
    if lsm_reset_strike is None:
        lsm_reset_strike = np.nan

    inputs = pd.DataFrame(
        {
            "输入项": [
                "当前全价",
                "覆盖现金流现值",
                "债性锚来源",
                "反推正股价格",
                "模型转股价",
                "转股比例",
                f"下修参考股价({pricing_config.reset_reference_window_days}日)",
                "执行波动率(%)",
                "执行波动率来源",
                "无风险利率(%)",
                "树步数",
                "LSM路径数",
                "树根节点动作",
                "LSM主导动作",
                "下修候选数",
                "下修候选下界",
                "选中下修转股价",
                "赎回窗口命中日",
                "回售窗口命中日",
                "下修窗口命中日",
            ],
            "数值": [
                row.get("current_dirty_price", np.nan),
                tree_result.get("tree_debt_anchor", row.get("bond_floor", np.nan)),
                tree_result.get("tree_debt_anchor_source", "-"),
                row.get("inferred_stock_price", np.nan),
                row.get("effective_conversion_price", np.nan),
                row.get("conversion_ratio", np.nan),
                row.get("reset_reference_stock_price", np.nan),
                active_volatility * 100 if np.isfinite(active_volatility) else np.nan,
                vol_source_label,
                pricing_config.risk_free_rate * 100,
                pricing_config.step_count,
                pricing_config.lsm_path_count,
                tree_result["tree_root_action"],
                lsm_result["lsm_root_action"],
                tree_result.get("tree_reset_candidate_count", 0),
                tree_result.get("tree_reset_floor_strike", np.nan),
                tree_reset_strike,
                row.get("call_qualified_days", np.nan),
                row.get("put_qualified_days", np.nan),
                row.get("conversion_price_reset_qualified_days", np.nan),
            ],
        }
    )

    calibration = pd.DataFrame(
        {
            "校准项": ["树理论价格", "树定价偏离(%)", "LSM理论价格", "LSM定价偏离(%)", "树LSM价差", "隐含波动率(%)", "隐含OAS(bp)", "树OAS代理(bp)", "下修抬升(元)", "下修抬升(%)"],
            "数值": [
                tree_result["tree_theoretical_value"],
                tree_result["tree_pricing_gap_pct"],
                lsm_result["lsm_theoretical_value"],
                lsm_result["lsm_pricing_gap_pct"],
                tree_result["tree_theoretical_value"] - lsm_result["lsm_theoretical_value"]
                if np.isfinite(tree_result["tree_theoretical_value"]) and np.isfinite(lsm_result["lsm_theoretical_value"])
                else np.nan,
                implied_volatility * 100 if np.isfinite(implied_volatility) else np.nan,
                implied_oas_bp,
                tree_result["tree_oas_proxy_bp"],
                row.get("effective_conversion_price", np.nan) - tree_reset_strike,
                (1 - tree_reset_strike / row.get("effective_conversion_price", np.nan)) * 100
                if np.isfinite(tree_reset_strike) and np.isfinite(row.get("effective_conversion_price", np.nan)) and row.get("effective_conversion_price", np.nan) > 0
                else np.nan,
            ],
        }
    ).round(4)

    summary_row = pd.DataFrame(
        [
            {
                "转债代码": row.get("order_book_id"),
                "转债简称": row.get("symbol"),
                "最新评级": row.get("latest_credit"),
                "行业": row.get("industry_name"),
                "当前全价": row.get("current_dirty_price", np.nan),
                "覆盖现金流现值": row.get("bond_floor", np.nan),
                "标准贴现率(%)": row.get("discount_factor_pct", np.nan),
                "模型转股价": row.get("effective_conversion_price", np.nan),
                "反推正股价格": row.get("inferred_stock_price", np.nan),
                "HV90(%)": row.get("hist_vol_90d_pct", np.nan),
                "指标IV(%)": row.get("iv_pct", np.nan),
                "执行波动率(%)": row.get("active_volatility_pct", np.nan),
                "执行波动率来源": vol_source_label,
                "转股比例": row.get("conversion_ratio", np.nan),
                "树债性锚": tree_result.get("tree_debt_anchor", row.get("bond_floor", np.nan)),
                "债性锚来源": tree_result.get("tree_debt_anchor_source", "-"),
                "树股性价值": tree_result.get("tree_equity_value", np.nan),
                "树理论价格": tree_result.get("tree_theoretical_value", np.nan),
                "树定价偏离(%)": tree_result.get("tree_pricing_gap_pct", np.nan),
                "树根节点动作": tree_result.get("tree_root_action", "-"),
                "LSM股性价值": lsm_result.get("lsm_equity_value", np.nan),
                "LSM理论价格": lsm_result.get("lsm_theoretical_value", np.nan),
                "LSM定价偏离(%)": lsm_result.get("lsm_pricing_gap_pct", np.nan),
                "LSM主导动作": lsm_result.get("lsm_root_action", "-"),
                "BS股性价值(HV90)": row.get("bs_equity_value_hist", np.nan),
                "BS股性价值(IV)": row.get("bs_equity_value_iv", np.nan),
                "剩余规模(亿元)": row.get("remaining_size_billion_current", np.nan),
                "剩余年限": row.get("years_to_maturity_display", np.nan),
                "树OAS代理(bp)": tree_result.get("tree_oas_proxy_bp", np.nan),
                "下修候选数": tree_result.get("tree_reset_candidate_count", 0),
                "下修候选下界": tree_result.get("tree_reset_floor_strike", np.nan),
                "选中下修转股价": tree_reset_strike,
                "LSM下修候选数": lsm_result.get("lsm_reset_candidate_count", 0),
                "LSM下修候选下界": lsm_result.get("lsm_reset_floor_strike", np.nan),
                "LSM选中下修转股价": lsm_reset_strike,
            }
        ]
    )
    # summary_row 是“单券版 cross_section”：先放直接输入与模型主结果，再向下追加
    # 面向页面解释的派生指标。这样后续 diagnostics/history 只需要裁剪，不必重算。
    summary_row["市场股性价值"] = summary_row["当前全价"] - summary_row["树债性锚"]
    summary_row["MR理论价格(HV90)"] = summary_row["树债性锚"] + summary_row["BS股性价值(HV90)"]
    summary_row["MR理论价格(IV)"] = summary_row["树债性锚"] + summary_row["BS股性价值(IV)"]
    summary_row["HV90定价偏离(%)"] = (summary_row["当前全价"] / summary_row["MR理论价格(HV90)"] - 1) * 100
    summary_row["IV定价偏离(%)"] = (summary_row["当前全价"] / summary_row["MR理论价格(IV)"] - 1) * 100
    summary_row["债性占比(树)"] = summary_row["树债性锚"] / summary_row["树理论价格"]
    summary_row["股性占比(树)"] = summary_row["树股性价值"] / summary_row["树理论价格"]
    summary_row["树LSM价差"] = summary_row["树理论价格"] - summary_row["LSM理论价格"]
    summary_row["树LSM价差(%)"] = summary_row["树LSM价差"] / summary_row["树理论价格"] * 100
    summary_row["理论价缺口"] = summary_row["当前全价"] - summary_row["树理论价格"]
    summary_row["股性解释率(树)"] = summary_row["树股性价值"] / summary_row["市场股性价值"]
    summary_row = summary_row.round(4)

    history = pd.DataFrame()
    if not history_window.empty:
        selected_history = history_window[history_window["order_book_id"] == selected_code].copy()
        if not selected_history.empty:
            selected_history["当前全价"] = selected_history["dirty_price_basis"]
            selected_history["输入平价偏离(%)"] = (selected_history["inferred_stock_price"] / selected_history["effective_conversion_price"] - 1) * 100
            selected_history["波动率差(%)"] = selected_history["hist_vol_90d_pct"] - selected_history["iv_pct"]
            history = selected_history[
                [
                    "order_book_id",
                    "symbol",
                    "date",
                    "effective_conversion_price",
                    "inferred_stock_price",
                    "hist_vol_90d_pct",
                    "iv_pct",
                    "当前全价",
                    "pure_bond_value",
                    "market_equity_value_proxy",
                    "bs_equity_value_hist",
                    "bs_equity_value_iv",
                    "proxy_theoretical_value_hist",
                    "proxy_theoretical_value_iv",
                    "pricing_gap_hist_pct",
                    "pricing_gap_iv_pct",
                    "输入平价偏离(%)",
                    "波动率差(%)",
                ]
            ].rename(
                columns={
                    "order_book_id": "转债代码",
                    "symbol": "转债简称",
                    "effective_conversion_price": "模型转股价",
                    "inferred_stock_price": "反推正股价格",
                    "hist_vol_90d_pct": "HV90(%)",
                    "iv_pct": "指标IV(%)",
                    "pure_bond_value": "指标纯债价值",
                    "market_equity_value_proxy": "市场股性价值代理",
                    "bs_equity_value_hist": "BS股性价值(HV90)",
                    "bs_equity_value_iv": "BS股性价值(IV)",
                    "proxy_theoretical_value_hist": "历史代理理论价(HV90)",
                    "proxy_theoretical_value_iv": "历史代理理论价(IV)",
                    "pricing_gap_hist_pct": "历史HV90定价偏离(%)",
                    "pricing_gap_iv_pct": "历史IV定价偏离(%)",
                }
            ).round(4)

    diagnostics = summary_row[
        [
            "转债代码",
            "转债简称",
            "当前全价",
            "覆盖现金流现值",
            "市场股性价值",
            "树债性锚",
            "树股性价值",
            "树理论价格",
            "树定价偏离(%)",
            "树根节点动作",
            "LSM股性价值",
            "LSM理论价格",
            "LSM定价偏离(%)",
            "LSM主导动作",
            "树LSM价差",
            "树LSM价差(%)",
            "下修候选数",
            "下修候选下界",
            "选中下修转股价",
            "LSM下修候选数",
            "LSM下修候选下界",
            "LSM选中下修转股价",
            "债性占比(树)",
            "股性占比(树)",
            "执行波动率(%)",
            "执行波动率来源",
            "债性锚来源",
            "理论价缺口",
            "股性解释率(树)",
        ]
    ].copy()

    lattice = tree_result["tree_lattice"].copy()
    if not lattice.empty:
        lattice = lattice.round(4)
    nodes = tree_result["tree_nodes"].copy()
    if not nodes.empty:
        nodes = nodes.round(4)
    edges = tree_result["tree_edges"].copy()
    if not edges.empty:
        edges = edges.round(4)
    path_nodes = tree_result["tree_path_nodes"].copy()
    if not path_nodes.empty:
        path_nodes = path_nodes.round(4)
    path_edges = tree_result["tree_path_edges"].copy()
    if not path_edges.empty:
        path_edges = path_edges.round(4)
    path_decomposition = tree_result.get("tree_path_decomposition", pd.DataFrame()).copy()
    if not path_decomposition.empty:
        path_decomposition = path_decomposition.round(4)
    trigger_timeline = tree_result["trigger_timeline"].copy()
    if not trigger_timeline.empty:
        trigger_timeline = trigger_timeline.round(4)

    return {
        "inputs": inputs,
        "calibration": calibration,
        "summary_row": summary_row,
        "history": history,
        "diagnostics": diagnostics,
        "lattice": lattice,
        "nodes": nodes,
        "edges": edges,
        "path_nodes": path_nodes,
        "path_edges": path_edges,
        "path_decomposition": path_decomposition,
        "trigger_timeline": trigger_timeline,
        "sensitivity": sensitivity.round(4),
        "requested_as_of_date": state.get("requested_as_of_date"),
        "pricing_input_date": state.get("pricing_input_date"),
    }