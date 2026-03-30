# 可转债定价全链路案例研究：132026.XSHG

## 案例背景

**转债代码**：132026.XSHG
**转债简称**：G三峡EB2
**正股代码**：600900.XSHG
**分析日期**：2026年3月26日

**分析当日行情**：
- 转债收盘价：135.795918元
- 转股价：23.14元
- 平价/转股价值：124.192815元
- 转股溢价率：9.3428%
- 纯债价值（指标）：106.167423元

这里先固定项目口径：

```text
平价(=转股价值) = conversion_value
转股溢价率 = market_price / conversion_value - 1
```

如果需要从平价反推正股价，则使用：

```text
spot = conversion_value × conversion_price / par_value
```

对 132026.XSHG 在 2026-03-26 的真实数据，有：

```text
spot ≈ 124.192815 × 23.14 / 100 = 28.74
```

---

## 从数据到定价的完整链路

### 第一步：数据加载

```python
# data.py: load_panel() 读取该交易日全市场数据
panel = load_panel(data_path)
# panel.shape: (821737, 81)
# 行：每个(bond_id, trade_date)的组合
# 列：81个标准化字段

# 筛选出 132026.XSHG 在 2026-03-26 的一行
row_132026 = panel[(panel['order_book_id'] == '132026.XSHG') & 
                    (panel['trade_date'] == pd.Timestamp('2026-03-26'))].iloc[0]

# Panel 中的关键字段
{
    'order_book_id': '132026.XSHG',
    'date': 2026-03-26,
    'market_price': 135.795918,
    'clean_price': 135.714,
    'dirty_price': 135.795918,
    'conversion_value': 124.192815,
    'conversion_premium': 0.093428,
    'latest_conversion_price': 23.14,
    'par_value': 100.0,
    'iv': 0.368852,
    'yield_to_maturity': -0.185321,
    'pure_bond_value': 106.167423,
    ...
}
```

### 第二步：快照构造

```python
# analysis.py: prepare_snapshot(analysis_date='2026-03-26')
snapshot = prepare_snapshot(analysis_date=pd.Timestamp('2026-03-26'), 
                            snapshot_filters=AnalysisConfig())

# snapshot 是一个 DataFrame，行数为当日有效交易的可转债数(约255个)
# 对每只券，快照包含：
# - 静态信息：转债代码、发行人、到期日、初始转股价
# - 动态指标：当日价、股価、历史信息(5日前、20日前的价格)
# - 衍生指标：平价(=转股价值)、纯债价值、转股溢价率

row_132026_snapshot = snapshot[snapshot['order_book_id'] == '132026.XSHG'].iloc[0]
print(row_132026_snapshot)
```

### 第三步：定价输入装配

```python
# pricer.py: RowInputs 数据类与 _extract_row_inputs

from dataclasses import dataclass

@dataclass
class RowInputs:
    """从 Panel 行提取的定价所需参数"""
    spot: float = 28.74              # 由平价反推的正股价
    strike: float = 23.14            # 生效转股价
    maturity: float = ...            # 年化期限
    par_value: float = 100.0         # 面值
    volatility: float = ...          # HV90 或 IV
    debt_anchor: float = 106.17      # 债性锚(纯债价值或债底)
    conversion_ratio: float = 100 / 23.14
    
    current_price: float = 135.80    # 当前市场价(诊断用)
    
    # 条款相关
    call_trigger_price_ratio: float = 1.10    # 赎回触发价格比(110%)
    call_active_days: int = 369              # 赎回有效期内的天数
    
    put_trigger_conditions: bool = False     # 是否触发回售
    reset_pending: bool = False              # 是否有待行生效的下修


# 实际调用
inputs = _extract_row_inputs(row_132026_snapshot, 
                             config=PricingKernelConfig(...))

# inputs.is_valid 验证：所有关键字段非NaN、非负
assert inputs.is_valid  # True
```

### 第四步：树法定价

本节最重要的是定义：项目树法节点上比较的“立即转股价值”不是 `max(S-K, 0)`，而是：

```python
conversion_value = conversion_ratio * stock_price
conversion_ratio = par_value / effective_conversion_price
```

`max(S-K, 0)` 只适用于每股看涨期权的内在价值，不是整张转债树节点上的兑现额。

#### 4.1 树构造（CRR模型）

```python
def build_tree_for_132026():
    """构造 132026.XSHG 在定价日的二叉树"""
    
    S0 = spot       # 当前正股价（由平价反推）
    K = strike      # 生效转股价
    σ = volatility
    T = maturity
    r = 0.02        # 风险中性折现率
    steps = 150     # 树的步数
    
    # CRR 参数
    dt = T / steps = 1.465 / 150 ≈ 0.00977 (约2.5个交易日)
    u = exp(σ * √dt) = exp(0.28 * √0.00977) ≈ 1.0286  # 上升因子
    d = 1/u ≈ 0.9722                                     # 下降因子
    p = (exp(r*dt) - d) / (u - d) 
      = (exp(0.02*0.00977) - 0.9722) / (1.0286 - 0.9722)
      ≈ 0.501                                             # 上升概率
    
    # 树在时间0的根节点
    stock_tree[0, 0] = S0
    
    # 树在时间T的叶子节点
    stock_tree[150, 0] = S0 * (u^150) * (d^0)    # 全上升路径
    stock_tree[150, 150] = S0 * (u^0) * (d^150)  # 全下降路径
    stock_tree[150, 75] = S0 * (u^75) * (d^75)   # 中性路径
```

**树的形状与含义**：
- 树的宽度随步数增加：第i步有i+1个节点
- 树的高度由时间跨度（1.465年）和步数密度（每步2.5天）决定
- 树展开了152个交易日内两两正股可能的所有组合价格

#### 4.2 树的终端边界（到期日定价）

```python
# 第150步（到期日）的所有叶子节点
for j in range(151):
    S_maturity[j] = ...
    conversion_payoff = conversion_ratio * S_maturity[j]
    debt_payoff = debt_anchor
    value_tree[150, j] = max(conversion_payoff, debt_payoff)
```

**三种情景对应的到期日收益**：

| 正股到期日价格 | 立即转股价值 | 纯债价值 | 实际收益 | 情景描述 |
|---|---|---|---|---|
| 高股价情景 | conversion_ratio × S_T | 债底 | max(两者) | 转股主导 |
| 中性情景 | conversion_ratio × S_T | 债底 | max(两者) | 取决于平价与债底 |
| 低股价情景 | conversion_ratio × S_T | 债底 | 债底 | 债性保护主导 |

#### 4.3 树的回溯（最优决策）

```python
# 时刻t（距到期前dt）的某个节点(i, j)
dt = 0.00977

# 当前正股价
S_now = ...

# 下一步的两种情景的贴现期望值
discount = exp(-0.02 * dt) ≈ 0.9998
V_up = value_tree[i+1, j]          # 下一步上升情景
V_down = value_tree[i+1, j+1]      # 下一步下降情景
V_cont = discount * (0.501*V_up + 0.499*V_down)  # 继续持有的期望

# 投资人在该节点的选择
V_exercise = conversion_ratio * S_now  # 立即转股的收益
V_put = 105.0 if (某触发条件) else 0  # 回售权(通常不触发)

V_holder = max(V_cont, V_exercise, V_put)
      = max(期望,转股,回售)  # 投资人选最优

# 发行人的赎回权
if S_now >= trigger_price and i >= (某天数条件):
    # 赎回条件满足
    # 赎回时投资人转股（因为转股的所得≥赎回前的持仓价值）
    V_issuer = V_exercise
else:
    V_issuer = V_holder  # 赎回条件未满足，跟随投资人决策

value_tree[i, j] = V_issuer
```

**回溯过程的决策流树**：

```
├─ 是否满足赎回条件?
│  ├─ 是 → 发行人赎回，投资人被迫转股
│  │        Value = max(转股价值, 债底)
│  │
│  └─ 否 → 投资人自主决策
│         ├─ 比较：继续持有 vs 立即转股
│         ├─ 如果转股价值 > 继续持有价值
│         │  → 投资人转股，获得转股价值
│         │
│         └─ 否则
│            → 投资人继续持有，锁定期望价值
```

#### 4.4 树法定价结果

```python
# 树顶（时刻0）的根节点值
tree_price = value_tree[0, 0]

# 实际计算结果以项目现场运行结果为准。

# 与市场价的对比
market_price = 135.795918
差异 = (market_price - tree_price) / market_price × 100%
```

### 第五步：LSM定价

LSM 在这个项目里的核心口径与树法一致，差别只在数值方法：

```python
# 路径终端价值
terminal_value = max(conversion_ratio * S_T, debt_anchor)

# 回溯时的即时执行价值
exercise_value_t = conversion_ratio * S_t
```

也就是说，LSM 比较的是“继续持有价值”与“整张转债的立即转股兑现额”，而不是 `max(S-K, 0)` 这种单股期权内在价值。

### 第六步：MR代理定价

MR 的股性腿是“每股 BS 看涨期权价值 × 转股比例”：

```python
call_per_share = BS_Call(spot, strike, volatility, maturity, risk_free_rate)
equity_value = conversion_ratio * call_per_share
mr_price = debt_anchor + equity_value
```

因此：

- 树法/LSM 节点上比较的“立即转股价值”是 `conversion_ratio × S`
- MR 中的“股性腿”是 `conversion_ratio × BS_Call_per_share`

两者都依赖同一套 `spot / strike / conversion_ratio` 输入，但语义不同。

### 第七步：隐含波动率反解

隐含波动率反解的目标不是复述某个手工算例，而是寻找使模型理论价贴近市场价的波动率：

```python
find sigma such that model_price(sigma) ~= market_price
```

项目里：

- 树法反解基于条款代理树
- LSM 反解基于路径模拟
- 搜索区间默认是 `[0.01, 3.00]`

### 树法路径可视化

树路径页真正要看的不是某个手工写死的节点数字，而是以下四类量：

1. 当前节点股价 `S_{i,j}`
2. 继续持有价值
3. 立即转股价值 `conversion_ratio × S_{i,j}`
4. 回售、赎回、下修触发后的替代价值

因此，路径图的解释口径应该始终是：

```text
节点价值 = max(继续持有, 立即转股, 回售, 下修候选值)
赎回生效时再叠加发行人约束
```

### 树法 vs LSM 的深度对比

树法与 LSM 的本质区别在“数值实现”，不在“转股价值定义”：

- 树法：离散晶格 + Bellman 回溯
- LSM：蒙特卡洛路径 + continuation 回归
- 两者的立即转股口径都应一致，都是 `conversion_ratio × S`

### 页面输出示例

单券详情页在核心口径上应展示：

- 当前价格：`market_price`
- 平价/转股价值：`conversion_value`
- 转股溢价率：`conversion_premium_pct`
- 生效转股价：`effective_conversion_price` 或 `latest_conversion_price`
- 反推正股价格：`inferred_stock_price`

如果要和 132026.XSHG 的 2026-03-26 样本对齐，则这几个真实字段分别是：

- 市场价：135.795918
- 平价：124.192815
- 转股溢价率：9.3428%
- 转股价：23.14
- 纯债价值：106.167423

### 树路径可视化（对应 build_tree_state_detail）

在页面侧边栏呈现"树路径"页，用户可点击某个特定转债后，看到：
- 树的图形展示（根→叶的几条主要路径）
- 赎回触发点的高亮
- 转股决策点的标记
- 债底价值的下界线

---

## 总结与启示

### 案例的核心洞察

1. **核心口径必须一致**：整张转债的平价/转股价值应始终理解为 `conversion_ratio × stock_price`，不能写成单股期权的 `max(S-K, 0)`。

2. **代码主逻辑目前是正确的**：项目在树法、LSM、MR 三条线上都使用了正确的转股比例口径，问题主要出在早先重建文档时的示例文字。

3. **样例应回到真实字段**：如果引用 132026.XSHG 在 2026-03-26 的样本，应以 `market_price=135.795918`、`conversion_value=124.192815`、`conversion_premium=9.3428%`、`pure_bond_value=106.167423` 为准。

4. **案例文档更适合强调方法，不适合伪造结论**：赎回行为、信用判断、投资建议等结论必须建立在真实发行人和真实历史数据之上，否则应保持中性、示意化表述。

### 实践应用

**对资产管理者**：
- 先确认平价、转股溢价率、纯债价值三项指标是否与底层字段一致，再讨论是否高估或低估。
- 如果要做情景分析，应优先调整波动率、折现率、赎回激进度，而不是手改“转股价值”定义。
- 如果利率或信用条件变化，需要同步重估债底与权益腿，而不是只看正股方向。

**对研究员**：
- 可以把 132026 作为字段口径核对样本，但要避免把手工写的故事性结论当成事实。
- 新模型验证时，先检查 `conversion_value`、`conversion_ratio`、`inferred_stock_price` 三者是否自洽。
- 若要扩展企业特异性假设，应建立在可复现的历史样本和条款事件数据上。

---

**这个案例告诉我们**：可转债定价的关键不只是模型数值精度，而是口径统一。只要平价、转股比例、正股映射和条款触发逻辑一致，树法、LSM、MR 才有可比性；一旦把“整张转债转股价值”误写成“单股期权内在价值”，整份分析就会系统性失真。
