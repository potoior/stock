"""日线数据质量体检脚本（检查 OHLC 逻辑异常、异常跳空、零成交、停更/滞后股票）。

用法：
  python data_quality.py              # 检查 stock_cache.db 全部股票
  python data_quality.py --limit 300  # 仅抽检前 300 只
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HOME = Path(__file__).parent
CACHE_DB = HOME / "stock_cache.db"
REPORT_MD = HOME / "data_quality_report.md"
REPORT_JSON = HOME / "data_quality_report.json"


def audit_dataframe(
    df: pd.DataFrame,
    code: str,
    latest_market_date: str | None = None,
    jump_threshold: float = 0.35,
    stale_days: int = 14,
) -> list[dict]:
    """检查单只股票的日 K 线质量，返回异常记录列表。"""
    issues: list[dict] = []
    if df is None or df.empty:
        return issues

    work = df.sort_values("date").reset_index(drop=True)
    op = pd.to_numeric(work["open"], errors="coerce")
    cl = pd.to_numeric(work["close"], errors="coerce")
    hi = pd.to_numeric(work["high"], errors="coerce")
    lo = pd.to_numeric(work["low"], errors="coerce")
    vol = pd.to_numeric(work["volume"], errors="coerce")
    dates = work["date"].astype(str)

    # 1. 重复日期
    dup_mask = dates.duplicated(keep=False)
    for d in dates[dup_mask].unique()[:5]:
        issues.append({"code": code, "date": d, "type": "duplicate_date", "detail": "重复交易日记录"})

    # 2. 非正价格或 NaN
    bad_price = (op <= 0) | (cl <= 0) | (hi <= 0) | (lo <= 0) | op.isna() | cl.isna() | hi.isna() | lo.isna()
    for idx in np.where(bad_price.values)[0][:5]:
        issues.append({
            "code": code,
            "date": dates.iloc[idx],
            "type": "invalid_price",
            "detail": f"O={op.iloc[idx]} H={hi.iloc[idx]} L={lo.iloc[idx]} C={cl.iloc[idx]}",
        })

    # 3. OHLC 几何关系异常
    body_max = np.maximum(op.values, cl.values)
    body_min = np.minimum(op.values, cl.values)
    bad_ohlc = (
        ~bad_price.values
        & ((hi.values < lo.values) | (hi.values < body_max - 1e-6) | (lo.values > body_min + 1e-6))
    )
    for idx in np.where(bad_ohlc)[0][:5]:
        issues.append({
            "code": code,
            "date": dates.iloc[idx],
            "type": "ohlc_mismatch",
            "detail": f"O={op.iloc[idx]:.2f} H={hi.iloc[idx]:.2f} L={lo.iloc[idx]:.2f} C={cl.iloc[idx]:.2f}",
        })

    # 4. 极端单日涨跌幅跳变（排查未复权除权断层或跨源混写）
    prev_cl = cl.shift(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pct_chg = (cl - prev_cl) / prev_cl
    jump_mask = prev_cl.notna() & (prev_cl > 0) & (pct_chg.abs() >= jump_threshold)
    for idx in np.where(jump_mask.values)[0][:5]:
        issues.append({
            "code": code,
            "date": dates.iloc[idx],
            "type": "extreme_jump",
            "detail": f"单日涨跌 {pct_chg.iloc[idx] * 100:+.2f}% ({prev_cl.iloc[idx]:.2f} -> {cl.iloc[idx]:.2f})",
        })

    # 5. 零成交比例过高
    zero_vol_ratio = float((vol.fillna(0) <= 0).mean()) if len(vol) else 0.0
    if zero_vol_ratio >= 0.20:
        issues.append({
            "code": code,
            "date": dates.iloc[-1],
            "type": "high_zero_volume",
            "detail": f"零成交占比 {zero_vol_ratio * 100:.1f}%",
        })

    # 6. 滞后/停更（对比全市场最新交易日）
    if latest_market_date:
        last_d = dates.iloc[-1]
        try:
            gap = (
                datetime.strptime(latest_market_date, "%Y%m%d")
                - datetime.strptime(last_d, "%Y%m%d")
            ).days
            if gap > stale_days:
                issues.append({
                    "code": code,
                    "date": last_d,
                    "type": "stale_data",
                    "detail": f"距最新交易日 {latest_market_date} 已滞后 {gap} 天",
                })
        except ValueError:
            pass

    return issues


def run_audit(
    db_path: Path | None = None,
    limit: int = 0,
    jump_threshold: float = 0.35,
    stale_days: int = 14,
) -> dict:
    """对 SQLite daily 表执行数据质量体检。"""
    db = Path(db_path) if db_path else CACHE_DB
    if not db.exists():
        return {"error": f"数据库不存在: {db}"}

    conn = sqlite3.connect(str(db), timeout=15)
    try:
        latest_row = conn.execute("SELECT MAX(date) FROM daily").fetchone()
        latest_date = str(latest_row[0]) if (latest_row and latest_row[0]) else None
        codes = [r[0] for r in conn.execute("SELECT DISTINCT code FROM daily ORDER BY code").fetchall()]
        if limit and limit > 0:
            codes = codes[:limit]

        all_issues: list[dict] = []
        counts_by_type: dict[str, int] = {}
        affected_codes: set[str] = set()
        total_rows = 0

        for code in codes:
            df = pd.read_sql(
                "SELECT date, open, close, high, low, volume FROM daily WHERE code=? ORDER BY date",
                conn,
                params=(code,),
            )
            total_rows += len(df)
            issues = audit_dataframe(
                df,
                code,
                latest_market_date=latest_date,
                jump_threshold=jump_threshold,
                stale_days=stale_days,
            )
            if issues:
                affected_codes.add(code)
                for it in issues:
                    t = it["type"]
                    counts_by_type[t] = counts_by_type.get(t, 0) + 1
                all_issues.extend(issues)
    finally:
        conn.close()

    return {
        "db_path": str(db),
        "latest_market_date": latest_date,
        "stocks_checked": len(codes),
        "rows_checked": total_rows,
        "affected_stocks": len(affected_codes),
        "issue_count": len(all_issues),
        "counts_by_type": counts_by_type,
        "samples": all_issues[:100],
    }


def write_report(report: dict, md_path: Path | None = None, json_path: Path | None = None) -> None:
    mp = Path(md_path) if md_path else REPORT_MD
    jp = Path(json_path) if json_path else REPORT_JSON
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 日线数据质量体检报告\n",
        f"- 数据库：`{report.get('db_path', '-')}`",
        f"- 最新交易日：`{report.get('latest_market_date', '-')}`",
        f"- 检查股票数：**{report.get('stocks_checked', 0)}**",
        f"- 检查 K 线行数：**{report.get('rows_checked', 0)}**",
        f"- 异常股票数：**{report.get('affected_stocks', 0)}**",
        f"- 检出异常条数：**{report.get('issue_count', 0)}**\n",
        "## 一、按异常类型汇总\n",
        "| 异常类型 | 数量 |",
        "|----------|------|",
    ]
    for k, v in sorted(report.get("counts_by_type", {}).items(), key=lambda x: -x[1]):
        lines.append(f"| `{k}` | {v} |")
    if not report.get("counts_by_type"):
        lines.append("| 无 | 0 |")
    lines.append("")

    samples = report.get("samples", [])
    if samples:
        lines.append("## 二、异常明细样本（前 100 条）\n")
        lines.append("| 股票代码 | 日期 | 类型 | 说明 |")
        lines.append("|----------|------|------|------|")
        for it in samples[:100]:
            lines.append(f"| `{it['code']}` | {it['date']} | `{it['type']}` | {it['detail']} |")
        lines.append("")

    mp.write_text("\n".join(lines), encoding="utf-8")
    print(f"数据质量报告已写入：{mp}")
    print(f"数据质量 JSON 已写入：{jp}")


def main() -> None:
    ap = argparse.ArgumentParser(description="日线数据质量体检")
    ap.add_argument("--limit", type=int, default=0, help="仅检查前 N 只股票（0=全部）")
    ap.add_argument("--jump", type=float, default=0.35, help="极端单日涨跌幅阈值（默认 0.35）")
    ap.add_argument("--stale-days", type=int, default=14, help="停更判定天数（默认 14）")
    args = ap.parse_args()
    report = run_audit(limit=args.limit, jump_threshold=args.jump, stale_days=args.stale_days)
    if "error" in report:
        print(report["error"])
        return
    write_report(report)


if __name__ == "__main__":
    main()
