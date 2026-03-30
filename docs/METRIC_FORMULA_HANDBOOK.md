# 指标公式手册

## 使用方式

这份文档按“先看公式，再看解释”的顺序组织，目标是让 VS Code Markdown 预览里一眼能扫到核心公式。

推荐阅读方式：

1. 先打开 Markdown 预览。
2. 先看每节开头的块公式。
3. 再看下面的变量说明和字段速查表。

对应的页面场景说明仍保留在 [docs/PAGE_METRICS_INDEX.md](docs/PAGE_METRICS_INDEX.md)。

## 快速跳转

1. 记号与变量
2. 价格与估值
3. 规模与流动性
4. 个券收益与变化
5. 市场聚合与指数
6. 债底分析
7. 转股价事件
8. 因子回测
9. 条款监控
10. MR 定价复现

## 1. 记号与变量

### 常用记号

| 记号 | 含义 |
| --- | --- |
| $\operatorname{coalesce}(a,b)$ | 优先取 $a$，若 $a$ 为空则取 $b$ |
| $P_t$ | 第 $t$ 个交易日的统一价格口径 |
| $CV_t$ | 第 $t$ 个交易日的平价 |
| $CP_t$ | 第 $t$ 个交易日的转股溢价率 |
| $CP_t^{(\%)}$ | 第 $t$ 个交易日的转股溢价率百分比口径 |
| $r_t$ | 第 $t$ 个交易日的收益率 |
| $N_{\mathrm{sample}}$ | 当前样本券数 |
| $N_{\mathrm{covered}}$ | 有覆盖现金流现值的券数 |
| $CF_j$ | 第 $j$ 笔未来现金流 |
| $PV_j$ | 第 $j$ 笔未来现金流的现值 |
| $r_j$ | 第 $j$ 笔现金流对应的贴现率 |
| $\tau_j$ | 第 $j$ 笔现金流距离分析日的年限 |

### 百分比规则

若字段原始值是小数，则页面百分比展示统一使用：

$$
x^{(\%)} = 100 \times x
$$

## 2. 价格与估值

### 核心公式

$$
\mathrm{market\_price} = \operatorname{coalesce}(\mathrm{dirty\_price}, \mathrm{clean\_price})
$$

$$
\mathrm{dirty\_price\_basis} = \operatorname{coalesce}(\mathrm{dirty\_price}, \mathrm{clean\_price} + \mathrm{accrued\_interest})
$$

$$
\mathrm{clean\_price\_basis} = \operatorname{coalesce}(\mathrm{clean\_price}, \mathrm{dirty\_price} - \mathrm{accrued\_interest})
$$

$$
\mathrm{conversion\_premium\_pct} = 100 \times \mathrm{conversion\_premium}
$$

$$
\mathrm{pure\_bond\_premium} = \operatorname{coalesce}(\mathrm{pure\_bond\_value\_premium}, \mathrm{pure\_bond\_value\_premium\_1}, \mathrm{pure\_bond\_value\_premium\_pretax})
$$

$$
\mathrm{yield\_to\_maturity\_pct} = 100 \times \mathrm{yield\_to\_maturity}
$$

### 变量说明

- $\mathrm{market\_price}$：页面统一价格口径。
- $\mathrm{dirty\_price\_basis}$：债底分析中的全价口径。
- $\mathrm{clean\_price\_basis}$：债底分析中的净价口径。
- $CV_t$：项目里的平价字段，对应 conversion_value。
- $CP_t$：项目里的转股溢价率字段，对应 conversion_premium。

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 当前价格 | 价格原值 | market_price |
| 当前全价 | 价格原值 | dirty_price_basis |
| 当前净价 | 价格原值 | clean_price_basis |
| 平价 | 价格原值 | conversion_value |
| 转股溢价率 | 小数 | conversion_premium |
| 转股溢价率百分比 | 百分比 | conversion_premium_pct |
| 纯债价值 | 价格原值 | pure_bond_value |
| 纯债溢价率 | 小数 | pure_bond_premium |
| 纯债溢价率百分比 | 百分比 | pure_bond_premium_pct |
| 纯债 YTM | 小数 | yield_to_maturity |
| 纯债 YTM 百分比 | 百分比 | yield_to_maturity_pct |
| 双低 | 指标原值 | double_low_factor |
| 隐含波动率 | 小数 | iv |
| 隐含波动率百分比 | 百分比 | iv_pct |

## 3. 规模与流动性

### 核心公式

$$
\mathrm{remaining\_size\_billion} = \frac{\mathrm{remaining\_size}}{10^8}
$$

$$
\mathrm{issue\_size\_billion} = \frac{\mathrm{total\_issue\_size}}{10^8}
$$

$$
\mathrm{estimated\_turnover\_billion} = \frac{\operatorname{coalesce}(\mathrm{remaining\_size}, \mathrm{total\_issue\_size}) \times \operatorname{coalesce}(\mathrm{turnover\_rate}, 0)}{10^8}
$$

$$
\mathrm{unconverted\_ratio} = \frac{\operatorname{coalesce}(\mathrm{remaining\_size}, \mathrm{latest\_remaining\_amount})}{\mathrm{total\_issue\_size}}
$$

$$
\mathrm{week\_turnover\_billion} = \sum_{u=\mathrm{week\_ref}+1}^{t} \mathrm{estimated\_turnover\_billion}_u
$$

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 剩余规模 | 亿元 | remaining_size_billion |
| 发行规模 | 亿元 | issue_size_billion |
| 估算成交额 | 亿元 | estimated_turnover_billion |
| 未转股比例 | 比例 | unconverted_ratio |
| 周成交额 | 亿元 | week_turnover_billion |

## 4. 个券收益与变化

### 核心公式

$$
\mathrm{daily\_return}_t = \frac{P_t}{P_{t-1}} - 1
$$

$$
\mathrm{fwd\_return}_t = \frac{P_{t+1}}{P_t} - 1
$$

$$
\mathrm{week\_return} = \frac{\mathrm{market\_price}}{\mathrm{week\_ref\_price}} - 1
$$

$$
\mathrm{month\_return} = \frac{\mathrm{market\_price}}{\mathrm{month\_ref\_price}} - 1
$$

$$
\mathrm{week\_parity\_return} = \frac{\mathrm{conversion\_value}}{\mathrm{week\_ref\_parity}} - 1
$$

$$
\mathrm{month\_parity\_return} = \frac{\mathrm{conversion\_value}}{\mathrm{month\_ref\_parity}} - 1
$$

$$
\mathrm{week\_premium\_change} = \mathrm{conversion\_premium} - \mathrm{week\_ref\_premium}
$$

$$
\mathrm{month\_premium\_change} = \mathrm{conversion\_premium} - \mathrm{month\_ref\_premium}
$$

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 日收益 | 比例 | daily_return |
| 次日收益 | 比例 | fwd_return |
| 周度收益 | 比例 | week_return |
| 近 20 日收益 | 比例 | month_return |
| 周平价涨幅 | 比例 | week_parity_return |
| 近 20 日平价涨幅 | 比例 | month_parity_return |
| 周溢价率变化 | 小数变化值 | week_premium_change |
| 近 20 日溢价率变化 | 小数变化值 | month_premium_change |

## 5. 市场聚合与指数

### 核心公式

$$
\mathrm{bond\_count}_t = \#\{\mathrm{order\_book\_id}\}_t
$$

$$
\mathrm{avg\_price}_t = \operatorname{mean}(P_t), \quad
\mathrm{median\_price}_t = \operatorname{median}(P_t)
$$

$$
\mathrm{avg\_parity}_t = \operatorname{mean}(CV_t), \quad
\mathrm{median\_parity}_t = \operatorname{median}(CV_t)
$$

$$
\mathrm{equal\_weight\_return}_t = \operatorname{mean}(\mathrm{daily\_return}_{i,t})
$$

$$
\mathrm{weighted\_return}_t = \frac{\sum_i \mathrm{daily\_return}_{i,t} \cdot \mathrm{remaining\_size}_{i,t}}{\sum_i \mathrm{remaining\_size}_{i,t}}
$$

$$
\mathrm{equal\_weight\_index}_t = 100 \times \prod_{k \le t} (1 + \mathrm{equal\_weight\_return}_k)
$$

$$
\mathrm{weighted\_index}_t = 100 \times \prod_{k \le t} (1 + \mathrm{weighted\_return}_k)
$$

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 样本券数 | 只数 | bond_count |
| 均价 | 价格原值 | avg_price |
| 价格中位数 | 价格原值 | median_price |
| 平价均值 | 价格原值 | avg_parity |
| 平价中位数 | 价格原值 | median_parity |
| 平均转股溢价率 | 小数 | avg_premium |
| 平均纯债溢价率 | 小数 | avg_pure_bond_premium |
| 平均纯债 YTM | 小数 | avg_ytm |
| 平均双低 | 指标原值 | avg_double_low |
| 总剩余规模 | 亿元 | total_remaining_size_billion |
| 全市场估算成交额 | 亿元 | estimated_turnover_billion |
| 等权日收益 | 比例 | equal_weight_return |
| 加权日收益 | 比例 | weighted_return |
| 等权指数 | 指数点位 | equal_weight_index |
| 加权指数 | 指数点位 | weighted_index |

## 6. 债底分析

### 核心折现链路

$$
\\tau_j = \frac{\mathrm{payment\_date\_used}_j - \mathrm{as\_of\_date}}{365.25}
$$

$$
PV_j = \frac{CF_j}{\left(1 + \frac{r_j}{100}\right)^{\tau_j}}
$$

$$
\mathrm{theoretical\_bond\_floor} = \sum_j PV_j
$$

### 债底衍生指标

$$
\mathrm{dirty\_floor\_premium\_pct} = 100 \times \left(\frac{\mathrm{dirty\_price\_basis}}{\mathrm{theoretical\_bond\_floor}} - 1\right)
$$

$$
\mathrm{clean\_floor\_premium\_pct} = 100 \times \left(\frac{\mathrm{clean\_price\_basis}}{\mathrm{theoretical\_bond\_floor}} - 1\right)
$$

$$
\mathrm{dirty\_option\_value} = \mathrm{dirty\_price\_basis} - \mathrm{theoretical\_bond\_floor}
$$

$$
\mathrm{clean\_option\_value} = \mathrm{clean\_price\_basis} - \mathrm{theoretical\_bond\_floor}
$$

$$
\mathrm{indicator\_floor\_gap\_pct} = 100 \times \left(\frac{\mathrm{pure\_bond\_value}}{\mathrm{theoretical\_bond\_floor}} - 1\right)
$$

$$
\mathrm{coverage\_ratio} = 100 \times \frac{N_{\mathrm{covered}}}{N_{\mathrm{sample}}}
$$

### 变量说明

- $CF_j$：第 $j$ 笔未来现金流。
- $r_j$：对应券、对应分析日向后回溯得到的标准贴现率。
- $\tau_j$：从分析日到支付日的年限。
- $PV_j$：第 $j$ 笔现金流的现值。

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 标准贴现率 | 百分比 | discount_factor_pct |
| 应计利息 | 金额 | accrued_interest |
| 未来现金流 | 金额 | cash_flow_used |
| 支付时间 | 日期 | payment_date_used |
| 覆盖现金流现值 | 金额 | theoretical_bond_floor |
| 全价覆盖现金流溢价率 | 百分比 | dirty_floor_premium_pct |
| 净价覆盖现金流溢价率 | 百分比 | clean_floor_premium_pct |
| 全价债性拆解残差 | 金额 | dirty_option_value |
| 净价债性拆解残差 | 金额 | clean_option_value |
| 指标债底偏离 | 百分比 | indicator_floor_gap_pct |
| 现金流覆盖率 | 百分比 | 现金流覆盖率 |

## 7. 转股价事件

### 核心公式

$$
\mathrm{event\_date} = \operatorname{coalesce}(\mathrm{effective\_date}, \mathrm{info\_date})
$$

$$
\mathrm{previous\_conversion\_price} = \mathrm{shift}_1(\mathrm{conversion\_price})
$$

$$
\mathrm{future\_5d\_return\_pct} = 100 \times \left(\frac{P_{t+5}}{P_t} - 1\right)
$$

$$
\mathrm{future\_20d\_return\_pct} = 100 \times \left(\frac{P_{t+20}}{P_t} - 1\right)
$$

$$
\mathrm{future\_5d\_premium\_change\_pct} = CP_{t+5}^{(\%)} - CP_t^{(\%)}
$$

$$
\mathrm{future\_20d\_premium\_change\_pct} = CP_{t+20}^{(\%)} - CP_t^{(\%)}
$$

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 事件日期 | 日期 | event_date |
| 调整前转股价 | 价格原值 | previous_conversion_price |
| 后 5 日价格涨跌幅 | 百分比 | future_5d_return_pct |
| 后 20 日价格涨跌幅 | 百分比 | future_20d_return_pct |
| 后 5 日溢价率变化 | 百分点变化 | future_5d_premium_change_pct |
| 后 20 日溢价率变化 | 百分点变化 | future_20d_premium_change_pct |

## 8. 因子回测

### 分组与净值

$$
\mathrm{benchmark\_return}_t = \operatorname{mean}(\mathrm{fwd\_return}_{i,t})
$$

$$
\mathrm{long\_leg\_return}_t = \operatorname{mean}(\mathrm{fwd\_return}_{i,t} \mid i \in Q1)
$$

$$
\mathrm{long\_short\_return}_t = \operatorname{mean}(\mathrm{fwd\_return}_{i,t} \mid i \in Q1) - \operatorname{mean}(\mathrm{fwd\_return}_{i,t} \mid i \in Q5)
$$

$$
\mathrm{long\_leg}_t = \prod_{k \le t} (1 + \mathrm{long\_leg\_return}_k)
$$

$$
\mathrm{long\_short}_t = \prod_{k \le t} (1 + \mathrm{long\_short\_return}_k)
$$

$$
\mathrm{benchmark}_t = \prod_{k \le t} (1 + \mathrm{benchmark\_return}_k)
$$

### 区间收益

$$
\mathrm{window\_return} = \prod_t (1 + r_t) - 1
$$

$$
\mathrm{excess\_window\_return} = \prod_t \left(1 + \mathrm{long\_leg\_return}_t - \mathrm{benchmark\_return}_t\right) - 1
$$

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 基准收益 | 比例 | benchmark_return |
| 多头收益 | 比例 | long_leg_return |
| 多空收益 | 比例 | long_short_return |
| 多头净值 | 净值 | long_leg |
| 多空净值 | 净值 | long_short |
| 基准净值 | 净值 | benchmark |

## 9. 条款监控

## 10. MR 定价复现

### 核心思路

根据 可转债模型的参数选择_MR.doc，当前默认参数选择为：

$$
r_f = 2\%, \quad \mathrm{Recovery} = 40\%, \quad \mathrm{Step} = 150
$$

原文路径是“市场价 + 波动率 $\rightarrow$ OAS”。由于当前 parquet 中没有可直接逐券校准的 OAS 与完整条款文本，本项目在现有数据约束下采用可执行树模型代理：

$$
\mathrm{MR\_tree\_value}_t = \mathrm{RollbackTree}(S_t, K_t, r_f, \sigma_t, \mathrm{OAS}_t, \text{clauses})
$$

其中债底使用债底分析页的覆盖现金流现值作为债性锚，股价树使用反推正股价格与转股价构造，并在节点上比较继续持有、转股、回售、赎回和下修代理值。

在树法之外，当前页面还新增一套 LSM 对照口径：

$$
\mathrm{MR\_lsm\_value}_t = \mathrm{LSM}(S_t, K_t, r_f, \sigma_t, \mathrm{OAS}_t, \text{clauses})
$$

其中 LSM 使用与树法完全相同的债性锚、反推正股价格、波动率和条款输入，只是把未来股价演化从二叉树改成风险中性蒙特卡洛路径，并用 Longstaff-Schwartz 回归估计 continuation value。这样可以直接比较：

$$
\Delta V_{\mathrm{tree-lsm}} = V_{\mathrm{tree}} - V_{\mathrm{lsm}}
$$

以及两种方法各自相对市场全价的定价偏离：

$$
\mathrm{Gap}^{(m)} = \left(\frac{P_{\mathrm{dirty}}}{V^{(m)}} - 1\right) \times 100\%, \qquad m \in \{\mathrm{tree}, \mathrm{lsm}\}
$$

### 输入重建

平价与转股价可反推出正股价格：

$$
S_t = \frac{CV_t \times CP_t^{(\mathrm{conv})}}{\mathrm{Par}}
$$

其中：

- $S_t$：反推正股价格。
- $CV_t$：平价，对应 conversion_value。
- $CP_t^{(\mathrm{conv})}$：当日有效转股价，由 cbond_conversion_prices.parquet 按 effective_date 回放得到。
- $\mathrm{Par}$：面值，当前默认使用 par_value，缺失时回退为 100。

90 日历史波动率采用正股对数收益率年化：

$$
\sigma_{t}^{(90)} = \sqrt{252} \times \operatorname{std}\left(\ln \frac{S_u}{S_{u-1}}\right)_{u=t-89}^{t}
$$

### LSM continuation 回归

在 LSM 口径下，先按风险中性测度模拟正股路径：

$$
S_{t+\Delta t} = S_t \exp\left(\left(r_f - \frac{1}{2}\sigma^2\right)\Delta t + \sigma \sqrt{\Delta t} Z\right), \qquad Z \sim N(0,1)
$$

然后在每个离散时点对未来贴现现金流做截面回归，估计继续持有价值：

$$
\widehat{C}_t = \beta_0 + \beta_1 S_t + \beta_2 S_t^2 + \beta_3 \mathrm{ratio}_t + \beta_4 \mathrm{ratio}_t^2 + \beta_5 \frac{S_t}{K_t} + \beta_6 \left(\frac{S_t}{K_t}\right)^2 + \beta_7 H_t^{(\mathrm{call})} + \beta_8 H_t^{(\mathrm{put})} + \beta_9 H_t^{(\mathrm{reset})}
$$

其中 $H_t^{(\cdot)}$ 表示对应条款滚动观察窗内的命中日数占比。回归后在每条路径上比较：继续持有、转股、回售、赎回约束和下修代理值，得到路径最优现金流，再对路径均值取期望。

LSM 下修仍沿用收紧后的候选集合，但价值评估方式与树法不同：树法是对子树显式回溯择优，LSM 则是把候选新转股价代入 continuation 回归函数做外推，因此它更适合做与树法并排的稳健性比较，而不是替代树法的显式状态展开结果。

### Black-Scholes 股性代理

转股比例定义为：

$$
\mathrm{ratio}_t = \frac{\mathrm{Par}}{CP_t^{(\mathrm{conv})}}
$$

单股看涨期权价值为：

$$
C(S,K,T,r,\sigma) = S\Phi(d_1) - Ke^{-rT}\Phi(d_2)
$$

$$
d_1 = \frac{\ln(S/K) + (r + \frac{1}{2}\sigma^2)T}{\sigma\sqrt{T}}, \qquad d_2 = d_1 - \sigma\sqrt{T}
$$

则转债的股性代理价值为：

$$
\mathrm{equity\_option\_proxy}_t = \mathrm{ratio}_t \times C\left(S_t, CP_t^{(\mathrm{conv})}, T_t, r_f, \sigma_t\right)
$$

Black-Scholes 口径在当前实现里主要保留为历史解释和输入对照线；当前截面主展示理论价改为树模型理论价。

### 二叉树条款回溯

股价树使用标准 CRR 结构：

$$
u = e^{\sigma\sqrt{\Delta t}}, \qquad d = \frac{1}{u}, \qquad p = \frac{e^{r_f \Delta t} - d}{u - d}
$$

在节点 $(i,j)$ 上，继续持有价值定义为：

$$
\mathrm{Hold}_{i,j} = e^{-(r_f + \mathrm{OAS})\Delta t} \left(pV_{i+1,j+1} + (1-p)V_{i+1,j}\right)
$$

当前全截面 MR 报表为了控制响应时间，仍保留“价格阈值 + 已累计触发天数 + 最短观察期”的快速近似。对应的最早可执行树层定义为：

$$
\mathrm{ActivationStep} = \left\lceil \frac{\max(D_{\mathrm{req}} - D_{\mathrm{qualified}}, 0)}{T \times 252} \times N_{\mathrm{steps}} \right\rceil
$$

也就是说，条款节点不仅要满足价格条件，还要等到当前已累计触发天数折算后的最早观察层之后，才允许进入价值比较。

单券 detail 和树路径可视化页在此基础上又向前推进了一步：对单券 rollback 显式跟踪
$ (h_{call}, h_{put}, h_{reset}) $ 三个滚动观察窗命中日状态，并沿最优决策输出代表性路径。当前全截面 MR 报表仍保留快速近似，以控制页面响应时间。

在当前实现里，状态树中的观察日不是简单按“每个树层加 1”推进，而是按每步对应的折算交易日推进：

$$
\Delta d = \max\left(1, \operatorname{round}\left(\frac{T \times 252}{N_{\mathrm{steps}}}\right)\right)
$$

然后将其近似映射到滚动观察窗命中日：

$$
h_{t+1} =
\begin{cases}
\min(W, h_t + \Delta d), & \text{若该步满足价格触发条件} \\
\max(0, h_t - \Delta d), & \text{若该步不满足价格触发条件}
\end{cases}
$$

其中 $W$ 是观察窗长度，当前默认取 $30$ 个交易日；赎回与下修默认要求命中 $15$ 日，回售默认要求命中 $30$ 日。这比“命中即累加、失手即清零”的连续观察日近似更接近常见的 $15/30$、$30/30$ 合同结构。

转股价值定义为：

$$
\mathrm{Conv}_{i,j} = \mathrm{ratio} \times S_{i,j}
$$

若回售条款生效，则加入：

$$
\mathrm{Put}_{i,j} = \max(P_{\mathrm{put}}, \mathrm{Conv}_{i,j})
$$

若赎回条款生效，则节点价值上界为：

$$
\mathrm{CallCap}_{i,j} = \max(P_{\mathrm{call}}, \mathrm{Conv}_{i,j})
$$

若下修条款生效，当前实现不再直接使用单一下修价，而是先构造候选新转股价集合。候选下界不再只看触发价，而是先定义更保守的参考股价：

$$
S_{\mathrm{reset\_ref}} = \max\left(P_{\mathrm{reset\_trigger}}, S_{\mathrm{node}}, \overline{S}_{W_{\mathrm{reset}}}\right)
$$

其中 $S_{\mathrm{node}}$ 是当前节点对应的股价，$\overline{S}_{W_{\mathrm{reset}}}$ 是分析日前下修参考窗口内的历史均价；当前默认窗口长度为 $20$ 个交易日。然后候选下界定义为：

$$
K_{\min} = \min\left(K, \alpha \times S_{\mathrm{reset\_ref}}\right)
$$

其中当前默认 $\alpha = 1.10$。若候选数为 $M$，则候选新转股价网格为：

$$
K^{(m)} = K_{\min} + \frac{m}{M}(K - K_{\min}), \qquad m = 0, 1, \dots, M
$$

在全截面 MR 快速报表里，实际执行时仅保留严格低于原始转股价 $K$ 的候选点，并对每个候选新转股价分别构造一棵候选树，选择根节点价值最高的候选：

$$
K_{\mathrm{reset}}^{\ast} = \arg\max_{K' \in \mathcal{K}_{\mathrm{cand}}} V_{0,0}(K')
$$

单券显式状态树又进一步收紧了一步：在每个满足下修条件的节点 $(i,j)$，用该节点股价 $S_{i,j}$ 重新生成局部候选集合，并对子树做局部择优：

$$
\mathcal{K}_{\mathrm{cand}}^{(i,j)} = \left\{K' : K' \in \left[\min\left(K, \alpha S_{i,j}\right),\ K\right),\ K' \text{ 位于候选网格上}\right\}
$$

$$
K_{\mathrm{reset}, i,j}^{\ast} = \arg\max_{K' \in \mathcal{K}_{\mathrm{cand}}^{(i,j)}} V_{i,j}^{\mathrm{subtree}}(K')
$$

也就是说，树路径可视化页中的下修不再是“整棵树共用一个固定新转股价”，而是“每个可下修节点都重新按 节点股价 + 历史窗口均价 约束生成候选价并对子树择优”。然后在满足下修触发条件的节点上比较：

$$
V_{i,j} = \min\left(\max\{\mathrm{Hold}_{i,j}, \mathrm{Conv}_{i,j}, \mathrm{Put}_{i,j}, \mathrm{Reset}_{i,j}\}, \mathrm{CallCap}_{i,j}\right)
$$

树路径可视化页和单券明细页会额外展示“下修候选数”“下修候选下界”“选中下修转股价”；其中路径节点表里的“下修执行转股价”表示该节点局部子树择优后真正采用的候选新转股价。

### 输出指标

树模型理论价格：

$$
\mathrm{MR\_tree\_value}_t = V_{0,0}
$$

树模型股性价值：

$$
\mathrm{tree\_equity\_value}_t = \mathrm{MR\_tree\_value}_t - \mathrm{theoretical\_bond\_floor}_t
$$

市场股性价值与模型偏离：

$$
\mathrm{market\_equity\_value}_t = \mathrm{dirty\_price\_basis}_t - \mathrm{theoretical\_bond\_floor}_t
$$

$$
\mathrm{tree\_pricing\_gap}_t = \left(\frac{\mathrm{dirty\_price\_basis}_t}{\mathrm{MR\_tree\_value}_t} - 1\right) \times 100
$$

OAS 代理值定义为：

$$
\mathrm{OAS\_proxy}_{t, bp} = \left(\mathrm{discount\_factor}_t - 2\right) \times 100
$$

### 反解能力

在固定 OAS 代理下，隐含波动率满足：

$$
\mathrm{MR\_tree\_value}(\sigma_t^{\ast}) = \mathrm{dirty\_price\_basis}_t
$$

在固定执行波动率下，隐含 OAS 满足：

$$
\mathrm{MR\_tree\_value}(\mathrm{OAS}_t^{\ast}) = \mathrm{dirty\_price\_basis}_t
$$

当前代码使用二分法对这两个方程分别求解。

### 说明

- 该页已经升级为可执行的二叉树条款代理模型，但仍不是完整合同条款逐句还原的机构级可转债定价器。
- Recovery Rate 和 Step 现在直接进入树模型定价；Black-Scholes 口径更多承担解释性对照作用。
- 若 cash_flows parquet 在样本尾部缺少完整未来支付记录，则理论债底仍然只表示“覆盖现金流现值”。
- 当前代码已将 MR 定价拆为可复用内核和页面展示两层：内核负责输入重建、树回溯、隐含参数反解与诊断项输出，页面负责参数面板、桥图、历史路径图、节点样本和截面排序展示。
- 树路径可视化页展示的是早期层级的 rollback 节点与连线，目标是帮助检查条款动作落点，而不是静态展开完整的 150 或 300 步全树。
- 树路径可视化页额外展示最优动作路径高亮和条款触发时间轴，用于回答“当前状态距离可执行赎回/回售/下修还有几天”这一类解释性问题。
- 树路径可视化页还会展示最优路径价值贡献分解，帮助检查每层到底是继续持有价值、转股价值还是条款支撑在主导节点决策。
- 触发条件时间轴中的“窗口命中日”表示当前观察窗内已满足价格条件的近似交易日数，而不是连续命中日数。
- 历史解释图中的“历史代理理论价”使用指标纯债价值作为债性腿，以保持连续日频可视化；当前分析日的主展示理论价仍以覆盖现金流现值为准。

### 触发监控口径

$$
\mathrm{call\_risk} = \mathbb{1}(\mathrm{call\_status} > 0 \lor \mathrm{if\_call} = \mathrm{True})
$$

$$
\mathrm{window\_hit\_days} \in \{h_{call}, h_{put}, h_{reset}\}
$$

$$
\mathrm{remaining\_hit\_days} = \max(D_{\mathrm{req}} - \mathrm{window\_hit\_days}, 0)
$$

$$
\mathrm{progress}(\%) = 100 \times \min\left(\frac{\mathrm{window\_hit\_days}}{D_{\mathrm{req}}}, 1\right)
$$

其中 $D_{\mathrm{req}}$ 为条款要求命中日数。当前默认参数为：赎回 $15/30$、回售 $30/30$、下修 $15/30$。

### 字段速查

| 指标 | 输出口径 | 代码字段 |
| --- | --- | --- |
| 赎回风险 | 布尔值 | call_risk |
| 窗口命中日 | 观察窗内近似命中日 | 窗口命中日 |
| 剩余命中日 | 距离触发还差的命中日 | 剩余命中日 |
| 触发进度 | 百分比 | 触发进度(%) |
| 赎回监控样本 | 样本条件 | 赎回监控 |
| 回售监控样本 | 样本条件 | 回售监控 |
| 下修监控样本 | 样本条件 | 下修监控 |

## 代码来源

- 主字段生成：[cbond_app/data.py](cbond_app/data.py)
- 市场聚合、事件研究、债底分析、因子回测与条款监控：[cbond_app/analysis.py](cbond_app/analysis.py)
- 页面场景解释：[docs/PAGE_METRICS_INDEX.md](docs/PAGE_METRICS_INDEX.md)