# 页面指标手册

## 使用说明

本文件集中维护整个 Streamlit 项目的页面口径与指标计算细节，替代原先分散在 docs/pages 下的多份页面文档。每一节会说明：

1. 页面用途。
2. 核心指标和图表的计算口径。
3. 需要关注的数据边界或过滤条件。
4. 对应代码入口。

## 快速导航

1. 项目关键指标公式手册
2. 市场概览
3. 周度复盘
4. 估值分层
5. 转股价事件
6. 债底分析
7. 财通式截面监控
8. 时间序列
9. 触发监控
10. 评级与行业分析
11. 因子表现
12. 个券明细
13. 方法说明

## 全局口径

- 全局样本过滤由 AnalysisConfig 控制，包括是否剔除双高、双高阈值和最小剩余规模阈值。
- 页面共用的日频面板来自 load_panel，核心统一口径包括 market_price、pure_bond_value、pure_bond_premium、estimated_turnover_billion 等衍生列。
- 当前代码完全基于 parquet-only 数据流。
- 市场历史和债底分析使用页面级 cache version 处理字段升级后的旧缓存兼容问题。

## 1. 项目关键指标公式手册

项目级公式已经单独抽到 [docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md)。

这份手册专门维护三类内容：

- 统一记号和变量定义
- 关键指标的标准公式写法
- 每个公式的变量解释、输出单位和代码来源

如果你是按问题来查，建议直接跳到以下位置：

- 价格、平价、溢价率、YTM：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L54)
- 规模、成交额、未转股比例：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L109)
- 日收益、周收益、近 20 日变化：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L143)
- 市场聚合指标与指数：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L192)
- 债底分析公式：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L246)
- 转股价事件后表现公式：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L311)
- 因子回测公式：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L350)
- 条款监控公式：[docs/METRIC_FORMULA_HANDBOOK.md](docs/METRIC_FORMULA_HANDBOOK.md#L399)

## 2. 市场概览

### 页面用途

市场概览页用于从全历史时间序列角度观察可转债市场的价格、平价、规模和成交情况。

### 核心指标口径

- 样本券数：当前分析日、在统一过滤条件下保留的转债只数。
- 等权指数：使用样本内个券 daily_return 的简单平均作为日收益，并从 100 开始累计净值。
- 加权指数：使用 remaining_size 作为权重计算 weighted_return，并从 100 开始累计净值。
- 全市场可转债规模：按交易日汇总 remaining_size_billion，单位为亿元。
- 估算成交额：使用 remaining_size 或 total_issue_size 与 turnover_rate 近似计算，单位为亿元。
- 均价：样本内 market_price 的算术平均值。
- 价格中位数：样本内 market_price 的中位数。
- 平价均值：样本内 conversion_value 的算术平均值。
- 平价中位数：样本内 conversion_value 的中位数。
- 转股溢价率：样本内 conversion_premium 的均值并乘以 100。
- 纯债 YTM：样本内 yield_to_maturity 的均值并乘以 100。
- 估值快照：包含当前值、5 个交易日前、10 个交易日前、全历史均值和全历史分位。

### 图表说明

- 主图左轴：转债等权指数、转债加权指数。
- 主图右轴：估算成交额柱状图。
- 次级图 1：全市场可转债规模时序走势。
- 次级图 2：在市个数时序走势。
- 次级图 3：价格中位数和平价中位数合并时序图。

### 使用提醒

- 页面中的全部历史指标都基于当前侧边栏过滤条件实时重算。
- 如果历史缓存中缺少新增字段，页面会优先用 cache version 失效旧缓存；如仍有异常，可手动刷新缓存。

### 对应实现

- 历史聚合入口：aggregate_daily_metrics
- 估值快照入口：valuation_summary_table
- 页面渲染：render_market_page

## 3. 周度复盘

### 页面用途

周度复盘页从行业、评级、风格和个券涨跌幅角度回顾近一周市场表现。

### 核心指标口径

- 周度参考日：当前分析日前第 5 个交易日。
- 周度收益：$\mathrm{week\_return}=\dfrac{\mathrm{market\_price}}{\mathrm{week\_ref\_price}}-1$。
- 行业复盘：按 industry_name 聚合周度收益、样本数、平均价格和平均转股溢价率。
- 评级复盘：按 credit_group 聚合。
- 风格复盘：按 style_group 聚合，当前规则为低价、中价、高价三档。
- 周度领涨/领跌：按周度收益排序后的前 10 和后 10 个券。

### 对应实现

- 快照构造：prepare_snapshot
- 周度分组表：build_weekly_review
- 页面渲染：render_review_page

## 4. 估值分层

### 页面用途

估值分层页用于观察当前截面上，不同平价区间和价格区间对应的溢价率与债性特征，并通过历史时序查看分层结构变化。

### 核心指标口径

- 平价：$\mathrm{conversion\_value}$。
- 转股溢价率：$100\times \mathrm{conversion\_premium}$。
- 纯债溢价率：$100\times \mathrm{pure\_bond\_premium}$。
- 纯债 YTM：$100\times \mathrm{yield\_to\_maturity}$。
- 分平价统计：按 parity_group 聚合样本数、平均价格、平均平价、平均转股溢价率和平均双低。
- 分价格统计：按 price_group 聚合样本数、平均转股溢价率、平均纯债溢价率和平均纯债 YTM。

### 历史时序图口径

- 各平价区间转股溢价率历史时序。
- 各平价区间纯债溢价率历史时序。
- 各平价区间纯债 YTM 历史时序。
- 各平价区间转债数量历史时序。

平价分组规则为：80 元以下、80-95 元、95-110 元、110-125 元、125 元以上。80 元以下区间在页面上使用右轴显示。

### 对应实现

- 分桶统计：bucket_snapshot
- 历史时序：build_valuation_history_bundle
- 页面渲染：render_valuation_page

## 5. 转股价事件

### 页面用途

转股价事件页用于整理历史转股价变动事件库，并对下调事件做年度统计、类型拆分和事件后表现回看。

### 核心指标口径

- 事件源：cbond_conversion_prices.parquet 中的转股价历史记录。
- 事件日期：$\mathrm{event\_date}=\operatorname{coalesce}(\mathrm{effective\_date},\mathrm{info\_date})$。
- 调整前转股价：$\mathrm{previous\_conversion\_price}=\mathrm{shift}_1(\mathrm{conversion\_price})$。
- 事件标签：
	- 首条记录标记为“初始转股价”。
	- 调整后转股价低于前值且原因为“股票价格”“股价”或包含“下修”时，标记为“条款下修”。
	- 调整后转股价低于前值且原因为派现、送转股、送股、转增等除权事项时，标记为“除权下调”。
	- 其他价格下调标记为“其他下调”。
	- 调整后转股价高于前值时，标记为“转股价上调”。
- 事件日行情：在统一日频面板中按转债代码和事件日期向后对齐到最近交易日，提取事件日价格、平价、转股溢价率、纯债溢价率和纯债 YTM。
- 后续表现：
	- 后 5 日和后 20 日价格涨跌幅。
	- 后 5 日和后 20 日溢价率变化。
	- 后 5 日和后 20 日平价变化。

### 使用提醒

- 页面采用统一过滤口径，因此双高过滤和最小剩余规模设置会影响事件日行情和后续表现样本。
- 历史事件总数来自转股价变动库本身，不等于当前仍在交易的转债数量。

### 对应实现

- 事件构建：build_conversion_event_report
- 页面渲染：render_conversion_event_page

## 6. 债底分析

### 页面用途

债底分析页将已入库的未来现金流记录、标准贴现率与应计利息拼接，用于估算当前样本的覆盖现金流现值，并和指标纯债价值、市场净价/全价做对照。

### 核心指标口径

- 截面样本：来自指定交易日快照，并沿用全局过滤条件。
- 标准贴现率：使用 cbond_std_discounts.parquet，按转债代码和分析日向后回溯到最近可用日期进行对齐。
- 应计利息：使用 cbond_accrued_interest_eod.parquet，按分析日向后回溯到最近可用交易日，并映射到当前快照。
- 现金流来源：使用 cbond_cash_flows.parquet。
- 支付日口径：优先使用 payment_date_act；缺失时回退到 payment_date。
- 覆盖现金流：仅保留支付日晚于当前分析日的记录。
- 现金流金额：优先使用 tax 后 cash_flow；缺失时回退到 cash_flow_pretax。
- 覆盖现金流现值：
	- $\tau = \dfrac{\mathrm{payment\_date\_used}-\mathrm{as\_of\_date}}{365.25}$
	- $PV = \dfrac{CF}{\left(1+\dfrac{r}{100}\right)^{\tau}}$
	- $\mathrm{theoretical\_bond\_floor}=\sum PV$
- 当前全价：$\mathrm{dirty\_price\_basis}=\operatorname{coalesce}(\mathrm{dirty\_price},\mathrm{clean\_price}+\mathrm{accrued\_interest})$。
- 当前净价：$\mathrm{clean\_price\_basis}=\operatorname{coalesce}(\mathrm{clean\_price},\mathrm{dirty\_price}-\mathrm{accrued\_interest})$。
- 全价覆盖现金流溢价率：$\dfrac{\mathrm{dirty\_price\_basis}}{\mathrm{theoretical\_bond\_floor}}-1$。
- 净价覆盖现金流溢价率：$\dfrac{\mathrm{clean\_price\_basis}}{\mathrm{theoretical\_bond\_floor}}-1$。
- 全价债性拆解残差：$\mathrm{dirty\_price\_basis}-\mathrm{theoretical\_bond\_floor}$。
- 净价债性拆解残差：$\mathrm{clean\_price\_basis}-\mathrm{theoretical\_bond\_floor}$。
- 指标债底偏离：$\dfrac{\mathrm{pure\_bond\_value}}{\mathrm{theoretical\_bond\_floor}}-1$。
- 现金流覆盖率：$\dfrac{N_{\mathrm{covered}}}{N_{\mathrm{sample}}}$。
- 页面过滤：可进一步设置最小覆盖现金流现值和最少剩余现金流笔数。

### 使用提醒

- 当前 parquet 中的现金流记录不是完整存续期现金流曲线，因此该页展示的是覆盖现金流现值，不是完整债券定价模型下的理论债底。
- 越接近样本末端，未来支付记录覆盖通常越少；在最新交易日可能出现覆盖券数为 0 的情况。
- 页面支持自动跳到最近有现金流覆盖的交易日。
- 页面支持全价/净价口径切换。

### 对应实现

- 报表构建：build_bond_floor_report
- 页面渲染：render_bond_floor_page

## 7. 财通式截面监控

### 页面用途

财通式截面监控页吸收周报类框架的截面统计方式，用当前分析日快照从价格、平价、溢价率、成交额、YTM、IV、评级和行业多个维度观察市场结构，并补充一组可直接由日频面板回推的历史监控图。

### 当前截面指标

- 价格区间分布：按 price_fine_group 统计券数和占比。
- 平价区间分布：按 parity_fine_group 统计券数和占比。
- 多分类转股溢价率：分别按平价、余额和评级聚合平均转股溢价率。
- 成交额相关：使用近一周汇总的 week_turnover_billion，分别按评级和余额分类。
- 多分类纯债 YTM：观察不同价格区间的平均 YTM 与正收益样本数量。
- 多平价隐含波动率：按平价区间统计 iv_pct 中位数。
- 各评级分布：按 rating_bucket 汇总券数和平均转股溢价率。
- 个券收盘汇总：展示当前价格、平价、转股溢价率、YTM、余额、未转股比例和最新转股价。

### 历史监控图口径

- 各平价分布：按交易日统计不同 parity_fine_group 的样本占比，并使用堆叠面积图展示。
- 不同 YTM 转债数量：按交易日统计 YTM>0、YTM>3%、3%<YTM<=5% 的券数。
- 不同 YTM 转债余额：按交易日统计上述三类样本的 remaining_size_billion 汇总值。
- 偏股平价平均溢价率：在 conversion_value > 85 的样本中，按日计算平均转股溢价率。
- 成交额分布-分评级：按 rating_bucket 汇总 estimated_turnover_billion 的日度占比。
- 成交额分布-分余额：按 size_group 汇总 estimated_turnover_billion 的日度占比。
- 市场综合波动率中位数：按日统计 iv_pct 中位数。
- 分价位隐含波动率：按价格区间分组统计 iv_pct 中位数。

### 数据边界

- 当前历史图仅覆盖可以由现有日频面板直接回推的指标。
- 需要基金持仓、账户分层或外部仓位数据的图表不在当前实现范围内。

### 对应实现

- 结果构造：build_ct_cross_section、build_ct_history_bundle
- 页面渲染：render_ct_cross_section_page

## 8. 时间序列

### 页面用途

时间序列页集中展示周报附件类历史监控图，覆盖财通式截面历史图之外的补充市场观察指标。

### 当前历史图口径

- 各价位到期收益率：分别统计价格低于 70、90 到 100、100 到 115 区间的平均纯债 YTM。
- 异常转债的成交额：按双高阈值识别异常样本，统计其 estimated_turnover_billion 及其占全市场成交额的比例。
- 剔除银行后的转债价格均值与溢价率走势：在 industry_name 不含“银行”的样本中，统计均价与平均转股溢价率。
- 剔除银行后的全市场加权转债价格均值与溢价率走势：在剔除银行样本上，按 remaining_size 加权统计均价与转股溢价率。
- 全市场平均与加权转股溢价率：在当前过滤样本中，同时展示转股溢价率的简单均值与按 remaining_size 加权均值。
- 全市场剩余面额（亿）：按交易日汇总 remaining_size_billion。
- 全市场换手：按交易日计算 $100 \times \dfrac{\sum \mathrm{estimated\_turnover\_billion}}{\sum \mathrm{remaining\_size\_billion}}$。
- 全市场截面波动：按交易日计算样本内 daily_return 的截面标准差，并乘以 100 转成百分比口径。

### 对应实现

- 结果构造：build_attachment_chart_bundle
- 页面渲染：render_attachment_gallery_page

## 9. 触发监控

### 页面用途

触发监控页用于跟踪赎回、回售和下修相关条款的最新状态。

### 核心指标口径

- 赎回监控样本：$\mathrm{call\_status}>0$ 或 $\mathrm{if\_call}=\mathrm{True}$ 的转债。
- 回售监控样本：$\mathrm{put\_status}>0$ 的转债。
- 下修监控样本：$\mathrm{conversion\_price\_reset\_status}>0$ 的转债。
- 触发进度：将累计触发天数格式化为 $x/30$。
- 最高状态代码：对应监控表中状态码列的最大值，用于摘要面板快速识别风险等级。

### 输出内容

- 监控摘要：三类监控的样本数和最高状态代码。
- 赎回监控：展示触发天数、触发价格和赎回价格。
- 回售监控：展示触发天数、触发价格和回售价格。
- 下修监控：展示触发天数和下修触发价格。

### 对应实现

- 结果构造：build_trigger_monitor
- 页面渲染：render_trigger_page

## 10. 评级与行业分析

### 页面用途

评级与行业分析页用于补充财通式截面之外的评级和行业维度观察。

### 核心指标口径

- 各评级均价：按 rating_bucket 计算 market_price 平均值。
- 各评级分布与溢价率：按 rating_bucket 汇总券数与平均转股溢价率。
- 各行业偏股平价溢价率：在 conversion_value > 85 的样本中，按行业统计当前偏股溢价率、周变化、近 20 日变化和样本数。
- 各行业平均价格涨跌幅：按行业统计均价、周涨幅和近 20 日涨幅。
- 各行业平价：按行业统计当前平价、周涨幅和近 20 日涨幅。

### 对应实现

- 结果构造：build_ct_cross_section
- 页面渲染：render_rating_industry_page

## 11. 因子表现

### 页面用途

因子表现页用于检验常见转债截面因子在历史样本中的多头、多空和阶段性表现。

### 核心指标口径

- 因子样本：基于统一过滤后的日频面板，要求 $\mathrm{fwd\_return}$ 与对应因子值非空。
- 因子集合：当前包括价格、转股溢价率、纯债溢价率、纯债 YTM、双低和隐含波动率。
- 分组方式：每个交易日对单个因子做五分位划分，形成 Q1 到 Q5。
- 多头收益：使用 Q1 分组的次日收益均值累计得到。
- 多空收益：使用 $Q1-Q5$ 的次日收益差累计得到。
- 基准收益：当日样本内 $\mathrm{fwd\_return}$ 的简单平均。
- 当月、年内、样本期收益：通过 $\prod_t(1+r_t)-1$ 计算。
- 分阶段收益：按月份切片比较各分位收益。
- 分状态收益：按市场状态 趋势-波动 切片比较各分位收益。

### 数据边界

- 因子回测使用次日收益验证，不代表可交易策略的完整成交成本表现。
- 当某个交易日样本数不足以形成五分位时，该日不会进入有效回测样本。

### 对应实现

- 因子样本准备：_compute_factor_panel
- 核心回测：_build_factor_curves
- 报表入口：build_factor_report
- 页面渲染：render_factor_page

## 12. 个券明细

### 页面用途

个券明细页提供单券级别的完整筛选表，用于从当前截面中快速定位目标转债。

### 核心字段口径

- 价格：market_price。
- 平价：conversion_value。
- 转股溢价率：conversion_premium_pct。
- 纯债价值：pure_bond_value。
- 纯债溢价率：pure_bond_premium_pct。
- 纯债 YTM：yield_to_maturity_pct。
- 双低：double_low_factor。
- 剩余规模：remaining_size_billion。
- 换手率：turnover_rate_pct。
- 周度收益：week_return_pct。
- 赎回风险：由 call_status 与 if_call 共同判断的布尔标签。

### 对应实现

- 结果构造：build_detail_table
- 页面渲染：render_detail_page

## 13. 方法说明

### 页面用途

方法说明页不展示新的统计结果，而是汇总整个项目的数据边界、样本范围、过滤条件和方法假设。

### 主要说明项

- 数据目录：当前页面实际使用的数据目录。
- 样本起止：从统一日频面板中提取的最早和最晚交易日。
- 历史覆盖：按交易日序列估算的样本覆盖年数与交易日数量。
- 覆盖转债只数：整个历史面板中出现过的转债累计只数。
- 当前过滤：展示双高过滤和最小剩余规模等配置。
- 因子回测：说明当前因子检验采用日度调仓、次日收益验证和五分位分组。
- 估算成交额：说明成交额为近似值而非逐笔成交统计。
- 周报映射：说明哪些周报框架指标已落地，哪些仍依赖额外权益侧或持仓侧数据。

### 对应实现

- 数据概览：data_overview
- 页面渲染：render_method_page