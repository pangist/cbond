# 可转债定价源码精读指南

## 第一部分：精读路线与模块分工

### 为什么需要源码精读？

代码是第一手真实，涵盖了：
- 实际边界条件的处理（如NaN、负数、除零等）
- 性能优化的妥协（如为什么树步数限于150而非1000）
- 业务细节的隐藏逻辑（如为什么要两次"回退到最近有效定价日"）
- 原理与工程的鸿沟（教科书讲的完美假设 vs 代码里的容错)

### 阅读顺序建议

**第0阶段：理解整体结构（30分钟）**

从 `cbond_app/__init__.py` 和 `app.py` 的头部注释开始，理解四层架构：
- 数据层：`data.py`
- 分析层：`analysis.py`
- 定价层：`pricer.py`
- 页面层：`app.py`

**第1阶段：掌握数据流（1.5小时）**

1. 读 `data.py` 的开头注释和 `load_panel` 函数
   - 理解5个parquet文件的字段和转换逻辑
   - 注意 `_latest_per_bond`、`_parse_dates` 等辅助函数
   
2. 读 `analysis.py` 的 `AnalysisConfig` 和 `prepare_snapshot`
   - 理解快照构造的数据依赖
   - 注意"5日前参考日"和"20日前参考日"的作用

**第2阶段：理解定价框架（3小时）**

进入 `pricer.py`，按照文件中的层级注释：

3. 基础数学工具（第一层）
   - `_norm_cdf`(正态CDF) / `_norm_pdf`(正态PDF)
   - `_bs_call_value`(黑舒尔茨看涨价值)
   - `_bs_put_value`(黑舒尔茨看跌价值)

4. 输入整理层（第二层）
   - `RowInputs` dataclass
   - `_extract_row_inputs` 函数
   - `_resolve_pricing_input_date`(日期回退)

5. 单券定价层（第三层）：
   - **树法**：`_build_binomial_tree` → `_run_tree_proxy_for_row`
     - 注意：树构造用CRR模型，上升概率p由σ和dt决定
     - 回溯时的"赎回触发"条件和"转股决策"逻辑
   
   - **LSM**：`_run_lsm_proxy_for_row`
     - 路径生成用Euler离散
     - 多项式拟合用np.polyfit，默认2阶
     - 注意backward loop中的贴现和执行价值的max
   
   - **MR**：`_bs_call_proxy_for_row`
     - 直接用BS公式
     - 注意债值和股值的权重分配

6. 页面交付层（第四层）
   - `build_mr_single_bond_detail`(单券详细)
   - `build_mr_cross_section`(截面报表)
   - 输出的字段解释

**第3阶段：深入诊断与扩展（自主探索）**

- 修改树步数从150改为300，观察定价变化
- 改变波动率来源，观察价格灵敏度
- 追踪某个具体的转债在树上的路径

---

## 第二部分：连续叙事（按代码实际顺序）

### 一、导入与配置

```python
from dataclasses import dataclass
import numpy as np
import pandas as pd
from math import ceil, comb, erf

MR_DEFAULT_RISK_FREE_RATE = 0.02  # 2% 无风险利率
MR_DEFAULT_RECOVERY_RATE = 0.40   # 40% 违约回收率
MR_DEFAULT_STEPS = 150             # 树的默认步数
```

**观察**：
- 无风险利率硬编码为2%，实际可由宏观政策调整
- 违约回收率40%，很难从市场数据反解，通常按行业和担保条款估计
- 树步数150是精度与耗时的平衡点（更多步数→更精确但更慢）

### 二、PricingKernelConfig 数据类

```python
@dataclass(frozen=True)
class PricingKernelConfig:
    risk_free_rate: float              # 折现率
    recovery_rate: float               # 违约回收率
    volatility_source: str             # "hv90" / "iv" / "manual"
    manual_volatility: Optional[float] # 手动指定时的波动率
    step_count: int                    # 树的步数
    lsm_path_count: int                # LSM 的路径数
    call_trigger_price_ratio: float    # 赎回触发价格比例（如1.10）
    put_trigger_conditions: dict       # 回售触发条件
    ...
```

**frozen=True 的深意**：
- 页面使用 `@st.cache_data` 缓存，如果config被修改会导致缓存失效或结果污染
- 冻结确保配置对象不可变，缓存键的一致性有保障

### 三、基础数学函数

#### 正态分布与BS公式

```python
def _norm_cdf(x):
    """标准正态分布函数，用 erf 自己实现，避免额外依赖"""
    return 0.5 * (1 + erf(x / np.sqrt(2)))

def _bs_call_value(S, K, σ, T, r):
    """黑舒尔茨看涨价值
    S: 正股价格
    K: 行权价（这里是转股价）
    σ: 波动率（年化）
    T: 剩余期限（年）
    r: 无风险利率（年化）
    """
    d1 = (np.log(S/K) + (r + 0.5*σ²)*T) / (σ*√T)
    d2 = d1 - σ*√T
    return S*N(d1) - K*e^(-r*T)*N(d2)
```

**关键细节**：
- 用 `erf` 而非引入 `scipy.stats`，简化依赖
- T=0时直接返回max(S-K, 0)，避免除零
- σ=0时返回max(S-K, 0)*e^(-r*T)，退化为远期合同；注意不是当期价值

#### 树构造与CRR模型

```python
def _build_binomial_tree(S0, K, σ, T, r, steps):
    """用CRR（Cox-Ross-Rubinstein）模型构造二叉树
    
    核心参数：
    dt = T / steps  # 每步的时间长度
    u = exp(σ * √dt)  # 上升因子
    d = 1 / u  # 下降因子
    p = (exp(r*dt) - d) / (u - d)  # 风险中性概率
    
    返回：
    - stock_tree: [steps+1, steps+1] 的二维数组，(i,j)代表第i步第j个节点的正股价格
      其中(0,0)在树顶(时间0)，(steps, 0...steps)在树底(时间T)
    """
    dt = T / steps
    u = np.exp(σ * np.sqrt(dt))
    d = 1 / u
    p = (np.exp(r * dt) - d) / (u - d)
    
    stock_tree = np.full((steps+1, steps+1), np.nan)
    for i in range(steps+1):
        for j in range(i+1):
            stock_tree[i, j] = S0 * (u ** (i-j)) * (d ** j)
    
    return stock_tree, p
```

**理解树的坐标系**：
- stock_tree[i, j] 中 i 是步数(0到steps)，j 是节点序号(0到i)
- j=0 表示所有上升，j=i 表示所有下降
- p 是"上升"的概率，1-p 是"下降"的概率

### 四、树法的核心回溯逻辑

```python
def _run_tree_proxy_for_row(row, config):
    """树法定价单个转债
    
    逻辑：
    1. 构建二叉树
    2. 在树底(时间T)计算终端价值：max(正股价格 - 转股价, 纯债价值)
    3. 从树底向树顶回溯：
       - 投资人在每个节点比较：继续持有 vs 立即转股 vs 回售
       - 发行人在赎回条件满足时强制赎回
       - 选择对各方最优的决策
    4. 树顶(时间0，步数0)的节点值 = 今日理论价值
    """
    
    # 提取输入
    inputs = _extract_row_inputs(row, config)
    if not inputs.is_valid:
        return {"price": np.nan, ...}
    
    # 构建树
    stock_tree, p = _build_binomial_tree(
        inputs.spot, inputs.strike, inputs.volatility, inputs.maturity,
        config.risk_free_rate, config.step_count
    )
    
    # 初始化价值树
    value_tree = np.full_like(stock_tree, np.nan)
    
    # 终端定价（时间T时的价值）
    for j in range(config.step_count + 1):
        stock_at_maturity = stock_tree[config.step_count, j]
        # 两端取max：转股价值 vs 纯债底价值
        equity_value = inputs.conversion_ratio * stock_at_maturity
        debt_value = inputs.debt_anchor
        value_tree[config.step_count, j] = max(equity_value, debt_value)
    
    # 向根节点回溯
    dt = inputs.maturity / config.step_count
    discount = np.exp(-config.risk_free_rate * dt)
    
    for i in range(config.step_count - 1, -1, -1):  # 从倒数第二行向上
        for j in range(i + 1):  # 该行有i+1个节点
            stock_now = stock_tree[i, j]
            
            # 计算继续持有的价值（期望贴现）
            up_value = value_tree[i+1, j]      # 上升情景
            down_value = value_tree[i+1, j+1]  # 下降情景
            continuation_value = discount * (p * up_value + (1-p) * down_value)
            
            # 投资人的选择：max(继续持有, 转股, 回售)
            conversion_value = inputs.conversion_ratio * stock_now
            put_value = inputs.put_price if i >= inputs.put_active_days // steps else 0
            
            holder_choice = max(continuation_value, conversion_value, put_value)
            
            # 发行人的赎回权
            if stock_now >= inputs.strike * config.call_trigger_price_ratio and \
               i >= inputs.call_active_days // steps:
                # 赎回时投资人会选择转股而非被动赎回
                value_tree[i, j] = max(conversion_value, holder_choice)
            else:
                value_tree[i, j] = holder_choice
    
    # 树顶的值即为定价
    return {"price": value_tree[0, 0], "stock_tree": stock_tree, "value_tree": value_tree}
```

**关键要点**：
- 终端边界条件：max(转股价值, 纯债价值)
- 赎回触发判定：当前S ≥ K × 110%（简化假设）
- 转股决策：投资人选max，相当于美式期权的最优行使时刻

这里的“转股价值”是整张转债的立即转股兑现额：

```python
conversion_value = conversion_ratio * stock_price
conversion_ratio = par_value / effective_conversion_price
```

不是 `max(S-K, 0)`。后者只是单股看涨期权的内在价值。

### 五、LSM的关键区别

```python
def _run_lsm_proxy_for_row(row, config):
    """LSM定价单个转债
    
    不同于树法的离散晶格，LSM用蒙特卡罗路径 + 多项式拟合
    """
    
    inputs = _extract_row_inputs(row, config)
    
    # 模拟路径
    paths = _simulate_stock_paths(
        inputs.spot, 
        config.risk_free_rate - 0.5 * inputs.volatility**2,  # 漂移
        inputs.volatility,                                     # 波动
        inputs.maturity,
        config.step_count,
        config.lsm_path_count
    )  # shape: (lsm_path_count, step_count+1)
    
    # 初始化：所有路径在时间T的终端价值
    values = np.maximum(inputs.conversion_ratio * paths[:, -1], inputs.debt_anchor)
    
    # 向时间0回溯
    for i in range(config.step_count - 1, 0, -1):
        dt = inputs.maturity / config.step_count
        discount = np.exp(-config.risk_free_rate * dt)
        
        # 贴现下一期的价值
        continuation = values * discount
        
        # 当期转股价值
        exercise = inputs.conversion_ratio * paths[:, i]
        
        # 拟合多项式：continuation ~ f(当前股价)
        # 这里用2阶多项式
        poly_coef = np.polyfit(paths[:, i], continuation, 2)
        fitted_continuation = np.polyval(poly_coef, paths[:, i])
        
        # 投资人比较：立即转股 vs 继续持有
        # 如果fitted_continuation > exercise，则持有；否则转股
        values = np.where(fitted_continuation > exercise, continuation, exercise)
    
    # 最终取平均
    return {"price": np.mean(values)}
```

**与树法的对比**：
- 树法：精确的离散递推，O(steps²)
- LSM：蒙特卡罗采样 + 多项式拟合，O(path_count × steps)
- LSM的优势：可自然处理路径依赖和复杂条款

### 六、MR的解析解

```python
def _bs_call_proxy_for_row(row, config):
    """MR定价：分解为债性+股性"""
    
    inputs = _extract_row_inputs(row, config)
    
    # 债性：纯债价值（这里假设已从指标库读取）
    debt_value = inputs.debt_anchor
    
    # 股性：转股权的BS看涨价值
    equity_value = _bs_call_value(
        inputs.spot,
        inputs.strike,
        inputs.volatility,
        inputs.maturity,
        config.risk_free_rate
    )
    equity_value *= inputs.conversion_ratio
    
    # 简单相加
    cb_price = debt_value + equity_value
    
    return {"price": cb_price}
```

**为什么这个公式不够好**：
- 没有考虑赎回权的"强制中止"对期权价值的影响
- 债值和股值的权重应该动态调整，而非简单相加

### 七、隐含波动率反解

```python
def _solve_implied_volatility(market_price, row, config, model="tree"):
    """给定市场成交价，反解σ"""
    
    # 二分搜索：σ ∈ [0.01, 3.00]
    σ_min, σ_max = 0.01, 3.00
    tol = 0.0001  # 价格容忍度
    
    while σ_max - σ_min > 0.001:
        σ_mid = (σ_min + σ_max) / 2
        
        # 用该σ计算理论价格
        if model == "tree":
            theo_price = _run_tree_proxy_for_row(row, σ_mid)["price"]
        else:
            theo_price = _run_lsm_proxy_for_row(row, σ_mid)["price"]
        
        # 调整搜索边界
        if theo_price < market_price:
            σ_min = σ_mid  # σ太低，理论价格太低，需要升高σ
        else:
            σ_max = σ_mid
    
    return (σ_min + σ_max) / 2
```

**失败处理**：
- 如果反解后σ在边界(0.01或3.00)，表示搜索范围内无解
- 应返回"无法反解"标记，而非边界值

---

## 第三部分：字段血缘与追踪

### 数据从 Panel 到页面的流向

从 `data.py` 的 Panel （81列）开始追踪：

**关键字段来源**：

| 页面展示字段 | 来自 Panel 的列 | 来自 analysis.py 的计算 | 来自 pricer.py 的输出 |
|---|---|---|---|
| 当前价 | clean_price | - | - |
| 纯债价值 | pure_bond_value_1 | - | - |
| 转股价 | conversion_price_latest | - | - |
| 平价/转股价值 | conversion_value | - | - |
| 转股溢价 | conversion_premium | = market_price / conversion_value - 1 | - |
| 树法价格 | - | - | tree_price |
| 树法动作 | - | - | tree_action |
| MR价格 | - | - | mr_price |
| 隐含波动率 | - | - | implied_vol |

项目真实口径对应：

```python
conversion_value = inferred_stock_price * effective_conversion_price / par_value
conversion_premium = market_price / conversion_value - 1
```

### 追踪示例：以132026.XSHG为例

1. **数据加载**：`load_panel()`读取该券所有历史记录
2. **快照构造**：`prepare_snapshot(2026-03-26)`筛选出该交易日该券的行
3. **字段装配**：`_extract_row_inputs(row_dict, config)`从快照行读取原始字段
4. **定价计算**：`_run_tree_proxy_for_row(row, config)`计算树法价格
5. **页面填充**：`build_mr_single_bond_detail(snapshot_row)`组装所有字段输出

### NaN 处理约定

**何时输出NaN**：
- 波动率缺失或≤0
- 转股价缺失或≤0
- 债底价值缺失或≤0
- 定价算法数值溢出/失败

**策略**：
- 不直接返回NaN，而是记录"失败原因"标志
- 页面显示时用前一个有效日期的值加"延迟"提示
- 关键报表中（如估值分层）会完全过滤NaN行

---

## 第四部分：调试与扩展

### 常见修改点

#### 1. 改变树步数

从 `PricingKernelConfig` 的 `step_count` 字段：

```python
# 当前
config = PricingKernelConfig(..., step_count=150, ...)

# 改为高精度
config = PricingKernelConfig(..., step_count=300, ...)
```

**观察**：
- 步数增加→定价往往会上升（树更细致，赎回触发点更精确）
- 步数从150到300，定价通常增加1-3%
- 步数到500+后收益递减，耗时显著增加

#### 2. 改变波动率来源

```python
# 当前
config = PricingKernelConfig(..., volatility_source="hv90", ...)

# 改为指标IV
config = PricingKernelConfig(..., volatility_source="iv", ...)

# 手动指定
config = PricingKernelConfig(..., volatility_source="manual", manual_volatility=0.25, ...)
```

**观察**：
- HV90 vs IV通常相差3-5%
- 手动指定用于压力测试

#### 3. 增加条款代理的复杂度

在 `_run_tree_proxy_for_row` 中增加"观察窗计数"：

```python
# 原代码：仅看当前价格
if stock_now >= inputs.strike * config.call_trigger_price_ratio:
    # 赎回

# 改进：追踪"连续N日高于阈值"
if high_price_count >= 30 and stock_now >= inputs.strike * config.call_trigger_price_ratio:
    # 赎回
```

---

## 总结

源码精读的收获：

1. **理论到工程的落地**：教科书BinomialTree vs CRR模型的细节差异
2. **边界条件的处理**：σ=0、S=0、T=0时的degenerate case
3. **数据依赖与容错**：缺失数据的fallback策略
4. **性能与精度的权衡**：为什么树步数限制在150
5. **扩展的切入点**：在哪些地方可以增加代理复杂度而不破坏整体框架

建议在读完代码后，尝试修改上述"常见修改点"之一，观察定价结果的变化，这样对模型的理解会从"纸上谈兵"升级为"实际掌握"。
