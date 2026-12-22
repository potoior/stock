# 量化系统后续发展路线图

> 本文件已与当前架构（飞书 Bot Agent + 56 内置策略 + FastAPI/Vue3 Web 看板）及仓库 Issues `#1`–`#14` 对齐。

## 已完成里程碑

- [x] 《半小时漫画股票实战法》《中国股市操练大全》知识库整理与 `strategy_library.json`（73 策略，72 已实现）
- [x] 56 个内置策略信号引擎（`strategy_engine.py`）与玉姐精选全市场扫描（`yujie_scan.py`）
- [x] 飞书 Bot Function Calling ReAct Agent（跨轮记忆、历史压缩、审计日志、多群广播）
- [x] 定时任务套件（盘前日报、盘后复盘、自选体检、新闻监控/因果推理、到价提醒、交易日记、每周战报）
- [x] **#1 回测统计升级**：`backtest_metrics.py` 补齐双边成本（默认 `0.20%`）、Sharpe、MaxDD、盈亏比、t/p 检验、信号去重叠、分年拆解
- [x] **#2 玉姐无量纲化与诊断**：`near_pct` 替代绝对价差 `near_size`；对齐 `low_pos` 口径；新增 `yujie_diagnostics.py`（RankIC + 10×10 相关性矩阵）
- [x] **#3 策略有效性自动评级**：`backtest_builtin.py` 增加 `classify_strategy_status()`（有效 / 弱有效 / 负超额待优化 / 样本不足 / 仅观察/无信号）
- [x] **#4 风控升级**：`RiskManager` 支持 ATR 动态止损止盈、单笔风险预算仓位与板块集中度上限
- [x] **#5 文档同步**：更新 `README.md` 与本文件，明确量化层 vs 信息辅助层边界
- [x] **#6 沙箱安全加固**：`sandbox_scan.py` 增加 AST 白名单、最小 `SAFE_BUILTINS`、缓存命中安全复检与跨平台 `spawn` 回退
- [x] **#9 数据质量体检**：新增 `data_quality.py` 检测重复日、OHLC 异常、极端跳空、零成交与停更滞后
- [x] **#10 仓库卫生**：清理重复 `a-stock-1.0.0/` 与废弃 Docker 文件，补充关键 ruff 安全规则（`S102/S301/S307`）
- [x] **#11 复权防混写保护**：`data_fetcher.py` 新增 `daily_meta`，禁止 `sina/none` fallback 混写 `tencent/qfq` 缓存
- [x] **#12 回测状态层 schema**：新增 `market_state.py`（`stock_basic`、`trade_calendar`、`daily_state`、`is_tradable()`）
- [x] **#13 财务修复与 PIT 表**：修复北交所 `secid`/`SECUCODE` 映射与缺失估值返回 `None`；新增 `finance_history` 与 `query_finance_pit()`
- [x] **#14 截面因子工具**：新增 `factor_tools.py`（MAD 去极值、Z-score、OLS 市值/行业中性化、RankIC、分层回测）

## 待推进（需外部数据源或独立大重构 PR）

- [ ] **数据接入**：引入 BaoStock / Tushare Pro 等结构化源，填充 `stock_basic`（含退市股）、`trade_calendar`、`daily_state`（ST/停牌/涨跌停/成交额）、`finance_history`（Point-in-Time 财报）与未复权价 + 复权因子
- [ ] **离线存储升级（#9）**：评估将全量日线历史迁移为按年分区 Parquet + DuckDB/Polars
- [ ] **回测覆盖率（#3）**：在全量 DB 上重跑并补充剩余 37 个可离线日线回测的内置策略
- [ ] **工程重构（#7/#8）**：分批拆分 `strategy_engine.py` / `bot_handlers.py` / `api.py`，逐步收敛宽泛 `except Exception:`
