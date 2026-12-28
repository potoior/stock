"""BaoStock 结构化数据源导入适配器（免费、免 Token，支持退市股/交易日历/ST/停牌/成交额/换手率）。

用途：
  为 `market_state.py` 提供的 `stock_basic`、`trade_calendar`、`daily_state` 表导入
  无幸存者偏差、含停牌与 ST 标记的历史数据。

依赖（按需安装）：
  pip install baostock

用法：
  python ingest_baostock.py --calendar --start 2020-01-01
  python ingest_baostock.py --basic
  python ingest_baostock.py --state --codes 600519,000001 --start 2023-01-01
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from market_state import CACHE_DB, ensure_state_tables, upsert_daily_state


def _to_code6(bs_code: str) -> str:
    """将 BaoStock 代码（如 sh.600519 / sz.000001 / bj.830799）转为 6 位代码。"""
    s = (bs_code or "").strip()
    return s.split(".")[-1] if "." in s else s


def _to_bs_code(code6: str) -> str:
    """将 6 位 A 股代码转为 BaoStock 代码。"""
    c = (code6 or "").strip()
    if c.startswith(("6", "9")):
        return f"sh.{c}"
    if c.startswith(("8", "4")):
        return f"bj.{c}"
    return f"sz.{c}"


def _board_from_code(code6: str) -> str:
    if code6.startswith("688"):
        return "科创板"
    if code6.startswith("30"):
        return "创业板"
    if code6.startswith(("8", "4", "920")):
        return "北交所"
    if code6.startswith("6"):
        return "沪市主板"
    return "深市主板"


def normalize_stock_basic_row(raw: dict) -> dict | None:
    """标准化 BaoStock query_stock_basic 返回的一行。"""
    code6 = _to_code6(raw.get("code", ""))
    if not code6 or len(code6) != 6:
        return None
    out_date = (raw.get("outDate") or "").replace("-", "").strip() or None
    list_date = (raw.get("ipoDate") or "").replace("-", "").strip() or None
    status = str(raw.get("status", "1")).strip()
    return {
        "code": code6,
        "name": (raw.get("code_name") or "").strip(),
        "board": _board_from_code(code6),
        "list_date": list_date,
        "delist_date": out_date,
        "is_active": 1 if (status == "1" and not out_date) else 0,
    }


def normalize_calendar_row(raw: dict) -> dict | None:
    """标准化 BaoStock query_trade_dates 返回的一行。"""
    d = (raw.get("calendar_date") or "").replace("-", "").strip()
    if len(d) != 8:
        return None
    return {"cal_date": d, "is_open": 1 if str(raw.get("is_trading_day", "0")) == "1" else 0}


def normalize_daily_state_row(raw: dict, limit_pct: float | None = None) -> dict | None:
    """标准化 BaoStock query_history_k_data_plus 返回的一行 daily_state。"""
    code6 = _to_code6(raw.get("code", ""))
    date = (raw.get("date") or "").replace("-", "").strip()
    if not (code6 and len(date) == 8):
        return None

    def _f(key: str) -> float | None:
        v = raw.get(key)
        if v in (None, ""):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    is_st = str(raw.get("isST", "0")) == "1"
    is_suspended = str(raw.get("tradestatus", "1")) != "1"
    preclose = _f("preclose")
    limit_up = None
    limit_down = None
    if preclose and preclose > 0:
        if limit_pct is None:
            if is_st:
                limit_pct = 0.05
            elif code6.startswith(("688", "30")):
                limit_pct = 0.20
            elif code6.startswith(("8", "4", "920")):
                limit_pct = 0.30
            else:
                limit_pct = 0.10
        limit_up = round(preclose * (1.0 + limit_pct), 2)
        limit_down = round(preclose * (1.0 - limit_pct), 2)

    return {
        "code": code6,
        "date": date,
        "amount": _f("amount"),
        "turnover": _f("turn"),
        "is_st": is_st,
        "is_suspended": is_suspended,
        "limit_up": limit_up,
        "limit_down": limit_down,
    }


def save_stock_basic(rows: list[dict], db_path: Path | None = None) -> int:
    ensure_state_tables(db_path)
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        payload = [
            (r["code"], r["name"], r["board"], r["list_date"], r["delist_date"], r["is_active"])
            for r in rows
            if r
        ]
        conn.executemany(
            """INSERT OR REPLACE INTO stock_basic(
                code, name, board, list_date, delist_date, is_active
            ) VALUES(?,?,?,?,?,?)""",
            payload,
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def save_trade_calendar(rows: list[dict], db_path: Path | None = None) -> int:
    ensure_state_tables(db_path)
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        payload = [(r["cal_date"], r["is_open"]) for r in rows if r]
        conn.executemany(
            "INSERT OR REPLACE INTO trade_calendar(cal_date, is_open) VALUES(?,?)",
            payload,
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def save_daily_qfq(code6: str, raw_rows: list[dict], db_path: Path | None = None) -> int:
    """用 BaoStock 前复权日K线整股替换 daily 表对应股票，并写入 daily_meta(baostock/qfq)。"""
    from datetime import datetime

    db = Path(db_path) if db_path else CACHE_DB
    payload = []
    for r in raw_rows:
        d = (r.get("date") or "").replace("-", "").strip()
        if len(d) != 8:
            continue
        try:
            op = float(r["open"])
            hi = float(r["high"])
            lo = float(r["low"])
            cl = float(r["close"])
            vol = float(r["volume"]) if r.get("volume") not in (None, "") else 0.0
        except (KeyError, TypeError, ValueError):
            continue
        payload.append((code6, d, op, cl, hi, lo, vol))
    if not payload:
        return 0

    conn = sqlite3.connect(str(db), timeout=15)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_meta (
                code TEXT PRIMARY KEY,
                source TEXT,
                adjust TEXT,
                updated_at TEXT
            )""")
        conn.execute("DELETE FROM daily WHERE code = ?", (code6,))
        conn.executemany(
            "INSERT OR REPLACE INTO daily(code,date,open,close,high,low,volume) VALUES(?,?,?,?,?,?,?)",
            payload,
        )
        conn.execute(
            "INSERT OR REPLACE INTO daily_meta(code,source,adjust,updated_at) VALUES(?,?,?,?)",
            (code6, "baostock", "qfq", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def _import_baostock():
    try:
        import baostock as bs  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError("未安装 baostock，请先执行: pip install baostock") from e
    return bs


BLACKLIST_CODES = frozenset({"10001011"})


class BaoStockAbortedError(RuntimeError):
    """遇到黑名单/持续限流等不可恢复错误时早停。"""


def _check_bs_error(rs, context: str = "") -> None:
    code = str(getattr(rs, "error_code", "0") or "0")
    msg = str(getattr(rs, "error_msg", "") or "")
    if code in BLACKLIST_CODES or "黑名单" in msg:
        raise BaoStockAbortedError(f"BaoStock 触发黑名单 ({code}: {msg}) {context}".strip())
    if code != "0":
        raise RuntimeError(f"BaoStock 查询失败 ({code}: {msg}) {context}".strip())


def _rs_to_dicts(rs) -> list[dict]:
    _check_bs_error(rs)
    rows: list[dict] = []
    while rs.error_code == "0" and rs.next():
        rows.append(dict(zip(rs.fields, rs.get_row_data(), strict=False)))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="BaoStock 结构化数据导入适配器")
    ap.add_argument("--basic", action="store_true", help="导入股票基础信息（含上市/退市日）")
    ap.add_argument("--calendar", action="store_true", help="导入交易日历")
    ap.add_argument("--state", action="store_true", help="导入 daily_state（成交额/换手/ST/停牌/涨跌停）")
    ap.add_argument("--sync-kline", action="store_true", help="整股同步 BaoStock 前复权日K到 daily + daily_meta + daily_state")
    ap.add_argument("--codes", default="", help="逗号分隔的 6 位代码（--state / --sync-kline 时使用）")
    ap.add_argument("--start", default="2020-01-01", help="起始日期 YYYY-MM-DD")
    ap.add_argument("--end", default="", help="结束日期 YYYY-MM-DD（默认今日）")
    ap.add_argument("--max-consecutive-fails", type=int, default=5, help="连续失败多少只后早停")
    args = ap.parse_args()

    bs = _import_baostock()
    lg = bs.login()
    _check_bs_error(lg, "login")
    try:
        if args.basic:
            rs = bs.query_stock_basic()
            norm = [n for r in _rs_to_dicts(rs) if (n := normalize_stock_basic_row(r))]
            print(f"已导入 stock_basic: {save_stock_basic(norm)} 条")
        if args.calendar:
            rs = bs.query_trade_dates(start_date=args.start, end_date=args.end or None)
            norm = [n for r in _rs_to_dicts(rs) if (n := normalize_calendar_row(r))]
            print(f"已导入 trade_calendar: {save_trade_calendar(norm)} 条")
        if args.state:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
            total = 0
            ok_cnt = 0
            fail_cnt = 0
            consec_fail = 0
            aborted = False
            fields = "date,code,preclose,amount,turn,tradestatus,isST"
            for c in codes:
                try:
                    rs = bs.query_history_k_data_plus(
                        _to_bs_code(c), fields, start_date=args.start, end_date=args.end or None,
                        frequency="d", adjustflag="3",
                    )
                    norm = [n for r in _rs_to_dicts(rs) if (n := normalize_daily_state_row(r))]
                    total += upsert_daily_state(norm)
                    ok_cnt += 1
                    consec_fail = 0
                except BaoStockAbortedError as e:
                    fail_cnt += 1
                    aborted = True
                    print(f"ABORT {c}: {e}")
                    break
                except Exception as e:
                    fail_cnt += 1
                    consec_fail += 1
                    print(f"FAIL {c}: {e}")
                    if consec_fail >= args.max_consecutive_fails:
                        aborted = True
                        print(f"ABORT: 连续失败 {consec_fail} 次，早停")
                        break
            print(f"已导入 daily_state: {total} 条（ok={ok_cnt}, fail={fail_cnt}, aborted={aborted}）")
        if args.sync_kline:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
            total_k = 0
            total_s = 0
            ok_cnt = 0
            fail_cnt = 0
            consec_fail = 0
            aborted = False
            fields = "date,code,open,high,low,close,volume,preclose,amount,turn,tradestatus,isST"
            for c in codes:
                try:
                    rs = bs.query_history_k_data_plus(
                        _to_bs_code(c), fields, start_date=args.start, end_date=args.end or None,
                        frequency="d", adjustflag="2",
                    )
                    raw = _rs_to_dicts(rs)
                    total_k += save_daily_qfq(c, raw)
                    norm = [n for r in raw if (n := normalize_daily_state_row(r))]
                    total_s += upsert_daily_state(norm)
                    ok_cnt += 1
                    consec_fail = 0
                except BaoStockAbortedError as e:
                    fail_cnt += 1
                    aborted = True
                    print(f"ABORT {c}: {e}")
                    break
                except Exception as e:
                    fail_cnt += 1
                    consec_fail += 1
                    print(f"FAIL {c}: {e}")
                    if consec_fail >= args.max_consecutive_fails:
                        aborted = True
                        print(f"ABORT: 连续失败 {consec_fail} 次，早停")
                        break
            print(
                f"已同步前复权日K: {total_k} 条, daily_state: {total_s} 条"
                f"（ok={ok_cnt}, fail={fail_cnt}, aborted={aborted}）"
            )
    finally:
        bs.logout()


if __name__ == "__main__":
    main()
