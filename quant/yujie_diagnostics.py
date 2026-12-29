"""玉姐精选 10 条子规则量化诊断：独立绩效、RankIC 与相关性矩阵。

用于排查：
1. 哪些子规则单独看确实有扣费后正超额、显著 t 值与正 RankIC；
2. 哪些子规则之间高度相关（共线性重复计分），应精简或重设权重。

用法：
  python yujie_diagnostics.py --limit 300 --horizon 20 --cost 0.0020
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from backtest_metrics import DEFAULT_ROUND_TRIP_COST, compute_return_stats
from backtest_yujie import CACHE_DB, WARMUP, _get_universe_codes, score_series
from yujie_scan import _hit_label, get_params

HOME = Path(__file__).parent
DIAG_MD = HOME / "yujie_diagnostics.md"
DIAG_JSON = HOME / "yujie_diagnostics.json"

RULE_COLS = [
    "macd_golden",
    "macd_near",
    "macd_green",
    "mos_bottom",
    "mos_green",
    "breakout",
    "rsi_golden",
    "bull_ma",
    "low_pos",
    "drawdown",
]


def _spearman_corr(x: np.ndarray, y: np.ndarray) -> float | None:
    """用 pandas rank 计算 Spearman RankIC（零 scipy 依赖）。"""
    if len(x) < 10:
        return None
    sx = pd.Series(x)
    sy = pd.Series(y)
    if sx.nunique() < 2 or sy.nunique() < 2:
        return None
    val = sx.rank().corr(sy.rank())
    return None if not np.isfinite(val) else float(val)


def analyze_frames(
    frames: list[pd.DataFrame],
    horizon: int = 20,
    cost: float = DEFAULT_ROUND_TRIP_COST,
    corr_threshold: float = 0.30,
) -> dict:
    """对多只股票的 score_series 结果 DataFrame 做子规则诊断。"""
    if not frames:
        return {
            "horizon": horizon,
            "cost": float(cost),
            "sample_rows": 0,
            "baseline_mean_ret": 0.0,
            "score_ic": None,
            "rules": {},
            "correlation": {},
            "high_corr_pairs": [],
        }

    parts: list[pd.DataFrame] = []
    for df in frames:
        if df is None or len(df) <= WARMUP + horizon:
            continue
        sub = df.iloc[WARMUP:].copy()
        close = sub["close"].astype(float)
        # 腾讯减法前复权对高分红股早年可能产生 <= 0 的价格，跳过防除零产生 inf/nan
        fwd_raw = close.shift(-horizon) / close.where(close > 0) - 1.0
        sub["fwd_ret"] = fwd_raw.replace([np.inf, -np.inf], np.nan)
        sub = sub.dropna(subset=["fwd_ret"])
        if len(sub) > 0:
            parts.append(sub)

    if not parts:
        return {
            "horizon": horizon,
            "cost": float(cost),
            "sample_rows": 0,
            "baseline_mean_ret": 0.0,
            "score_ic": None,
            "rules": {},
            "correlation": {},
            "high_corr_pairs": [],
        }

    all_df = pd.concat(parts, ignore_index=True)
    fwd = all_df["fwd_ret"].astype(float).values
    baseline = float(np.mean(fwd))
    score_ic = _spearman_corr(all_df["score"].astype(float).values, fwd)

    rules: dict[str, dict] = {}
    for col in RULE_COLS:
        if col not in all_df.columns:
            continue
        mask = all_df[col].astype(bool).values
        cnt = int(mask.sum())
        trigger_rate = float(cnt / len(all_df)) if len(all_df) else 0.0
        stats = (
            compute_return_stats(fwd[mask], baseline_mean=baseline, horizon=horizon, cost=cost)
            if cnt > 0
            else {}
        )
        rules[col] = {
            "id": col,
            "label": _hit_label(col),
            "count": cnt,
            "trigger_rate": trigger_rate,
            "rank_ic": _spearman_corr(mask.astype(float), fwd),
            **({"deprecated_of": "macd_green"} if col == "mos_green" else {}),
            **stats,
        }

    present_cols = [c for c in RULE_COLS if c in all_df.columns]
    corr_df = all_df[present_cols].astype(float).corr()
    correlation: dict[str, dict[str, float]] = {}
    high_corr_pairs: list[dict] = []
    for i, c1 in enumerate(present_cols):
        correlation[c1] = {}
        for j, c2 in enumerate(present_cols):
            val = corr_df.loc[c1, c2]
            fval = 0.0 if not np.isfinite(val) else float(val)
            correlation[c1][c2] = round(fval, 4)
            if j > i and abs(fval) >= corr_threshold:
                high_corr_pairs.append({
                    "rule_a": c1,
                    "label_a": _hit_label(c1),
                    "rule_b": c2,
                    "label_b": _hit_label(c2),
                    "corr": round(fval, 4),
                })
    high_corr_pairs.sort(key=lambda x: -abs(x["corr"]))

    return {
        "horizon": int(horizon),
        "cost": float(cost),
        "sample_rows": int(len(all_df)),
        "baseline_mean_ret": baseline,
        "score_ic": score_ic,
        "rules": rules,
        "correlation": correlation,
        "high_corr_pairs": high_corr_pairs,
    }


def run_diagnostics(
    limit: int = 200,
    horizon: int = 20,
    cost: float = DEFAULT_ROUND_TRIP_COST,
    corr_threshold: float = 0.30,
) -> dict:
    """从 stock_cache.db 读取股票并执行玉姐 10 条子规则诊断。"""
    params = get_params()
    codes = _get_universe_codes()
    if limit and limit > 0:
        codes = codes[:limit]
    frames: list[pd.DataFrame] = []
    for c in codes:
        try:
            s = score_series(c, params)
        except sqlite3.Error:
            continue
        if s is not None:
            frames.append(s)
    report = analyze_frames(frames, horizon=horizon, cost=cost, corr_threshold=corr_threshold)
    report["stock_count"] = len(frames)
    return report


def _fmt_pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:+.2f}%"


def _fmt_num(x: float | None, digits: int = 4) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def write_diagnostics_report(report: dict) -> None:
    DIAG_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines: list[str] = [
        "# 玉姐精选 10 条子规则诊断报告\n",
        f"- 持有期：**{report['horizon']} 天**",
        f"- 双边成本：**{report['cost'] * 100:.2f}%**",
        f"- 样本股票日：**{report['sample_rows']}**（基准均值：{_fmt_pct(report['baseline_mean_ret'])}）",
        f"- 综合评分 RankIC：**{_fmt_num(report.get('score_ic'), 4)}**\n",
        "## 一、子规则独立绩效（按净超额降序）\n",
        "| 规则 | 触发数 | 触发率 | RankIC | 净胜率 | 净均值 | 净中位 | 净超额 | Sharpe | t值 | p值 |",
        "|------|--------|--------|--------|--------|--------|--------|--------|--------|-----|-----|",
    ]
    rows = list(report["rules"].values())
    rows.sort(key=lambda r: r.get("net_excess", -999.0), reverse=True)
    for r in rows:
        lines.append(
            f"| {r['label']} (`{r['id']}`) | {r['count']} | {r['trigger_rate'] * 100:.2f}% | "
            f"{_fmt_num(r.get('rank_ic'), 4)} | "
            f"{(r['net_hit_rate'] * 100 if 'net_hit_rate' in r else 0.0):.1f}% | "
            f"{_fmt_pct(r.get('net_mean_ret'))} | {_fmt_pct(r.get('net_median_ret'))} | "
            f"**{_fmt_pct(r.get('net_excess'))}** | "
            f"{_fmt_num(r.get('sharpe'), 2)} | {_fmt_num(r.get('t_stat'), 2)} | "
            f"{_fmt_num(r.get('p_value'), 4)} |"
        )
    lines.append("")

    lines.append("## 二、高相关规则对（共线性排查）\n")
    pairs = report.get("high_corr_pairs", [])
    if pairs:
        lines.append("| 规则 A | 规则 B | 相关系数 r |")
        lines.append("|--------|--------|-----------|")
        for p in pairs:
            lines.append(
                f"| {p['label_a']} (`{p['rule_a']}`) | {p['label_b']} (`{p['rule_b']}`) "
                f"| **{p['corr']:+.4f}** |"
            )
    else:
        lines.append("- 未发现超过阈值的强相关规则对。")
    lines.append("")

    DIAG_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"诊断报告已写入：{DIAG_MD}")
    print(f"诊断数据已写入：{DIAG_JSON}")


def main() -> None:
    ap = argparse.ArgumentParser(description="玉姐精选 10 条子规则量化诊断")
    ap.add_argument("--limit", type=int, default=200, help="抽样股票数（0=全量）")
    ap.add_argument("--horizon", type=int, default=20, help="前向收益持有期（天）")
    ap.add_argument("--cost", type=float, default=DEFAULT_ROUND_TRIP_COST, help="双边交易成本")
    ap.add_argument("--corr-threshold", type=float, default=0.30, help="高相关规则对阈值")
    args = ap.parse_args()
    print(f"== 玉姐子规则诊断 == db={CACHE_DB}, limit={args.limit}, horizon={args.horizon}")
    report = run_diagnostics(
        limit=args.limit,
        horizon=args.horizon,
        cost=args.cost,
        corr_threshold=args.corr_threshold,
    )
    write_diagnostics_report(report)


if __name__ == "__main__":
    main()
