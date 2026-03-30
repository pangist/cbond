# cbonds Parquet 数据字典

## 适用范围

本文档说明目录 D:/data/parquet/raw/rqdatac/daily/cbonds 下当前项目实际使用的 parquet 数据文件，包括：

- 每个 parquet 的主键或索引结构
- 每个 parquet 中包含哪些字段
- 每个 parquet 能单独做什么
- 每个 parquet 能和什么数据挂钩
- 关联后可以推导出哪些指标、结论或页面结果

当前项目实际使用 14 个 parquet 文件：

- cbond_accrued_interest_eod.parquet
- cbond_call_announcements.parquet
- cbond_call_infos.parquet
- cbond_cash_flows.parquet
- cbond_close_prices.parquet
- cbond_conversion_infos.parquet
- cbond_conversion_prices.parquet
- cbond_credit_ratings.parquet
- cbond_indicators.parquet
- cbond_instrument_industrys.parquet
- cbond_instruments.parquet
- cbond_is_suspended.parquet
- cbond_put_infos.parquet
- cbond_std_discounts.parquet

目录中虽然还有同名 csv，以及 cbond_contracts.csv，但当前项目代码不使用它们。

## 阅读导航

如果目的是快速上手，建议按这个顺序看：

1. 先看“快速总览”，确认每张表的粒度和用途。
2. 再看“一、全局关联规则”，理解主面板是怎么拼起来的。
3. 如果要排查字段来源，直接看“主面板衍生字段来源表”。
4. 如果要做专题扩展，直接跳到“三、从数据到指标的典型组合”。
5. 如果要解释单个字段，再回到“二、单文件说明”。

如果只想找一张图，主数据流图在 [docs/PARQUET_DATA_DICTIONARY.md](docs/PARQUET_DATA_DICTIONARY.md#L127)。

## 快速总览

| 文件 | 粒度 | 主键或索引 | 表型 | 当前项目中的核心用途 |
| --- | --- | --- | --- | --- |
| cbond_instruments.parquet | 个券静态 | order_book_id | 静态窄表 | 提供静态属性、发行规模、正股代码、到期日 |
| cbond_instrument_industrys.parquet | 个券静态 | order_book_id | 静态窄表 | 提供行业映射 |
| cbond_credit_ratings.parquet | 个券-评级日期 | order_book_id + credit_date | 历史事件表 | 提取最新评级，或回看评级历史 |
| cbond_close_prices.parquet | 个券-交易日 | order_book_id + date | 日频窄表 | 提供净价、全价、收益率序列 |
| cbond_indicators.parquet | 个券-交易日 | order_book_id + date | 日频窄表 | 提供平价、溢价率、YTM、IV、规模、条款状态 |
| cbond_call_announcements.parquet | 个券-公告日 | order_book_id + info_date | 历史事件表 | 提取最新赎回公告状态 |
| cbond_call_infos.parquet | 个券-执行信息日 | order_book_id + info_date | 历史事件表 | 提取最新赎回执行价格与执行日 |
| cbond_put_infos.parquet | 个券-回售信息日 | order_book_id + info_date | 历史事件表 | 提取最新回售窗口与回售价 |
| cbond_conversion_infos.parquet | 个券-转股信息日 | order_book_id + info_date | 历史事件表 | 提取最新转股价和剩余未转股金额 |
| cbond_conversion_prices.parquet | 个券-转股价变更日 | order_book_id + info_date | 历史事件表 | 构建转股价事件研究样本 |
| cbond_cash_flows.parquet | 个券-支付日 | order_book_id + payment_date | 现金流表 | 计算覆盖现金流现值 |
| cbond_std_discounts.parquet | 个券-交易日 | order_book_id + date | 日频窄表 | 提供债底分析所需标准贴现率 |
| cbond_accrued_interest_eod.parquet | 交易日 x 个券 | date + 列名 order_book_id | 日频宽表 | 提供应计利息，用于净价/全价拆解 |
| cbond_is_suspended.parquet | 交易日 x 个券 | date + 列名 order_book_id | 日频宽表 | 提供停牌标记，用于样本过滤 |

## 一、全局关联规则

### 1. 最常见的关联键

- order_book_id：转债唯一代码，是最核心的静态关联键。
- date：交易日，用于价格、估值、停牌、贴现率、应计利息等日频数据。
- info_date：条款、生效、公告类数据常见的事件时间键。
- payment_date 或 payment_date_act：现金流支付日。

### 2. 当前项目中的主干拼接路径

主干日频分析面板由以下链路构成：

1. cbond_close_prices.parquet 与 cbond_indicators.parquet 按 order_book_id + date 外连接。
2. 再按 order_book_id 左连接：
   - cbond_instruments.parquet
   - cbond_instrument_industrys.parquet
   - cbond_credit_ratings.parquet 的最新记录
   - cbond_call_announcements.parquet 的最新记录
   - cbond_conversion_infos.parquet 的最新记录
   - cbond_put_infos.parquet 的最新记录
   - cbond_call_infos.parquet 的最新记录

专题页面再额外使用：

- cbond_conversion_prices.parquet：做转股价事件回溯。
- cbond_cash_flows.parquet + cbond_std_discounts.parquet + cbond_accrued_interest_eod.parquet：做债底分析。
- cbond_is_suspended.parquet：分析日快照时剔除停牌券。

### 3. 可以直接复用的字段口径

统一面板中，当前项目已经固定了几条常用口径：

- market_price：优先 dirty_price，缺失时回退 clean_price。
- pure_bond_value：优先 pure_bond_value，缺失时回填 pure_bond_value_1。
- pure_bond_premium：优先 pure_bond_value_premium，再回填 pure_bond_value_premium_1 和 pretax 版本。
- remaining_size_billion：remaining_size / 1e8。
- issue_size_billion：total_issue_size / 1e8。
- estimated_turnover_billion：remaining_size 或 total_issue_size 与 turnover_rate 的近似成交额。

### 4. 主面板衍生字段来源表

| 统一字段 | 来源 | 当前实现口径 | 主要使用位置 |
| --- | --- | --- | --- |
| market_price | cbond_close_prices | dirty_price 优先，缺失时回退 clean_price | 市场概览、周度复盘、估值分层、财通截面、因子回测 |
| pure_bond_value | cbond_indicators | pure_bond_value 优先，缺失时回填 pure_bond_value_1 | 债性估值、债底分析、估值分层 |
| pure_bond_premium | cbond_indicators | pure_bond_value_premium 优先，再回填 _1 与 pretax 版本 | 债性估值、财通截面、个券明细 |
| remaining_size_billion | cbond_indicators | remaining_size / 1e8 | 规模筛选、规模分桶、成交额估算 |
| issue_size_billion | cbond_instruments | total_issue_size / 1e8 | 发行规模比较、静态筛选 |
| estimated_turnover_billion | cbond_indicators + cbond_instruments | remaining_size 或 total_issue_size 与 turnover_rate 相乘后换算为亿元 | 市场成交额、评级成交额分布、规模成交额分布 |
| unconverted_ratio | cbond_indicators + cbond_conversion_infos + cbond_instruments | remaining_size 优先，缺失时回退 latest_remaining_amount，再除以 total_issue_size | 个券余额分析、转股进度 |
| daily_return | cbond_close_prices | 按 order_book_id 对 market_price 做日频 pct_change | 市场指数、周度复盘、因子收益 |
| fwd_return | cbond_close_prices | daily_return 向前移动一日 | 因子回测、事件后表现 |

### 5. 宽表使用约定

cbond_accrued_interest_eod.parquet 和 cbond_is_suspended.parquet 不是常规窄表，而是“日期做索引、券代码做列”的宽表。当前项目的用法是：

1. 先按 date 取分析日对应的一整行。
2. 再把列名视作 order_book_id。
3. 按个券代码把这一行映射回截面快照。

因此，这两张表更像“交易日横截面矩阵”，而不是需要直接 merge 的标准明细表。

### 6. 主数据流图

```mermaid
flowchart LR
   A[cbond_close_prices.parquet] --> P[统一日频主面板]
   B[cbond_indicators.parquet] --> P
   C[cbond_instruments.parquet] --> P
   D[cbond_instrument_industrys.parquet] --> P
   E[cbond_credit_ratings.parquet 最新记录] --> P
   F[cbond_call_announcements.parquet 最新记录] --> P
   G[cbond_conversion_infos.parquet 最新记录] --> P
   H[cbond_put_infos.parquet 最新记录] --> P
   I[cbond_call_infos.parquet 最新记录] --> P

   P --> M[市场概览 / 周度复盘 / 估值分层 / 财通截面 / 因子表现 / 个券明细]

   J[cbond_conversion_prices.parquet] --> EV[转股价事件研究]
   P --> EV

   K[cbond_cash_flows.parquet] --> BF[债底分析]
   L[cbond_std_discounts.parquet] --> BF
   N[cbond_accrued_interest_eod.parquet] --> BF
   P --> BF

   O[cbond_is_suspended.parquet] --> S[分析日样本过滤]
   S --> M
   S --> EV
   S --> BF
```

## 二、单文件说明

## 1. cbond_instruments.parquet

### 主键与结构

- 行数列数：1080 x 28
- 主键：无显式索引主键，文件内有 order_book_id 列
- 推荐关联键：order_book_id

### 字段

#### 基础识别字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| order_book_id | 转债代码 | 全项目主关联键 |
| symbol | 简称 | 列表展示、搜索辅助 |
| full_name | 全称 | 读取后统一改名为 bond_full_name，用于详情展示 |
| exchange | 交易所 | 静态属性补充 |
| bond_type | 债券类型 | 样本识别 |
| trade_type | 交易类型 | 静态属性补充 |
| stock_code | 正股代码 | 正股映射、转债与正股关系识别 |

#### 时间轴字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| value_date | 起息日 | 静态参考 |
| listed_date | 上市日 | 过滤未上市样本 |
| maturity_date | 到期日 | 剩余期限分析 |
| early_maturity_date | 提前到期日 | 到期边界修正参考 |
| de_listed_date | 退市日 | 过滤已退市样本 |
| conversion_start_date | 转股开始日 | 转股期识别 |
| conversion_end_date | 转股结束日 | 转股期识别 |
| stop_trading_date | 停止交易日 | 临近退市或摘牌观察 |
| list_announcement_date | 上市公告日 | 静态参考 |
| pref_allocation_registration_date | 原股东配售登记日 | 发行过程参考 |
| pref_allocation_payment_end_date | 原股东配售缴款结束日 | 发行过程参考 |

#### 票息与条款字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| par_value | 面值 | 静态参考 |
| coupon_rate | 票息 | 债性条款参考 |
| coupon_frequency | 付息频率 | 现金流解释参考 |
| coupon_method | 计息方式 | 现金流解释参考 |
| compensation_rate | 补偿利率 | 条款补充 |
| redemption_price | 到期赎回价 | 到期收益和条款背景参考 |
| call_protection | 赎回保护条款 | 条款解释参考 |

#### 发行与规模字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| total_issue_size | 发行总规模 | 形成 issue_size_billion，并参与成交额估算和余额占比计算 |
| issue_price | 发行价格 | 发行条款背景参考 |
| issue_method | 发行方式 | 静态参考 |

### 能单独做什么

- 识别每只转债的静态属性、上市退市区间、到期日和正股代码。
- 识别发行规模、票息、面值、赎回价、转股起止日等制度性信息。

### 能和什么数据挂钩

- 和 cbond_close_prices.parquet、cbond_indicators.parquet 通过 order_book_id 挂钩，补全所有日频样本的静态属性。
- 和 cbond_instrument_industrys.parquet 通过 order_book_id 挂钩，补行业。
- 和 cbond_conversion_infos.parquet 通过 order_book_id 挂钩，可得到最新转股价与剩余未转股金额。

### 可推导的指标或结论

- 到期剩余年限、上市状态、退市状态。
- 剩余规模占发行规模比例。
- 正股映射、条款分析、静态样本筛选。

## 2. cbond_instrument_industrys.parquet

### 主键与结构

- 行数列数：1080 x 2
- 索引：order_book_id
- 推荐关联键：order_book_id

### 字段

- first_industry_code
- first_industry_name

### 能单独做什么

- 提供转债所属一级行业分类。

### 能和什么数据挂钩

- 和静态表、价格表、估值表、事件表全部可以按 order_book_id 关联。

### 可推导的指标或结论

- 行业均价、行业平价、行业溢价率。
- 行业周涨幅、近 20 日涨幅。
- 行业维度的偏股估值、风险偏好和结构分布。

## 3. cbond_credit_ratings.parquet

### 主键与结构

- 行数列数：4897 x 5
- MultiIndex：order_book_id + credit_date
- 推荐关联键：order_book_id，必要时再结合 credit_date

### 字段

- info_date
- info_source
- institution
- credit
- rice_create_tm

### 能单独做什么

- 查看评级历史、评级机构和评级更新时间。

### 能和什么数据挂钩

- 和 order_book_id 关联后，可从历史评级表中提取最新评级并补到日频面板。
- 也可以和事件时间挂钩，做事件发生前后的评级背景分析。

### 可推导的指标或结论

- 最新评级分布。
- 各评级价格、溢价率、成交额、YTM 对比。
- 评级维度的风险暴露和结构迁移。

## 4. cbond_close_prices.parquet

### 主键与结构

- 行数列数：818105 x 2
- MultiIndex：order_book_id + date
- 推荐关联键：order_book_id + date

### 字段

- clean_price
- dirty_price

### 能单独做什么

- 提供日频净价和全价。
- 直接计算价格涨跌、累计涨幅、波动和收益序列。

### 能和什么数据挂钩

- 和 cbond_indicators.parquet 按 order_book_id + date 拼成日频主面板。
- 和 cbond_accrued_interest_eod.parquet 结合，可做净价/全价/应计利息拆解。

### 可推导的指标或结论

- market_price、daily_return、fwd_return。
- 周度复盘中的领涨领跌。
- 等权指数、加权指数、价格中位数、均价等市场级指标。

## 5. cbond_indicators.parquet

### 主键与结构

- 行数列数：751011 x 32
- MultiIndex：order_book_id + date
- 推荐关联键：order_book_id + date

### 字段

#### 债性与估值字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| pure_bond_value | 税后纯债价值 | 债性估值主字段，缺失时回填 pure_bond_value_1 |
| pure_bond_value_1 | 纯债价值备选列 | 作为 pure_bond_value 的回填来源 |
| pure_bond_value_premium | 税后纯债溢价率主列 | 纯债溢价率主字段 |
| pure_bond_value_premium_1 | 纯债溢价率备选列 | 主列缺失时回填 |
| pure_bond_value_premium_pretax | 税前纯债溢价率 | 纯债溢价率的次级回填来源 |
| pure_bond_value_pretax | 税前纯债价值 | 债底和税前口径对照时可用 |
| yield_to_maturity | 税后到期收益率 | YTM 分桶、偏债性筛选、财通截面 |
| yield_to_maturity_pretax | 税前到期收益率 | 税前口径对照 |
| yield_to_put | 税后回售收益率 | 回售保护相关分析 |
| yield_to_put_pretax | 税前回售收益率 | 税前回售口径对照 |

#### 股性与转股字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| conversion_value | 平价 | 偏股/偏债划分、平价分桶、平价中位数时序 |
| conversion_premium | 转股溢价率 | 市场估值、双高过滤、分层监控 |
| conversion_coefficient | 转股系数 | 平价相关口径的底层参数 |
| iv | 隐含波动率 | 市场综合波动率、分价位 IV、因子回测 |
| delta | 期权 Delta | 股性敏感度补充观察 |
| theta | 期权 Theta | 时间价值衰减观察 |
| gamma | 期权 Gamma | 高敏感区间辅助分析 |
| vega | 期权 Vega | 波动率敏感度观察 |

#### 规模与交易字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| remaining_size | 剩余未退市余额 | 规模分桶、成交额估算、余额筛选 |
| turnover_rate | 换手率 | 近似成交额 estimated_turnover_billion 的底层输入 |
| double_low_factor | 双低指标 | 财通截面、双低筛选、因子回测 |
| pb_ratio | 正股 PB | 风格补充观察 |
| convertible_market_cap_ratio | 转债市值占比 | 补充观察转债相对正股体量 |

#### 条款触发状态字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| call_status | 赎回触发状态 | 赎回监控、call_risk 识别 |
| call_qualified_days | 赎回已满足天数 | 触发进度展示 |
| call_trigger_price | 赎回触发价格 | 赎回触发阈值比较 |
| put_status | 回售触发状态 | 回售监控 |
| put_qualified_days | 回售已满足天数 | 回售进度展示 |
| put_trigger_price | 回售触发价格 | 回售阈值比较 |
| conversion_price_reset_status | 下修触发状态 | 下修监控 |
| conversion_price_reset_qualified_days | 下修已满足天数 | 下修进度展示 |
| conversion_price_reset_trigger_price | 下修触发价格 | 下修阈值比较 |

#### 当前项目里的高频衍生口径

| 统一口径 | 依赖字段 | 说明 |
| --- | --- | --- |
| 平价 | conversion_value | 项目里直接使用 conversion_value 作为平价 |
| 转股溢价率 | conversion_premium | 在页面层通常转成百分比展示 |
| 纯债价值 | pure_bond_value, pure_bond_value_1 | 先主列后备选列 |
| 纯债溢价率 | pure_bond_value_premium, pure_bond_value_premium_1, pure_bond_value_premium_pretax | 多列回填后形成统一字段 pure_bond_premium |
| YTM | yield_to_maturity | 绝对值大于 1 的异常值会在数据层清空 |
| 成交额估算 | remaining_size, total_issue_size, turnover_rate | 用余额或发行规模乘换手率近似 |

### 能单独做什么

- 提供日频估值、债性、股性、期权 Greeks、规模和条款状态。
- 是全项目最核心的日频估值表。

### 能和什么数据挂钩

- 和价格表按 order_book_id + date 挂钩后，形成市场主面板。
- 和静态表、行业表、评级表挂钩后，能做几乎所有横截面分析。
- 和转股价事件表挂钩后，能做事件研究。

### 可推导的指标或结论

- 平价、转股溢价率、纯债价值、纯债溢价率、YTM、双低。
- 各种市场风格桶、估值分层、财通截面监控。
- call_status、put_status、conversion_price_reset_status 对应的条款触发监控。
- 因子回测中的价格因子、溢价率因子、YTM 因子、双低因子、隐含波动率因子。

## 6. cbond_call_announcements.parquet

### 主键与结构

- 行数列数：1541 x 8
- MultiIndex：order_book_id + info_date
- 推荐关联键：order_book_id，必要时再结合 info_date

### 字段

- update_time
- call_price
- if_issuer_call
- if_call
- first_info_date
- stop_exe_start_date
- call_price_before_tax
- stop_exe_end_date

### 能单独做什么

- 查看是否进入赎回公告状态，以及赎回价格和公告窗口。

### 能和什么数据挂钩

- 和主面板按 order_book_id 挂钩，可为每只券补最新赎回公告状态。
- 与价格和估值联动，可观察赎回预期对市场价格和溢价率的影响。

### 可推导的指标或结论

- 是否公告赎回。
- 赎回价格相对现价的空间。
- 赎回风险筛选与事件观察。

## 7. cbond_call_infos.parquet

### 主键与结构

- 行数列数：576 x 6
- MultiIndex：order_book_id + info_date
- 推荐关联键：order_book_id，必要时再结合 info_date

### 字段

- exercise_date
- exercise_price
- interest_included
- interest_amount
- call_amount
- record_date

### 能单独做什么

- 查看赎回执行层面的价格、金额和记录日信息。

### 能和什么数据挂钩

- 和主面板按 order_book_id 挂钩，可提取最新赎回执行价格。
- 与 call_status、call_qualified_days 等状态字段结合，可形成更完整的赎回监控表。

### 可推导的指标或结论

- 最新赎回价格。
- 赎回执行日程。
- 条款触发与执行结果的联动观察。

## 8. cbond_put_infos.parquet

### 主键与结构

- 行数列数：459 x 8
- MultiIndex：order_book_id + info_date
- 推荐关联键：order_book_id，必要时再结合 info_date

### 字段

- enrollment_start_date
- enrollment_end_date
- exercise_price
- interest_included
- interest_amount
- payment_date
- put_amount
- put_code

### 能单独做什么

- 查看回售申报期、回售价格和回售金额。

### 能和什么数据挂钩

- 和主面板按 order_book_id 挂钩，可提取最新回售条款信息。
- 与 put_status、put_qualified_days 结合，可形成回售监控。

### 可推导的指标或结论

- 回售价格和当前价格的对比。
- 回售条款进入窗口的样本筛选。
- 回售风险暴露。

## 9. cbond_conversion_infos.parquet

### 主键与结构

- 行数列数：103459 x 7
- MultiIndex：order_book_id + info_date
- 推荐关联键：order_book_id，必要时再结合 info_date

### 字段

- total_amount_converted
- total_shares_converted
- remaining_amount
- amount_converted
- shares_converted
- end_date
- conversion_price

### 能单独做什么

- 查看最新转股价、转股累计金额和剩余未转股金额。

### 能和什么数据挂钩

- 和静态表、价格表、估值表按 order_book_id 挂钩。
- 与 total_issue_size 结合，可估算未转股比例。

### 可推导的指标或结论

- latest_conversion_price。
- latest_remaining_amount。
- unconverted_ratio。
- 转股进度、转股消耗与余额结构。

## 10. cbond_conversion_prices.parquet

### 主键与结构

- 行数列数：5505 x 3
- MultiIndex：order_book_id + info_date
- 推荐关联键：order_book_id，必要时配合 effective_date 或 info_date

### 字段

- effective_date
- conversion_price
- change_reason

### 能单独做什么

- 提供转股价历史调整轨迹及调整原因。

### 能和什么数据挂钩

- 和主面板按 order_book_id + 事件日期挂钩，可做事件研究。
- 和静态表、行业表、评级表结合，可补充事件背景。

### 可推导的指标或结论

- 条款下修、除权下调、其他下调、上调等事件标签。
- 事件日前后价格、平价、溢价率变化。
- 年度下修事件数量和事件后表现。

## 11. cbond_cash_flows.parquet

### 主键与结构

- 行数列数：3506 x 7
- MultiIndex：order_book_id + payment_date
- 推荐关联键：order_book_id，必要时再使用 payment_date 或 payment_date_act

### 字段

#### 支付时间字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| payment_date | 计划支付日，来自索引 | 现金流序列主时间键 |
| payment_date_act | 实际支付日 | 校正实际到账时间 |
| record_date | 权益登记或记录相关日期 | 支付背景参考 |

#### 现金流金额字段

| 字段 | 含义 | 在当前项目中的主要用法 |
| --- | --- | --- |
| cash_flow | 税后现金流 | 计算覆盖现金流现值的核心金额字段 |
| cash_flow_pretax | 税前现金流 | 税前口径对照 |
| principal_payment | 偿还本金 | 区分本金与票息构成 |
| interest_payment | 税后利息 | 现金流拆解 |
| interest_payment_pretax | 税前利息 | 税前现金流拆解 |

### 能单独做什么

- 查看每只转债已入库的未来支付记录、兑付本金和利息现金流。

### 能和什么数据挂钩

- 和 cbond_std_discounts.parquet 按 order_book_id + 分析日挂钩，可折现为现金流现值。
- 和 cbond_accrued_interest_eod.parquet、价格表结合，可做净价/全价和覆盖现金流现值拆解。

### 可推导的指标或结论

- 覆盖现金流现值。
- 下一支付日、下一笔现金流。
- 剩余现金流笔数、剩余现金流总额。
- 覆盖现金流溢价率、债性拆解残差。

## 12. cbond_std_discounts.parquet

### 主键与结构

- 行数列数：74363 x 1
- MultiIndex：order_book_id + date
- 推荐关联键：order_book_id + date

### 字段

- discount_factor

### 能单独做什么

- 提供按券、按日的标准贴现率序列。

### 能和什么数据挂钩

- 和现金流表结合，可把未来现金流折现到分析日。
- 和快照表结合，可比较不同评级或不同券的贴现率差异。

### 可推导的指标或结论

- 债底分析中的标准贴现率。
- 分评级平均贴现率。
- 贴现率与价格、债底溢价率的关系。

## 13. cbond_accrued_interest_eod.parquet

### 主键与结构

- 行数列数：9567 x 1058
- DatetimeIndex：date
- 宽表列：每一列是一个 order_book_id
- 推荐关联键：date + order_book_id 列映射

### 字段

- 索引：date
- 列：全部转债代码，每列对应该券在该交易日的应计利息

### 能单独做什么

- 直接查看任意转债、任意交易日的应计利息。

### 能和什么数据挂钩

- 和价格表、快照表按分析日和 order_book_id 挂钩。
- 和现金流表、贴现率表结合，可做更贴近净价/全价切换的债性分析。

### 可推导的指标或结论

- 当前全价和当前净价的回补。
- 净价覆盖现金流溢价率和全价覆盖现金流溢价率。
- 应计利息均值、应计利息分布。

## 14. cbond_is_suspended.parquet

### 主键与结构

- 行数列数：6345 x 1080
- DatetimeIndex：date
- 宽表列：每一列是一个 order_book_id
- 推荐关联键：date + order_book_id 列映射

### 字段

- 索引：date
- 列：全部转债代码，每列为该券在该交易日是否停牌的布尔值

### 能单独做什么

- 直接查看任意交易日、任意转债是否停牌。

### 能和什么数据挂钩

- 和快照表按分析日、order_book_id 挂钩，可在页面分析前剔除停牌样本。

### 可推导的指标或结论

- 当前可交易样本池。
- 周度复盘、估值分层、财通截面、债底分析等页面的有效样本过滤。

## 三、从数据到指标的典型组合

在当前项目里，更实用的理解方式不是“单张表能做什么”，而是“一个问题至少要带哪几张表”。下面给出问题到数据的速查映射。

| 研究问题 | 至少需要的 parquet | 核心输出 |
| --- | --- | --- |
| 市场今天贵不贵 | close_prices, indicators | 均价、中位价、平价中位数、溢价率 |
| 哪些券进入赎回或回售风险区 | indicators, call_announcements, call_infos, put_infos | 触发状态、执行价格、窗口日期 |
| 下修后通常怎么走 | conversion_prices, close_prices, indicators | 事件后 5 日和 20 日表现 |
| 债性底部是否有保护 | cash_flows, std_discounts, accrued_interest_eod, close_prices | 覆盖现金流现值、净价/全价溢价率 |
| 当前市场成交集中在哪类券 | indicators, instruments, credit_ratings | 分评级和分规模成交额占比 |
| 哪类因子最近有效 | close_prices, indicators | 分组收益、多空净值、阶段胜率 |

## 1. 市场主面板

组合方式：

- cbond_close_prices.parquet
- cbond_indicators.parquet
- cbond_instruments.parquet
- cbond_instrument_industrys.parquet
- cbond_credit_ratings.parquet
- cbond_call_announcements.parquet
- cbond_conversion_infos.parquet
- cbond_put_infos.parquet
- cbond_call_infos.parquet

可产出：

- 市场概览
- 周度复盘
- 估值分层
- 财通式截面监控
- 评级与行业分析
- 触发监控
- 因子表现
- 个券明细

## 2. 转股价事件研究

组合方式：

- cbond_conversion_prices.parquet
- 市场主面板

可产出：

- 下修事件库
- 条款下修与除权下调分类
- 后 5 日和后 20 日价格、平价、溢价率变化
- 年度下修次数和标签统计

## 3. 债底分析

组合方式：

- 市场主面板中的快照
- cbond_cash_flows.parquet
- cbond_std_discounts.parquet
- cbond_accrued_interest_eod.parquet

可产出：

- 覆盖现金流现值
- 分评级标准贴现率
- 当前净价/全价与覆盖现金流现值的溢价率
- 债性拆解残差
- 覆盖率、剩余现金流笔数、下一支付日

## 4. 条款触发与条款执行

组合方式：

- cbond_indicators.parquet
- cbond_call_announcements.parquet
- cbond_call_infos.parquet
- cbond_put_infos.parquet
- cbond_conversion_infos.parquet

可产出：

- 赎回、回售、下修监控
- 最新赎回价格、回售价格、最新转股价
- 触发进度与状态代码排序

## 四、当前数据边界和解读注意事项

- cbond_cash_flows.parquet 当前更接近“已入库未来支付记录”，不是完整存续期现金流曲线，因此债底页展示的是覆盖现金流现值，不是完整理论债底。
- cbond_std_discounts.parquet 中的 discount_factor 当前应按百分比口径理解，折现时应使用 discount_factor / 100。
- cbond_accrued_interest_eod.parquet 和 cbond_is_suspended.parquet 都是宽表，不是窄表；使用时通常需要按分析日先取一行，再按 order_book_id 做映射。
- cbond_credit_ratings.parquet、cbond_call_announcements.parquet、cbond_call_infos.parquet、cbond_put_infos.parquet、cbond_conversion_infos.parquet 都是历史记录表；如果做当前截面，通常应先取每只券最新一条记录。
- 当前项目没有使用目录中的 cbond_contracts.csv，也没有接入权益侧行情、基金持仓或交易逐笔数据，因此部分更深层的权益归因、仓位分析和成交结构分析不在现有数据覆盖范围内。

## 五、对应代码入口

- 数据读取与主面板构建：cbond_app/data.py
- 页面级指标和专题报表：cbond_app/analysis.py
- 页面渲染与缓存：app.py