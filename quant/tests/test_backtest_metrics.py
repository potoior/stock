"""backtest_metrics 单元测试：交易成本、风控指标、显著性检验、信号去重与分年拆解。"""

import numpy as np
import pytest

import backtest_metrics as bm


def test_apply_cost():
    rets = [0.05, -0.02, 0.0]
    net = bm.apply_cost(rets, cost=0.002)
    assert net == pytest.approx([0.048, -0.022, -0.002])


def test_dedup_signal_indices():
    indices = [1, 2, 3, 10, 12, 20, 25]
    assert bm.dedup_signal_indices(indices, min_gap=5) == [1, 10, 20, 25]
    assert bm.dedup_signal_indices(indices, min_gap=1) == indices
    assert bm.dedup_signal_indices([], min_gap=5) == []


def test_compute_return_stats_core_fields():
    rets = [0.05, -0.02, 0.04, -0.01, 0.03]
    stats = bm.compute_return_stats(rets, baseline_mean=0.01, horizon=20, cost=0.002)
    assert stats["n"] == 5
    assert stats["hit_rate"] == pytest.approx(3 / 5)
    assert stats["mean_ret"] == pytest.approx(0.018)
    assert stats["net_mean_ret"] == pytest.approx(0.016)
    assert stats["net_excess"] == pytest.approx(0.006)
    assert stats["win_loss_ratio"] is not None and stats["win_loss_ratio"] > 0
    assert stats["profit_factor"] is not None and stats["profit_factor"] > 1
    assert np.isfinite(stats["sharpe"])
    assert stats["max_drawdown"] <= 0.0
    assert np.isfinite(stats["t_stat"])
    assert 0.0 <= stats["p_value"] <= 1.0


def test_compute_return_stats_empty():
    assert bm.compute_return_stats([]) == {}
    assert bm.compute_return_stats([np.nan, np.inf]) == {}


def test_compute_return_stats_all_wins():
    stats = bm.compute_return_stats([0.02, 0.03, 0.04], baseline_mean=0.0, horizon=10, cost=0.002)
    assert stats["net_hit_rate"] == pytest.approx(1.0)
    assert stats["win_loss_ratio"] is None
    assert stats["profit_factor"] is None
    assert stats["max_drawdown"] == pytest.approx(0.0)


def test_compute_return_stats_t_stat_significance():
    # 明确正收益样本应具有显著正向 t 值和低 p 值
    rets = [0.03, 0.035, 0.028, 0.032, 0.031, 0.029, 0.033, 0.034] * 5
    stats = bm.compute_return_stats(rets, baseline_mean=0.0, horizon=20, cost=0.002)
    assert stats["t_stat"] > 2.0
    assert stats["p_value"] < 0.05


def test_compute_yearly_breakdown():
    records = [
        ("20230105", 0.02),
        ("20230610", 0.04),
        ("20240201", -0.03),
        ("20240901", 0.01),
    ]
    yearly = bm.compute_yearly_breakdown(
        records,
        baseline_by_year={"2023": 0.01, "2024": -0.005},
        horizon=20,
        cost=0.002,
    )
    assert list(yearly.keys()) == ["2023", "2024"]
    assert yearly["2023"]["n"] == 2
    assert yearly["2023"]["net_mean_ret"] == pytest.approx(0.028)
    assert yearly["2023"]["net_excess"] == pytest.approx(0.018)
    assert yearly["2024"]["n"] == 2
    assert yearly["2024"]["net_mean_ret"] == pytest.approx(-0.012)
    assert yearly["2024"]["net_excess"] == pytest.approx(-0.007)


def test_format_assumptions_md():
    lines_dedup = bm.format_assumptions_md(cost=0.002, dedup=True)
    text_dedup = "\n".join(lines_dedup)
    assert "0.20%" in text_dedup
    assert "已按持有期对单股信号做去重叠" in text_dedup
    assert "幸存者偏差" in text_dedup

    lines_raw = bm.format_assumptions_md(cost=0.003, dedup=False)
    text_raw = "\n".join(lines_raw)
    assert "0.30%" in text_raw
    assert "未开启信号去重叠" in text_raw


def test_compute_portfolio_drawdown():
    # 同日等权平均后：day1=+0.10, day2=-0.05, day3=+0.02（扣费 0）
    records = [
        ("20240101", 0.20),
        ("20240101", 0.00),
        ("20240102", -0.10),
        ("20240102", 0.00),
        ("20240103", 0.02),
    ]
    dd = bm.compute_portfolio_drawdown(records, cost=0.0)
    assert dd == pytest.approx(-0.05)
    assert bm.compute_portfolio_drawdown([]) == 0.0
