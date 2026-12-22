# A股量化分析与监控系统

基于《半小时漫画股票实战法》《中国股市操练大全》及自定义规则搭建的 A 股量化分析系统，核心包含 **内置策略信号引擎、飞书 Bot Agent、回测与诊断工具、风控模块、定时推送与 FastAPI/Vue3 Web 看板**。

> [!IMPORTANT]
> **量化决策层 vs 信息辅助层边界说明**：
> - **有历史统计支撑的量化层**：`strategy_engine.py`、`yujie_scan.py`、`backtest_builtin.py`、`backtest_yujie.py`、`backtest_metrics.py`、`yujie_diagnostics.py`、`factor_tools.py`、`risk_manager.py`。
> - **信息辅助 / 定性解读层**（无历史回测胜率保证，仅供参考）：`news_digest.py`、`news_monitor.py`、`news_reasoning.py`、LLM 解读、部分主观战法策略。

## 当前架构（`quant/`）

| 层级 | 主要模块 | 说明 |
|------|----------|------|
| **交互与推送** | `feishu_bot.py` / `bot_handlers.py` / `feishu_bot_tools.py` / `feishu.py` / `feishu_image.py` | 飞书长连接 Function Calling Agent、多群广播、matplotlib 图表 |
| **Web 层** | `api.py` + `web/` | FastAPI 后端 + Vue 3 + ECharts 前端 |
| **策略与选股** | `strategy_engine.py` / `strategy_indicators.py` / `strategy_conditions.py` / `market_scan.py` / `yujie_scan.py` / `sandbox_scan.py` | 56 个内置策略信号引擎、自定义条件编译、玉姐精选（`near_pct` 无量纲）、受限沙箱一句话选股 |
| **回测与诊断** | `backtest_builtin.py` / `backtest_yujie.py` / `backtest_metrics.py` / `yujie_diagnostics.py` / `factor_tools.py` | 扣费前/后净收益、Sharpe、MaxDD、盈亏比、t/p 值、信号去重叠、分年拆解、RankIC 与相关性矩阵、截面因子中性化与分层回测 |
| **数据与质量** | `data_fetcher.py` / `data_quality.py` / `stock_finance.py` / `stock_names.py` / `stock_market_extras.py` | 腾讯/新浪日 K（`daily_meta` 口径防混写）、东财财务（含北交所映射）、数据质量体检 |
| **风控与模拟盘** | `risk_manager.py` / `portfolio.py` / `executor.py` / `agent_engine.py` / `ai_decider.py` | 固定/ATR 动态止损止盈、单笔风险预算仓位、行业集中度上限 |
| **定时与复盘** | `daily_scan.py` / `watchlist_check.py` / `alerts.py` / `journal.py` / `signal_tracker.py` / `weekly_report.py` | 盘前日报、盘后复盘、持仓体检、到价提醒、交易日记、每周战报 |
| **配置** | `config_store.py` | `config.json` 唯一原子读写入口 |

更详细的开发约定与工具清单见 [AGENTS.md](AGENTS.md)。

## 常用命令

```bash
cd quant

# 运行测试（Linux 环境建议加 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1）
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest

# 回测（默认双边成本 0.20%，开启单股信号去重叠）
python backtest_builtin.py backtest --cost 0.0020
python backtest_yujie.py backtest --cost 0.0020

# 玉姐 10 条子规则量化诊断（RankIC + 相关性矩阵）
python yujie_diagnostics.py --limit 300 --horizon 20 --cost 0.0020

# 日线数据质量体检
python data_quality.py --limit 500

# 启动 API 服务（默认端口 18000）
python api.py
```

## 统计量化升级路线

围绕仓库 Issues 持续推进：
1. **已完成核心代码**：扣费/风险/显著性/去重/分年回测（#1）、玉姐 `near_pct` 无量纲化与子规则诊断（#2）、`RiskManager` ATR/风险预算/板块上限（#4）、`sandbox_scan.py` AST 白名单与跨平台兼容（#6）、`daily_meta` 防混写保护（#11）、北交所代码映射与缺失估值返回 `None`（#13）、数据质量体检脚本（#9）、截面因子预处理与分层回测工具（#14）。
2. **后续待推进**：补齐 56 个内置策略回测覆盖率（#3）、引入含 ST/停牌/涨跌停/退市股与 Point-in-Time 财报的结构化数据源（#12、#13）、拆分核心大文件与收敛宽泛异常（#7、#8）。

## 配置与数据说明

- `config.json`、`.env`、`*.db` 均已在 `.gitignore` 中，请勿提交。
- 首次使用请复制 `quant/config.example.json` 为 `quant/config.json`，`quant/.env.example` 为 `quant/.env`。
- 当前 `stock_cache.db` 尚未覆盖历史退市股、历史 ST 与涨跌停不可成交模拟，**所有回测报告均显式标注该局限**。

## 免责声明

**本项目仅供学习和研究，不构成任何投资建议。** 回测结果不代表未来表现，实盘前务必充分模拟验证。
