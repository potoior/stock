"""factor_tools 单元测试：去极值、标准化、中性化、RankIC 与分层回测。"""

import numpy as np
import pandas as pd
import pytest

import factor_tools as ft


def test_winsorize_mad_clips_outliers():
    s = pd.Series([1.0, 2.0, 2.1, 1.9, 2.2, 1.8, 100.0, np.nan])
    w = ft.winsorize_mad(s, n_mad=3.0)
    assert np.isnan(w.iloc[-1])
    assert w.max() < 5.0
    assert w.iloc[1] == pytest.approx(2.0)  # 中位数附近不受影响


def test_zscore_standardizes():
    s = pd.Series([10.0, 20.0, 30.0, 40.0, 50.0])
    z = ft.zscore(s)
    assert z.mean() == pytest.approx(0.0, abs=1e-9)
    assert z.std(ddof=1) == pytest.approx(1.0, abs=1e-9)


def test_neutralize_ols_removes_size_and_industry_bias():
    rng = np.random.default_rng(7)
    n = 120
    size = rng.normal(10.0, 1.0, n)
    industry = pd.Series(["银行" if i % 2 == 0 else "科技" for i in range(n)])
    alpha = rng.normal(0.0, 0.5, n)
    factor = pd.Series(2.0 * size + np.where(industry == "银行", 5.0, -5.0) + alpha)

    resid = ft.neutralize_ols(factor, size=pd.Series(size), industry=industry)
    # 中性化后与市值相关性应接近 0，两行业均值差应接近 0
    assert abs(resid.corr(pd.Series(size))) < 1e-6
    assert abs(resid[industry == "银行"].mean() - resid[industry == "科技"].mean()) < 1e-6


def test_quantile_backtest_monotonic_factor():
    rng = np.random.default_rng(42)
    rows = []
    for d in ("20240101", "20240201", "20240301"):
        for i in range(50):
            f = float(i)
            r = 0.001 * f + rng.normal(0.0, 0.005)
            rows.append({"date": d, "factor": f, "ret": r})
    df = pd.DataFrame(rows)
    res = ft.quantile_backtest(df, "factor", "ret", n_groups=5, date_col="date", cost=0.002)
    assert set(res["groups"].keys()) == {1, 2, 3, 4, 5}
    assert res["mean_ic"] is not None and res["mean_ic"] > 0.8
    assert res["monotonicity"] == pytest.approx(1.0)
    assert res["long_short_gross"] > 0.03
    assert res["long_short_net"] == pytest.approx(res["long_short_gross"] - 0.004)
