# 可转债分析框架

## 项目简介

这是一个基于 Streamlit 的可转债分析项目，数据源来自本地 RQData 导出的 parquet 文件。项目目标是把价格、估值、评级、行业、条款、转股价变动、现金流和贴现率等多类数据整合成一个可交互的分析框架，用于支持：

- 市场概览与全历史监控
- 周度复盘与风格比较
- 估值分层与历史分组时序
- 转股价事件库与下修回溯
- 基于覆盖现金流现值的债底分析
- 财通式截面监控与历史结构图
- 赎回、回售、下修触发监控
- 评级行业观察、因子回测与个券筛选

## 目录结构

```text
cbond/
├── app.py
├── requirements.txt
├── README.md
├── docs/
│   ├── CODE_GUIDE.md
│   ├── METRIC_FORMULA_HANDBOOK.md
│   ├── PAGE_METRICS_INDEX.md
│   ├── PARQUET_DATA_DICTIONARY.md
│   ├── PRICING_THEORY.md
│   ├── PRICING_SOURCE_GUIDE.md
│   ├── PRICING_CASE_STUDY.md
│   └── PRICING_EXPERIMENT.md
└── cbond_app/
    ├── __init__.py
    ├── data.py
    ├── analysis.py
    └── pricer.py
```

当前应用入口只有 app.py；项目中不再维护单独的 main.py 启动层。

## 模块职责

- app.py：页面编排层，负责参数输入、缓存编排、页面路由和图表渲染。
- cbond_app/data.py：数据装载层，负责读取 parquet、清洗字段并构建统一日频分析面板。
- cbond_app/analysis.py：分析计算层，负责快照、历史聚合、专题报表和监控结果生成。
- cbond_app/pricer.py：可复用定价内核，负责 MR 树定价的输入重建、条款回溯、隐含参数反解和节点可视化输出。
- docs/CODE_GUIDE.md：代码结构和关键函数走读。
- docs/PRICING_THEORY.md：可转债定价理论、框架、模型边界与 FAQ。
- docs/PRICING_SOURCE_GUIDE.md：源码精读路线、树法/LSM 核心逻辑与字段血缘。
- docs/PRICING_CASE_STUDY.md：132026.XSHG 的全链路定价案例。
- docs/PRICING_EXPERIMENT.md：参数敏感性实验与单券工作台说明。
- docs/METRIC_FORMULA_HANDBOOK.md：项目关键指标的公式手册，集中维护符号、公式和变量解释。
- docs/PAGE_METRICS_INDEX.md：合并后的页面指标手册，集中维护所有页面口径与计算细节。
- docs/PARQUET_DATA_DICTIONARY.md：数据目录下各 parquet 的字段、主键、用途和可关联指标说明。

## 数据依赖

默认数据目录由 cbond_app/data.py 中的 DEFAULT_DATA_PATH 指定。当前项目读取以下 parquet 文件：

- cbond_instruments.parquet
- cbond_instrument_industrys.parquet
- cbond_credit_ratings.parquet
- cbond_call_announcements.parquet
- cbond_accrued_interest_eod.parquet
- cbond_conversion_prices.parquet
- cbond_conversion_infos.parquet
- cbond_cash_flows.parquet
- cbond_put_infos.parquet
- cbond_call_infos.parquet
- cbond_is_suspended.parquet
- cbond_close_prices.parquet
- cbond_indicators.parquet
- cbond_std_discounts.parquet

这些文件共同组成完整的可转债日频分析面板。当前代码已切换为 parquet-only 方案，不再依赖旧 CSV 口径。

## 运行方式

```bash
streamlit run app.py
```

## 页面说明

- 市场概览：展示等权/加权指数、估算成交额、市场规模、在市个数，以及价格中位数和平价中位数时序。
- 周度复盘：从行业、评级、风格和领涨领跌个券角度回顾近一周表现。
- 估值分层：按平价和价格观察估值差异，并展示各平价区间转股溢价率、纯债溢价率、YTM 和券数的历史时序。
- 转股价事件：汇总历史转股价变动，区分条款下修、除权下调、其他下调和上调，并统计事件后表现。
- 债底分析：结合标准贴现率、应计利息与已覆盖未来现金流，支持自动跳到最近有覆盖的交易日，并可切换全价/净价口径。
- MR定价复现：按 可转债模型的参数选择_MR.doc 的缺省参数重建输入项，使用反推正股价、覆盖现金流现值和二叉树条款代理回溯，节点比较继续持有、转股、回售、赎回和下修，并补充隐含波动率、隐含 OAS、树节点样本和单券敏感性分析。
- 树路径可视化：针对单券展示 rollback 早期层级的节点动作、上下行连线、节点价值热力图、最优动作路径和条款触发时间轴，用于检查条款代理在树上的落点。
- 财通截面：展示价格、平价、溢价率、成交额、YTM、IV 等截面分布，并补充分平价分布、YTM 数量/余额、成交额结构、隐波与偏股溢价率等历史走势。
- 触发监控：跟踪赎回、回售、下修相关状态。
- 评级行业：查看评级和行业维度的截面对比。
- 因子表现：展示五分位回测、多头、多空和分阶段表现。
- 个券明细：输出单券级别筛选表。
- 方法说明：汇总数据边界、当前过滤参数和实现假设。

页面口径与指标计算细节统一维护在 docs/PAGE_METRICS_INDEX.md。
公式级别的统一定义维护在 docs/METRIC_FORMULA_HANDBOOK.md。
数据目录级别的数据字典维护在 docs/PARQUET_DATA_DICTIONARY.md。

## 数据流

项目的数据流为：

1. data.py 读取并合并原始 parquet，构造统一日频面板。
2. pricer.py 在可复用层生成 MR 树定价输入、估值、反解和节点可视化结果。
3. analysis.py 在面板上生成快照、历史聚合和专题报表，并编排定价内核输出。
4. app.py 基于当前页面按需读取缓存结果并渲染。

这套分层的目标是：

- 页面层不直接处理原始数据细节。
- 分析逻辑可被多个页面复用。
- 数据更新、缓存失效和页面性能控制都集中在固定入口中维护。

## 关键口径说明

- 市场价格口径：优先使用 dirty_price，缺失时回退到 clean_price。
- 纯债价值口径：pure_bond_value 为空时回填 pure_bond_value_1。
- 纯债溢价率口径：优先使用 pure_bond_value_premium，再回填 pure_bond_value_premium_1 和 pretax 版本。
- 估算成交额：使用 remaining_size 或 total_issue_size 与 turnover_rate 近似计算，单位为亿元。
- 转股价事件页：将“股票价格”类原因归入条款下修标签。
- 债底分析页：当前展示的是覆盖现金流现值，不是完整理论债底；现金流支付日优先使用 payment_date_act，贴现率按百分比口径使用 discount_factor / 100 折现。
- 财通截面历史图：仅补充能直接由当前日频面板回推的历史图；需要外部持仓或专门口径定义的图不在当前实现范围内。

## 缓存机制

项目同时使用两层缓存：

- data.py 的 LRU 缓存：面向底层文件读取，缓存键绑定文件修改时间和文件大小。
- app.py 的 Streamlit cache_data：面向页面结果缓存，避免重复构建快照和报表。

其中市场历史和债底分析已引入 cache version，用于在字段结构调整后主动失效旧缓存。如果数据或代码更新后页面仍显示旧结果，可在侧边栏点击“强制刷新数据缓存”。

## 建议阅读顺序

1. README.md
2. docs/CODE_GUIDE.md
3. docs/METRIC_FORMULA_HANDBOOK.md
4. docs/PAGE_METRICS_INDEX.md
5. docs/PARQUET_DATA_DICTIONARY.md
6. cbond_app/data.py
7. cbond_app/analysis.py
8. app.py