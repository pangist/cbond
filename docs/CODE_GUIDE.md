# 代码走读说明

## 总体设计

项目采用三层结构：

- 页面层：app.py
- 数据层：cbond_app/data.py
- 分析层：cbond_app/analysis.py

这种拆分的目标是把“原始数据读取”“业务口径计算”“页面渲染”分开，避免在 Streamlit 页面中混入过多数据处理逻辑。当前应用直接从 app.py 启动，不再维护单独的 main.py 封装。

## 数据层

### data.py 的职责

data.py 负责三件事：

1. 读取原始 parquet 文件。
2. 统一日期与数值字段类型。
3. 将多张表拼接成统一日频分析面板。

### 关键读取函数

主要读取函数包括：

- load_instruments：转债静态信息。
- load_industries：行业映射。
- load_latest_ratings：最新评级。
- load_close_prices：日频价格。
- load_indicators：估值和状态指标。
- load_conversion_prices：转股价历史调整事件。
- load_accrued_interest：日频应计利息宽表。
- load_cash_flows：未来现金流支付记录。
- load_std_discounts：标准贴现率序列。

这些函数的共同特点是：

- 对日期字段统一做 to_datetime 解析。
- 尽量对外暴露稳定字段名。
- 通过 LRU 缓存减少重复读取磁盘。

### 缓存失效机制

项目现在按“文件修改时间 + 文件大小”构造缓存键，而不是只按路径缓存。核心函数包括：

- _cache_token
- _dataset_cache_token
- _load_panel_cached
- clear_data_caches

这样做的结果是：同一路径下的数据文件只要内容更新，底层缓存就会自动失效。

### 统一分析面板

load_panel 是数据层最重要的入口。它会：

1. 合并价格表和指标表。
2. 左连接静态信息、行业、评级、赎回/回售/转股相关条款。
3. 将关键列转为数值类型并清洗 inf。
4. 清理异常 YTM 极值。
5. 生成页面复用的衍生列。

重要衍生列包括：

- market_price：优先 dirty_price，缺失时回退 clean_price。
- pure_bond_value：pure_bond_value 缺失时回填 pure_bond_value_1。
- pure_bond_premium：优先 pure_bond_value_premium，再回填 _1 和 pretax 版本。
- remaining_size_billion：剩余规模，单位亿元。
- issue_size_billion：发行规模，单位亿元。
- estimated_turnover_billion：估算成交额，单位亿元。
- unconverted_ratio：未转股比例。
- daily_return：日收益率。
- fwd_return：次日收益率，用于因子检验。

## 分析层

### 定价相关文档导航

原有 13 份独立文档已合并为 4 份，按学习阶段排列：

| 文档 | 内容 | 适合阶段 |
| --- | --- | --- |
| [PRICING_THEORY.md](PRICING_THEORY.md) | 金融原理深度解读、框架总图、模型边界与路线图、FAQ | 先建概念 |
| [PRICING_SOURCE_GUIDE.md](PRICING_SOURCE_GUIDE.md) | 源码精读路径、连续叙事、代码链路走读、字段血缘 | 开始读代码 |
| [PRICING_CASE_STUDY.md](PRICING_CASE_STUDY.md) | 132026.XSHG 全链路实例、树法演示、LSM 演示、隐含反解、树法与 LSM 对照 | 对照真实数值 |
| [PRICING_EXPERIMENT.md](PRICING_EXPERIMENT.md) | 参数实验手册、单券工作台使用说明 | 动手做实验 |

另有三份参考文档保持独立：

| 文档 | 内容 |
| --- | --- |
| [METRIC_FORMULA_HANDBOOK.md](METRIC_FORMULA_HANDBOOK.md) | 全量指标公式速查 |
| [PAGE_METRICS_INDEX.md](PAGE_METRICS_INDEX.md) | 页面→指标对照索引 |
| [PARQUET_DATA_DICTIONARY.md](PARQUET_DATA_DICTIONARY.md) | Parquet 原始字段字典 |

### analysis.py 的职责

analysis.py 不直接读取原始文件，而是在统一面板之上生成页面可直接消费的结果。它承担的主要工作包括：

- 指定交易日的截面快照和分类标签。
- 市场级历史聚合指标。
- 估值分层、事件回溯、债底分析、财通截面和触发监控。
- 因子回测、多头/多空净值和阶段表现。

### 全局样本配置

AnalysisConfig 统一管理页面共享的过滤条件：

- 是否剔除双高。
- 双高价格阈值。
- 双高转股溢价率阈值。
- 最小剩余规模阈值。

所有主要报表都会复用这一配置，从而保证跨页面口径一致。

### 快照构造

prepare_snapshot 是多数页面的上游入口。它会：

1. 取得目标交易日的截面。
2. 剔除停牌券。
3. 定位 5 个交易日前和 20 个交易日前参考日。
4. 计算周度与近 20 日价格、平价、溢价率变化。
5. 汇总近一周估算成交额。
6. 应用全局过滤条件。
7. 附加评级、价格、平价、规模等分类标签。

### 市场历史聚合

aggregate_daily_metrics 将单券面板聚合为市场历史序列，当前输出包括：

- bond_count：在市券数。
- avg_price、median_price：价格均值和中位数。
- avg_parity、median_parity：平价均值和中位数。
- avg_premium、avg_pure_bond_premium、avg_ytm、avg_double_low：估值均值。
- total_remaining_size_billion：存量规模。
- estimated_turnover_billion：估算成交额。
- equal_weight_return、weighted_return：等权和规模加权收益。
- equal_weight_index、weighted_index：累计指数。

市场概览页和方法说明页都高度依赖这张表。

### 估值分层

估值分层页相关入口包括：

- bucket_snapshot：按平价和价格做当前截面分桶。
- build_valuation_history_bundle：按平价分组生成四类历史宽表。

当前历史宽表包括：

- conversion_premium：各平价区间平均转股溢价率。
- pure_bond_premium：各平价区间平均纯债溢价率。
- ytm：各平价区间平均纯债 YTM。
- bond_count：各平价区间转债数量。

80 元以下区间在页面上使用右轴显示，以避免与其余组别量级重叠。

### 因子回测

因子回测由以下函数协同完成：

- _compute_factor_panel：准备可回测样本。
- _build_factor_curves：构造五分位收益、基准和多空曲线。
- build_factor_report：汇总为页面所需结果。

当前回测框架的关键假设是：

- 以当日截面因子值分组。
- 使用次日收益 fwd_return 做验证。
- 采用五分位分组。
- 生成多头、基准和多空三类净值曲线。
- 再按月份和“趋势-波动”状态做切片比较。

### 转股价事件回溯

build_conversion_event_report 的主要流程是：

1. 对转股价历史按转债和事件时间排序。
2. 识别调整前转股价。
3. 依据原因和方向打标签。
4. 向后对齐到最近交易日快照。
5. 计算后 5 日和后 20 日的价格、平价和溢价率变化。

当前实现中，“股票价格”与“股价”类变动原因被纳入条款下修标签。

### 债底分析

build_bond_floor_report 现在输出的是“覆盖现金流现值”，而不是完整理论债底。关键处理包括：

- 贴现率来自 cbond_std_discounts.parquet，并按分析日向后回溯到最近可用日期。
- 现金流支付日优先使用 payment_date_act，缺失时回退到 payment_date。
- 仅保留支付日晚于分析日的现金流记录。
- discount_factor 按百分比口径使用，即折现公式中会除以 100。
- 应计利息来自 cbond_accrued_interest_eod.parquet。
- 页面同时计算全价/净价口径下的覆盖现金流溢价率和债性拆解残差。

由于样本尾部现金流覆盖会快速下降，页面额外提供：

- 自动跳到最近有覆盖的交易日。
- 最小覆盖现金流现值过滤。
- 最少剩余现金流笔数过滤。

### 财通式截面监控

财通页现在由两组结果组成：

- build_ct_cross_section：当前截面表格和分布。
- build_ct_history_bundle：可由当前日频面板直接回推的历史结构图。

其中历史结果包括：

- 各平价分布占比。
- 不同 YTM 转债数量和余额。
- 成交额分布的评级结构和余额结构。
- 偏股平价平均溢价率历史。
- 市场综合隐含波动率中位数。
- 分价位隐含波动率历史。

### 触发监控

build_trigger_monitor 关注三类条款触发：

- 赎回。
- 回售。
- 下修。

输出包含摘要表、监控明细和统一的 x/30 触发进度格式。

## 页面层

### app.py 的职责

app.py 负责：

- 读取用户参数。
- 维护页面级缓存。
- 路由页面。
- 渲染图表和表格。
- 展示方法说明和数据边界。

页面层只做编排，不直接承载核心业务口径。

### 为什么改为按需页面加载

当前应用使用侧边栏 radio 选择页面，再通过 if/elif 按需加载当前页。这样做的主要原因是：

- Streamlit 的 tabs 在刷新时会执行所有页签代码。
- 因子页和债底页计算较重，不适合无条件重算。

### 页面级缓存

当前主要缓存函数包括：

- get_history_cached
- get_snapshot_bundle_cached
- get_valuation_history_cached
- get_factor_report_cached
- get_ct_cross_section_cached
- get_ct_history_cached
- get_trigger_report_cached
- get_detail_cached
- get_conversion_event_report_cached
- get_bond_floor_report_cached
- get_latest_bond_floor_coverage_date_cached

这些缓存位于页面层，用于避免对同一配置重复构建报表。

### 缓存版本控制

市场历史和债底页都引入了 cache version 常量，用于在字段结构变化后主动淘汰旧缓存。这样可以降低新增字段后出现 KeyError 的概率。

## 建议的维护方式

- 新增数据口径：优先放到 data.py。
- 新增分析报表：优先放到 analysis.py。
- 新增页面展示：优先放到 app.py。
- 新增或调整口径：同步更新 README.md 和 PAGE_METRICS_INDEX.md。

## 可继续完善的方向

- 为核心聚合逻辑增加测试。
- 继续优化因子回测性能。
- 将更多页面字段抽成结构化 schema。
- 为部分复杂页面补充示意截图或 FAQ。