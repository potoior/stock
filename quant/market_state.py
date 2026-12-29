"""A 股回测状态维表与可成交判断层（支持 ST / 停牌 / 涨跌停 / 退市股 / 交易日历）。

为回测引擎提供无未来函数、无幸存者偏差的底座 schema 与过滤工具。
实际历史数据可由外部数据源（如 BaoStock / Tushare Pro）按以下标准导入。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

HOME = Path(__file__).parent
CACHE_DB = HOME / "stock_cache.db"


def ensure_state_tables(db_path: Path | None = None) -> None:
    """确保回测状态表（stock_basic / trade_calendar / daily_state）存在。"""
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stock_basic (
                code TEXT PRIMARY KEY,
                name TEXT,
                board TEXT,
                list_date TEXT,
                delist_date TEXT,
                is_active INTEGER DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_calendar (
                cal_date TEXT PRIMARY KEY,
                is_open INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_state (
                code TEXT NOT NULL,
                date TEXT NOT NULL,
                amount REAL,
                turnover REAL,
                is_st INTEGER DEFAULT 0,
                is_suspended INTEGER DEFAULT 0,
                limit_up REAL,
                limit_down REAL,
                PRIMARY KEY (code, date)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_state_date ON daily_state(date)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS adjust_factor (
                code TEXT NOT NULL,
                date TEXT NOT NULL,
                fore_factor REAL,
                back_factor REAL,
                adjust_factor REAL,
                PRIMARY KEY (code, date)
            )
        """)
        conn.commit()
    finally:
        conn.close()


def upsert_daily_state(rows: list[dict], db_path: Path | None = None) -> int:
    """批量写入 daily_state 记录。"""
    if not rows:
        return 0
    ensure_state_tables(db_path)
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        payload = [
            (
                str(r["code"]).strip(),
                str(r["date"]).replace("-", "").strip(),
                r.get("amount"),
                r.get("turnover"),
                int(bool(r.get("is_st", False))),
                int(bool(r.get("is_suspended", False))),
                r.get("limit_up"),
                r.get("limit_down"),
            )
            for r in rows
            if r.get("code") and r.get("date")
        ]
        conn.executemany(
            """INSERT OR REPLACE INTO daily_state(
                code, date, amount, turnover, is_st, is_suspended, limit_up, limit_down
            ) VALUES(?,?,?,?,?,?,?,?)""",
            payload,
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def get_daily_state(code: str, date: str, db_path: Path | None = None) -> dict | None:
    """读取单只股票某交易日的状态记录。"""
    db = Path(db_path) if db_path else CACHE_DB
    if not db.exists():
        return None
    ensure_state_tables(db)
    conn = sqlite3.connect(str(db), timeout=5)
    try:
        row = conn.execute(
            """SELECT code, date, amount, turnover, is_st, is_suspended, limit_up, limit_down
               FROM daily_state WHERE code = ? AND date = ?""",
            (str(code).strip(), str(date).replace("-", "").strip()),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    keys = ("code", "date", "amount", "turnover", "is_st", "is_suspended", "limit_up", "limit_down")
    return dict(zip(keys, row, strict=True))


def is_tradable(
    state: dict | None,
    price: float | None = None,
    side: str = "buy",
    skip_st: bool = True,
    price_tol: float = 1e-4,
) -> tuple[bool, str]:
    """根据市场状态判断当日是否可按给定方向成交。

    Returns: (可成交?, 不可成交原因)
    """
    if state is None:
        return True, ""
    if state.get("is_suspended"):
        return False, "停牌不可成交"
    if side == "buy" and skip_st and state.get("is_st"):
        return False, "ST股过滤"
    if price is not None:
        if side == "buy" and state.get("limit_up") is not None:
            if float(price) >= float(state["limit_up"]) - price_tol:
                return False, "涨停不可买入"
        if side == "sell" and state.get("limit_down") is not None:
            if float(price) <= float(state["limit_down"]) + price_tol:
                return False, "跌停不可卖出"
    return True, ""


def upsert_adjust_factors(rows: list[dict], db_path: Path | None = None) -> int:
    """批量写入除权除息复权因子记录（乘法口径，支持未复权价 + 因子还原）。"""
    if not rows:
        return 0
    ensure_state_tables(db_path)
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        payload = [
            (
                str(r["code"]).strip(),
                str(r["date"]).replace("-", "").strip(),
                r.get("fore_factor"),
                r.get("back_factor"),
                r.get("adjust_factor"),
            )
            for r in rows
            if r.get("code") and r.get("date")
        ]
        conn.executemany(
            """INSERT OR REPLACE INTO adjust_factor(
                code, date, fore_factor, back_factor, adjust_factor
            ) VALUES(?,?,?,?,?)""",
            payload,
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def get_adjust_factors(code: str, db_path: Path | None = None) -> list[dict]:
    """读取单只股票的复权因子列表（按日期升序）。"""
    db = Path(db_path) if db_path else CACHE_DB
    if not db.exists():
        return []
    ensure_state_tables(db)
    conn = sqlite3.connect(str(db), timeout=5)
    try:
        rows = conn.execute(
            """SELECT code, date, fore_factor, back_factor, adjust_factor
               FROM adjust_factor WHERE code = ? ORDER BY date""",
            (str(code).strip(),),
        ).fetchall()
    finally:
        conn.close()
    keys = ("code", "date", "fore_factor", "back_factor", "adjust_factor")
    return [dict(zip(keys, r, strict=True)) for r in rows]


def load_daily_state_map(codes: list[str] | None = None, db_path: Path | None = None) -> dict[str, dict[str, dict]]:
    """批量加载 daily_state 为 {code: {date: state_dict}}，供回测快速过滤 ST/停牌/涨跌停。"""
    db = Path(db_path) if db_path else CACHE_DB
    if not db.exists():
        return {}
    ensure_state_tables(db)
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        if codes:
            placeholders = ",".join("?" for _ in codes)
            rows = conn.execute(
                f"""SELECT code, date, amount, turnover, is_st, is_suspended, limit_up, limit_down
                    FROM daily_state WHERE code IN ({placeholders})""",
                codes,
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT code, date, amount, turnover, is_st, is_suspended, limit_up, limit_down
                   FROM daily_state"""
            ).fetchall()
    finally:
        conn.close()
    out: dict[str, dict[str, dict]] = {}
    keys = ("code", "date", "amount", "turnover", "is_st", "is_suspended", "limit_up", "limit_down")
    for r in rows:
        item = dict(zip(keys, r, strict=True))
        out.setdefault(item["code"], {})[item["date"]] = item
    return out
