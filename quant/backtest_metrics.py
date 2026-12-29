"""回测公共统计与风控指标工具（零 DB/网络依赖，仅用 numpy 与标准库）。

用于统一 `backtest_builtin.py` 与 `backtest_yujie.py` 的口径：
- 双边交易成本（佣金 + 印花税 + 滑点）扣除
- 风险调整指标：年化 Sharpe、盈亏比、Profit Factor、事件序列 MaxDD、P05 尾部收益
- 统计显著性检验：t 统计量与双侧 p 值（正态近似，零 scipy 依赖）
- 同股信号去重叠（避免持仓期重叠导致样本虚增）
- 分年份拆解统计（识别仅在单一牛市有效的策略）
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence

import numpy as np

# A 股双边默认交易成本估算（0.20%）：
# 买入佣金 ~0.025% + 卖出佣金 ~0.025% + 印花税 ~0.05% + 双边滑点 ~0.10%
DEFAULT_ROUND_TRIP_COST = 0.0020


def apply_cost(rets: Sequence[float] | np.ndarray, cost: float = DEFAULT_ROUND_TRIP_COST) -> np.ndarray:
    """扣除双边交易成本与滑点，返回净收益数组。"""
    arr = np.asarray(rets, dtype=float)
    return arr - float(cost)


def dedup_signal_indices(indices: Sequence[int], min_gap: int) -> list[int]:
    """对单只股票按交易日索引做信号去重叠。

    保留首次触发索引，跳过距离上一次保留索引 `< min_gap` 的信号。
    """
    if min_gap <= 1 or len(indices) <= 1:
        return list(indices)
    kept: list[int] = []
    last = -min_gap
    for idx in indices:
        if idx - last >= min_gap:
            kept.append(int(idx))
            last = int(idx)
    return kept


def _two_sided_p_value(t_stat: float) -> float:
    """用标准正态近似计算双侧 p 值（|t| 较大或 n>=30 时与 t 分布接近）。"""
    if not math.isfinite(t_stat):
        return 1.0
    return float(math.erfc(abs(t_stat) / math.sqrt(2.0)))


def _max_drawdown_from_returns(rets: np.ndarray) -> float:
    """按给定收益序列复利估算最大回撤（对数净值防溢出，返回 <= 0 的浮点数）。"""
    if len(rets) == 0:
        return 0.0
    # 防止单笔极端收益 <-100% 导致 log 无定义，同时避免超长序列 cumprod 上溢为 inf
    log_eq = np.cumsum(np.log(np.maximum(1.0 + rets, 1e-6)))
    peaks = np.maximum.accumulate(log_eq)
    drawdowns = np.expm1(log_eq - peaks)
    return float(drawdowns.min()) if len(drawdowns) else 0.0


def compute_portfolio_drawdown(
    records: Iterable[tuple[str, float]],
    cost: float = DEFAULT_ROUND_TRIP_COST,
) -> float:
    """按信号日等权合并收益计算组合级序列最大回撤（避免跨股重叠事件直接连乘失真）。"""
    grouped: dict[str, list[float]] = defaultdict(list)
    for date_str, ret in records:
        if not date_str or ret is None or not math.isfinite(float(ret)):
            continue
        grouped[str(date_str)].append(float(ret) - float(cost))
    if not grouped:
        return 0.0
    daily_rets = np.array([float(np.mean(grouped[d])) for d in sorted(grouped.keys())], dtype=float)
    return _max_drawdown_from_returns(daily_rets)


def compute_return_stats(
    rets: Sequence[float] | np.ndarray,
    baseline_mean: float = 0.0,
    horizon: int = 20,
    cost: float = DEFAULT_ROUND_TRIP_COST,
) -> dict:
    """计算一组持有期前向收益的扣费前/扣费后核心量化统计指标。"""
    arr = np.asarray(rets, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(len(arr))
    if n == 0:
        return {}

    cost = float(cost)
    baseline_mean = float(baseline_mean)
    net = apply_cost(arr, cost)

    gross_mean = float(arr.mean())
    gross_std = float(arr.std(ddof=1)) if n > 1 else 0.0
    net_mean = float(net.mean())
    net_std = float(net.std(ddof=1)) if n > 1 else 0.0

    wins = net[net > 0]
    losses = net[net < 0]
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = float(abs(losses.mean())) if len(losses) else 0.0
    win_loss_ratio = float(avg_win / avg_loss) if (len(wins) and avg_loss > 0) else None
    loss_sum = float(abs(losses.sum())) if len(losses) else 0.0
    profit_factor = float(wins.sum() / loss_sum) if (len(wins) and loss_sum > 0) else None

    # 简单年化夏普代理（假设按持有期独立滚动）
    ann_factor = math.sqrt(252.0 / max(int(horizon), 1))
    sharpe = float((net_mean / net_std) * ann_factor) if (n > 1 and net_std > 0) else 0.0

    # 检验扣费后平均超额收益是否显著异于 0
    net_excess = net_mean - baseline_mean
    if n > 1 and net_std > 0:
        t_stat = float(net_excess / (net_std / math.sqrt(n)))
        p_value = _two_sided_p_value(t_stat)
    else:
        t_stat = 0.0
        p_value = 1.0

    return {
        "n": n,
        "hit_rate": float((arr > 0).mean()),
        "mean_ret": gross_mean,
        "median_ret": float(np.median(arr)),
        "std_ret": gross_std,
        "baseline_mean_ret": baseline_mean,
        "excess": float(gross_mean - baseline_mean),
        "cost": cost,
        "net_hit_rate": float((net > 0).mean()),
        "net_mean_ret": net_mean,
        "net_median_ret": float(np.median(net)),
        "net_excess": float(net_excess),
        "win_loss_ratio": win_loss_ratio,
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "max_drawdown": _max_drawdown_from_returns(net),
        "p05_ret": float(np.percentile(net, 5)),
        "t_stat": t_stat,
        "p_value": p_value,
    }


def compute_yearly_breakdown(
    records: Iterable[tuple[str, float]],
    baseline_by_year: dict[str, float] | None = None,
    horizon: int = 20,
    cost: float = DEFAULT_ROUND_TRIP_COST,
) -> dict[str, dict]:
    """按年份（取 date 前 4 位）拆解收益统计。"""
    grouped: dict[str, list[float]] = defaultdict(list)
    for date_str, ret in records:
        if not date_str or ret is None:
            continue
        year = str(date_str)[:4]
        if len(year) == 4 and year.isdigit():
            grouped[year].append(float(ret))

    out: dict[str, dict] = {}
    for year in sorted(grouped.keys()):
        base = float(baseline_by_year.get(year, 0.0)) if baseline_by_year else 0.0
        stats = compute_return_stats(grouped[year], baseline_mean=base, horizon=horizon, cost=cost)
        if stats:
            out[year] = stats
    return out


def format_assumptions_md(cost: float = DEFAULT_ROUND_TRIP_COST, dedup: bool = False) -> list[str]:
    """生成回测报告中的统一“假设与局限说明”段落。"""
    dedup_text = (
        "已按持有期对单股信号做去重叠（跳过同一股票持仓窗口内重复触发的信号）"
        if dedup
        else "未开启信号去重叠（同一股票连续多日触发会被重复计数，样本并非完全独立）"
    )
    return [
        "## 回测假设与局限说明\n",
        f"- **交易成本**：默认按双边 **{cost * 100:.2f}%** 扣除（约含佣金 + 印花税 + 滑点），可在 CLI 通过 `--cost` 调整。",
        f"- **信号去重**：{dedup_text}。",
        "- **风险指标口径**：`Sharpe` 为按持有期折算的年化夏普代理；`MaxDD` 为事件净收益序列复利估算，不等同于真实资金曲线最大回撤；`t 值 / p 值` 检验扣费后均值相对基准是否显著异于 0（正态近似）。",
        "- **已知偏差提醒**：当前日线库未覆盖历史退市股（存在幸存者偏差），亦未模拟 ST 过滤及涨跌停/停牌不可成交，实盘表现通常低于回测值。\n",
    ]
