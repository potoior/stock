"""截面因子预处理与分层回测工具（纯 numpy / pandas，零 scipy/sklearn 依赖）。

用于把单股指标升级为严谨的多因子研究流程：
- winsorize_mad(): 截面 MAD 去极值
- zscore(): 截面标准化
- neutralize_ols(): 行业/市值 OLS 残差中性化
- rank_ic(): Spearman RankIC
- quantile_backtest(): 分组（5/10 组）分层回测、多空收益与单调性检验
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtest_metrics import DEFAULT_ROUND_TRIP_COST


def winsorize_mad(s: pd.Series, n_mad: float = 5.0) -> pd.Series:
    """MAD 去极值（保持 NaN 不变）。"""
    vals = pd.to_numeric(s, errors="coerce")
    valid = vals.dropna()
    if valid.empty:
        return vals.copy()
    med = float(valid.median())
    mad = float((valid - med).abs().median())
    if mad == 0:
        return vals.copy()
    # 1.4826 将 MAD 缩放到与标准差同量纲
    scale = 1.4826 * mad
    lo = med - n_mad * scale
    hi = med + n_mad * scale
    return vals.clip(lower=lo, upper=hi)


def zscore(s: pd.Series) -> pd.Series:
    """截面 Z-score 标准化（std=0 时返回 0 序列）。"""
    vals = pd.to_numeric(s, errors="coerce")
    valid = vals.dropna()
    if len(valid) < 2:
        return vals * 0.0
    std = float(valid.std(ddof=1))
    if std == 0:
        return (vals - float(valid.mean())) * 0.0
    return (vals - float(valid.mean())) / std


def neutralize_ols(
    factor: pd.Series,
    size: pd.Series | None = None,
    industry: pd.Series | None = None,
) -> pd.Series:
    """用 OLS 回归残差对因子做市值（建议传 log_mv）和/或行业中性化。"""
    y = pd.to_numeric(factor, errors="coerce")
    valid_mask = y.notna()
    cols: list[pd.Series] = []
    if size is not None:
        sz = pd.to_numeric(size, errors="coerce")
        valid_mask &= sz.notna()
        cols.append(sz.rename("_size"))
    if industry is not None:
        valid_mask &= industry.notna()
        dummies = pd.get_dummies(industry.astype(str), prefix="_ind", dtype=float)
        cols.extend([dummies[c] for c in dummies.columns])

    if not cols:
        return y.copy()

    out = pd.Series(np.nan, index=factor.index, dtype=float)
    idx = valid_mask[valid_mask].index
    if len(idx) < 3:
        return out

    X = pd.concat([c.loc[idx] for c in cols], axis=1).astype(float).values
    if industry is None:
        # 仅市值回归时显式加截距项
        X = np.column_stack([np.ones(len(idx)), X])
    yv = y.loc[idx].astype(float).values
    coef, *_ = np.linalg.lstsq(X, yv, rcond=None)
    resid = yv - X @ coef
    out.loc[idx] = resid
    return out


def rank_ic(factor: pd.Series, fwd_ret: pd.Series) -> float | None:
    """计算 Spearman RankIC。"""
    df = pd.DataFrame({
        "f": pd.to_numeric(factor, errors="coerce"),
        "r": pd.to_numeric(fwd_ret, errors="coerce"),
    }).dropna()
    if len(df) < 5 or df["f"].nunique() < 2 or df["r"].nunique() < 2:
        return None
    val = df["f"].rank().corr(df["r"].rank())
    return None if not np.isfinite(val) else float(val)


def quantile_backtest(
    df: pd.DataFrame,
    factor_col: str,
    ret_col: str,
    n_groups: int = 5,
    date_col: str = "date",
    cost: float = DEFAULT_ROUND_TRIP_COST,
) -> dict:
    """截面分层回测（默认 5 组）。

    返回各组平均毛/净收益、胜率、样本数，以及多空差（Top - Bottom）与组序单调性。
    """
    if df is None or df.empty or factor_col not in df.columns or ret_col not in df.columns:
        return {"n_groups": n_groups, "groups": {}, "long_short_gross": 0.0, "long_short_net": 0.0, "monotonicity": None}

    work = df[[c for c in (date_col, factor_col, ret_col) if c in df.columns]].copy()
    work[factor_col] = pd.to_numeric(work[factor_col], errors="coerce")
    work[ret_col] = pd.to_numeric(work[ret_col], errors="coerce")
    work = work.dropna(subset=[factor_col, ret_col])
    if work.empty:
        return {"n_groups": n_groups, "groups": {}, "long_short_gross": 0.0, "long_short_net": 0.0, "monotonicity": None}

    def _assign_group(sub: pd.DataFrame) -> pd.Series:
        if len(sub) < n_groups:
            return pd.Series(np.nan, index=sub.index)
        ranks = sub[factor_col].rank(method="first")
        return pd.qcut(ranks, n_groups, labels=False) + 1

    if date_col in work.columns:
        grp_series = work.groupby(date_col, group_keys=False).apply(_assign_group, include_groups=False)
        work["_group"] = grp_series
    else:
        work["_group"] = _assign_group(work)

    work = work.dropna(subset=["_group"])
    if work.empty:
        return {"n_groups": n_groups, "groups": {}, "long_short_gross": 0.0, "long_short_net": 0.0, "monotonicity": None}

    work["_group"] = work["_group"].astype(int)
    groups: dict[int, dict] = {}
    group_ids: list[int] = []
    group_means: list[float] = []
    for g in range(1, n_groups + 1):
        sub = work[work["_group"] == g][ret_col].values.astype(float)
        if len(sub) == 0:
            continue
        net = sub - float(cost)
        groups[g] = {
            "n": int(len(sub)),
            "mean_ret": float(sub.mean()),
            "net_mean_ret": float(net.mean()),
            "hit_rate": float((sub > 0).mean()),
            "net_hit_rate": float((net > 0).mean()),
        }
        group_ids.append(g)
        group_means.append(float(sub.mean()))

    if 1 in groups and n_groups in groups:
        ls_gross = float(groups[n_groups]["mean_ret"] - groups[1]["mean_ret"])
        ls_net = float(ls_gross - 2.0 * float(cost))
    else:
        ls_gross = 0.0
        ls_net = 0.0

    monotonicity = None
    if len(group_ids) >= 3:
        m = pd.Series(group_ids, dtype=float).rank().corr(pd.Series(group_means, dtype=float).rank())
        monotonicity = None if not np.isfinite(m) else float(m)

    # 全样本平均 IC（按日期截面均值或整体）
    if date_col in work.columns:
        ics = [
            ic for _, sub in work.groupby(date_col)
            if (ic := rank_ic(sub[factor_col], sub[ret_col])) is not None
        ]
        mean_ic = float(np.mean(ics)) if ics else None
    else:
        mean_ic = rank_ic(work[factor_col], work[ret_col])

    return {
        "n_groups": n_groups,
        "cost": float(cost),
        "mean_ic": mean_ic,
        "groups": groups,
        "long_short_gross": ls_gross,
        "long_short_net": ls_net,
        "monotonicity": monotonicity,
    }
