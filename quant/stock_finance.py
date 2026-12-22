"""股票财务数据获取(东方财富双接口组合)。

数据来源:
- push2.eastmoney.com/api/qt/stock/get: 实时 PE/PB/市值/52周高低
- emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew: 财报数据

缓存:sqlite 1 天有效(财报不变,PE/市值每日变)
"""

import json
import logging
import sqlite3
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("stock_finance")

ENGINE_HOME = Path(__file__).parent
DB_PATH = ENGINE_HOME / "stock_cache.db"
CACHE_TTL = 86400  # 1 天(实时估值:PE/PB/市值每日变)
REPORT_CACHE_TTL = 86400 * 30  # 30 天(财报数据:季度才变,ROE/毛利率等)


def _eastmoney_secid(code: str) -> str:
    """6位代码 → 东财 secid(沪市 1.xxxxxx / 深市与北交所 0.xxxxxx)。"""
    code = (code or "").strip()
    if code.startswith(("688", "60", "11", "13")):
        return f"1.{code}"
    # 深市主板/创业板/中小板与北交所(8/4/920)在东财 push2 均为 0.
    return f"0.{code}"


def _eastmoney_secucode(code: str) -> str:
    """6位代码 → 东财 SECUCODE(600519.SH / 000001.SZ / 830799.BJ)。"""
    code = (code or "").strip()
    if code.startswith(("688", "60", "11", "13")):
        return f"{code}.SH"
    if code.startswith(("8", "4", "920")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _fetch_realtime_finance(code: str) -> dict:
    """从 push2 接口取实时 PE/PB/市值/52周高低。

    字段(f162/f163/f164 都是 ×100 整数,需 /100):
    - f57=code, f58=name
    - f162=PE(动), f163=PE(静), f164=PE(TTM), f167=PB
    - f116=总市值, f117=流通市值, f84=总股本, f85=流通股本, f92=每股净资产
    - f191=52周高(原始值负号?需处理), f192=52周低
    """
    secid = _eastmoney_secid(code)
    # 注意:f191/f192 在东财里可能要换其他字段,先用 f173 / f170 试
    url = (
        f"http://push2.eastmoney.com/api/qt/stock/get?secid={secid}"
        "&fields=f57,f58,f84,f85,f92,f116,f117,f162,f163,f164,f167"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        resp = urllib.request.urlopen(req, timeout=10)
        data = json.loads(resp.read().decode("utf-8"))
        d = data.get("data") or {}
        def _div100(val):
            if val is None or val == "-":
                return None
            try:
                return float(val) / 100
            except (TypeError, ValueError):
                return None

        return {
            "code": d.get("f57", code),
            "name": d.get("f58", ""),
            "total_share": d.get("f84"),  # 总股本(股)
            "float_share": d.get("f85"),  # 流通股本(股)
            "bps": d.get("f92"),  # 每股净资产
            "total_mv": d.get("f116"),  # 总市值(元)
            "float_mv": d.get("f117"),  # 流通市值(元)
            "pe_dynamic": _div100(d.get("f162")),  # PE 动态
            "pe_static": _div100(d.get("f163")),  # PE 静态
            "pe_ttm": _div100(d.get("f164")),  # PE TTM
            "pb": _div100(d.get("f167")),  # PB
        }
    except Exception as e:
        log.warning("实时财务数据获取失败 %s: %s", code, e)
        return {}


def _fetch_report_finance(code: str) -> dict:
    """从 F10 接口取最新一期财报数据(ROE/毛利率/净利率/EPS/营收/净利润/同比)。

    返回最近一期已披露的财报数据,字段:
    - report_name: 报告期(如 "2026中报")
    - eps: 每股收益
    - bps: 每股净资产
    - roe: ROE(%)
    - gross_margin: 毛利率(%)
    - net_margin: 净利率(%)
    - revenue: 营业总收入(元)
    - net_profit: 归母净利润(元)
    - revenue_yoy: 营收同比(%)
    - profit_yoy: 净利润同比(%)
    - debt_ratio: 资产负债率(%)
    """
    secucode = _eastmoney_secucode(code)
    url = (
        f"https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/"
        f"ZYZBAjaxNew?type=0&code={secucode}"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://emweb.securities.eastmoney.com/",
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=10)
        data = json.loads(resp.read().decode("utf-8"))
        records = data.get("data") or []
        if not records:
            return {}
        # records 按报告期倒序,第一条是最新的
        r = records[0]
        return {
            "report_name": r.get("REPORT_DATE_NAME", ""),
            "report_date": r.get("REPORT_DATE", ""),
            "eps": r.get("EPSJB"),
            "bps": r.get("BPS"),
            "roe": r.get("ROEJQ"),
            "gross_margin": r.get("XSMLL"),
            "net_margin": r.get("XSJLL"),
            "revenue": r.get("TOTALOPERATEREVE"),
            "net_profit": r.get("PARENTNETPROFIT"),
            "revenue_yoy": r.get("TOTALOPERATEREVETZ"),
            "profit_yoy": r.get("PARENTNETPROFITTZ"),
            "debt_ratio": r.get("ZCFZL"),
        }
    except Exception as e:
        log.warning("财报数据获取失败 %s: %s", code, e)
        return {}


def _fetch_shareholder_count(code: str) -> dict:
    """从东财 datacenter 接口取股东人数变动数据(最近 2 期对比)。

    接口: datacenter-web.eastmoney.com/api/data/v1/get
           ?reportName=RPT_F10_EH_HOLDERNUM&filter=(SECUCODE="600519.SH")
    返回最近 2 期股东人数,用于判断筹码集中/分散趋势。

    字段:
    - holder_num: 最新一期股东人数
    - holder_num_prev: 上一期股东人数
    - change_pct: 变化率(%),负数=集中,正数=分散
    - end_date: 最新一期报告期
    - hold_focus: 筹码集中度描述(如"非常分散")
    """
    secucode = _eastmoney_secucode(code)
    url = (
        f"https://datacenter-web.eastmoney.com/api/data/v1/get"
        f"?reportName=RPT_F10_EH_HOLDERNUM&columns=ALL"
        f"&filter=(SECUCODE=%22{secucode}%22)"
        f"&pageNumber=1&pageSize=2&sortColumns=END_DATE&sortTypes=-1"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://data.eastmoney.com/",
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=10)
        data = json.loads(resp.read().decode("utf-8"))
        rows = (data.get("result") or {}).get("data") or []
        if not rows:
            return {}
        latest = rows[0]
        prev = rows[1] if len(rows) > 1 else {}
        holder_num = latest.get("HOLDER_TOTAL_NUM")
        holder_num_prev = prev.get("HOLDER_TOTAL_NUM")
        # 优先用接口的 TOTAL_NUM_RATIO(已计算好的变化率),否则自算
        change_pct = latest.get("TOTAL_NUM_RATIO")
        if change_pct is None and holder_num and holder_num_prev:
            change_pct = (holder_num - holder_num_prev) / holder_num_prev * 100
        return {
            "holder_num": holder_num,
            "holder_num_prev": holder_num_prev,
            "change_pct": round(float(change_pct), 2) if change_pct is not None else None,
            "end_date": (latest.get("END_DATE") or "")[:10],
            "prev_end_date": (prev.get("END_DATE") or "")[:10],
            "hold_focus": latest.get("HOLD_FOCUS", ""),
        }
    except Exception as e:
        log.warning("股东人数数据获取失败 %s: %s", code, e)
        return {}


def fetch_shareholder(code: str) -> dict:
    """获取股东人数变动数据(无缓存,实时调用)。

    Returns: {holder_num, holder_num_prev, change_pct, end_date} 或 {error: ...}
    """
    code = (code or "").strip()
    if not code or not code.isdigit() or len(code) != 6:
        return {"error": f"代码必须是 6 位数字,实际 '{code}'"}
    data = _fetch_shareholder_count(code)
    if not data:
        return {"error": f"获取 {code} 股东人数失败(可能未披露或接口异常)"}
    return data


def _ensure_table():
    """确保 stock_finance 缓存表存在(分层缓存:实时 + 财报)。

    旧表升级时迁移数据(非 DROP),避免首批查询缓存雪崩。
    """
    conn = sqlite3.connect(str(DB_PATH), timeout=5)
    # 检查是否需要升级旧表(只有 code/data_json/ts 三列的旧版)
    old_cols = conn.execute("PRAGMA table_info(stock_finance)").fetchall() if conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='stock_finance'"
    ).fetchone() else []
    needs_migrate = bool(old_cols) and any(c[1] == "data_json" for c in old_cols)
    if needs_migrate:
        # 旧表迁移: 读出 data_json,拆为 rt_json(实时字段) + rep_json(财报字段)
        # 避免 DROP 后首批查询全打网络(push2 + F10 双接口)缓存雪崩
        try:
            old_rows = conn.execute("SELECT code, data_json, ts FROM stock_finance").fetchall()
            conn.execute("DROP TABLE stock_finance")
            conn.execute("""
                CREATE TABLE stock_finance (
                    code TEXT PRIMARY KEY,
                    rt_json TEXT,
                    rt_ts INTEGER,
                    rep_json TEXT,
                    rep_ts INTEGER
                )
            """)
            # rt 字段(实时估值): pe_dynamic/pe_static/pe_ttm/pb/total_mv/float_mv/total_share/float_share/bps/name
            rt_keys = {"name", "total_share", "float_share", "bps",
                       "total_mv", "float_mv", "pe_dynamic", "pe_static", "pe_ttm", "pb"}
            migrated = 0
            for code, dj, ts in old_rows:
                if not dj:
                    continue
                try:
                    data = json.loads(dj)
                    rt = {k: v for k, v in data.items() if k in rt_keys}
                    rep = {k: v for k, v in data.items() if k not in rt_keys and k != "ts"}
                    rt_js = json.dumps(rt, ensure_ascii=False) if rt else None
                    rep_js = json.dumps(rep, ensure_ascii=False) if rep else None
                    conn.execute(
                        "INSERT INTO stock_finance(code, rt_json, rt_ts, rep_json, rep_ts) VALUES(?,?,?,?,?)",
                        (code, rt_js, ts, rep_js, ts),
                    )
                    migrated += 1
                except Exception:
                    continue
            log.info("stock_finance 旧表迁移完成: %d 条", migrated)
        except Exception as e:
            log.warning("stock_finance 旧表迁移失败,降级 DROP: %s", e)
            conn.execute("DROP TABLE IF EXISTS stock_finance")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS stock_finance (
            code TEXT PRIMARY KEY,
            rt_json TEXT,
            rt_ts INTEGER,
            rep_json TEXT,
            rep_ts INTEGER
        )
    """)
    conn.commit()
    conn.close()


def _cache_get(code: str) -> tuple[dict | None, dict | None]:
    """从 sqlite 读分层缓存,返回 (rt_data, rep_data),过期返 None。

    - rt(实时估值 PE/PB/市值):TTL=1 天
    - rep(财报数据 ROE/毛利率):TTL=30 天
    """
    try:
        _ensure_table()
        conn = sqlite3.connect(str(DB_PATH), timeout=5)
        cur = conn.execute(
            "SELECT rt_json, rt_ts, rep_json, rep_ts FROM stock_finance WHERE code=?",
            (code,),
        )
        row = cur.fetchone()
        conn.close()
        if not row:
            return None, None
        rt_json, rt_ts, rep_json, rep_ts = row
        now = int(time.time())
        rt = json.loads(rt_json) if (rt_json and rt_ts and now - rt_ts < CACHE_TTL) else None
        rep = json.loads(rep_json) if (rep_json and rep_ts and now - rep_ts < REPORT_CACHE_TTL) else None
        return rt, rep
    except Exception:
        pass
    return None, None


def _cache_put(code: str, rt: dict | None, rep: dict | None) -> None:
    """写分层缓存。rt/rep 任一为 None 时保留旧值(用 COALESCE)。"""
    try:
        _ensure_table()
        conn = sqlite3.connect(str(DB_PATH), timeout=5)
        now = int(time.time())
        rt_js = json.dumps(rt, ensure_ascii=False) if rt else None
        rep_js = json.dumps(rep, ensure_ascii=False) if rep else None
        # 用 COALESCE 保留旧值:新值为 NULL 时用旧值(避免覆盖未刷新的那层)
        conn.execute(
            """INSERT INTO stock_finance(code, rt_json, rt_ts, rep_json, rep_ts)
               VALUES(?, ?, ?, ?, ?)
               ON CONFLICT(code) DO UPDATE SET
                   rt_json = COALESCE(excluded.rt_json, stock_finance.rt_json),
                   rt_ts = COALESCE(excluded.rt_ts, stock_finance.rt_ts),
                   rep_json = COALESCE(excluded.rep_json, stock_finance.rep_json),
                   rep_ts = COALESCE(excluded.rep_ts, stock_finance.rep_ts)""",
            (code, rt_js, now if rt else None, rep_js, now if rep else None),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        log.warning("财务数据缓存写入失败 %s: %s", code, e)


def fetch_finance(code: str) -> dict:
    """获取股票财务数据(实时 + 财报组合),分层缓存。

    缓存策略:
    - 实时估值(PE/PB/市值/股本):1 天 TTL(每日变)
    - 财报数据(ROE/毛利率/EPS/营收):30 天 TTL(季度才变)

    Args:
        code: 6 位 A 股代码
    Returns:
        dict: {
            code, name,
            pe_dynamic, pe_static, pe_ttm, pb,
            total_mv, float_mv, total_share, float_share, bps,
            report_name, report_date, eps, roe, gross_margin, net_margin,
            revenue, net_profit, revenue_yoy, profit_yoy, debt_ratio,
            ts
        }
    """
    code = (code or "").strip()
    if not code or not code.isdigit() or len(code) != 6:
        return {"error": f"代码必须是 6 位数字,实际 '{code}'"}

    # 分层读缓存:rt(实时) + rep(财报)
    cached_rt, cached_rep = _cache_get(code)
    # 只拉过期的那层(减少不必要的 HTTP 请求)
    rt = cached_rt if cached_rt is not None else _fetch_realtime_finance(code)
    rep = cached_rep if cached_rep is not None else _fetch_report_finance(code)
    if not rt and not rep:
        return {"error": f"获取 {code} 财务数据失败(可能代码错或接口异常)"}

    out = {**(rt or {}), **(rep or {}), "code": code, "ts": int(time.time())}
    # 只把刷新过的那层写回缓存(另一层用 COALESCE 保留旧值)
    _cache_put(code, rt if cached_rt is None else None,
               rep if cached_rep is None else None)
    return out


def fmt_finance(data: dict) -> str:
    """格式化财务数据为 markdown 文本(LLM 友好)。"""
    if "error" in data:
        return f"❌ {data['error']}"

    def _yi(v):
        """元 → 亿元(保留 2 位)。"""
        if v is None:
            return "-"
        return f"{v / 1e8:.2f}"

    def _pct(v):
        """数值 → 百分比(已 ×100,保留 2 位)。"""
        if v is None:
            return "-"
        return f"{v:.2f}%"

    def _num(v, prec=2):
        """数值格式化,None 显示 '-'。"""
        if v is None:
            return "-"
        try:
            return f"{float(v):.{prec}f}"
        except (TypeError, ValueError):
            return str(v)

    lines = [
        f"### {data.get('name', '-') or '-'}({data.get('code', '-')}) 财务数据",
        "",
        "**实时估值**",
        f"- PE(动/静/TTM): {_num(data.get('pe_dynamic'))} / {_num(data.get('pe_static'))} / {_num(data.get('pe_ttm'))}",
        f"- PB: {_num(data.get('pb'))}",
        f"- 总市值: {_yi(data.get('total_mv'))} 亿",
        f"- 流通市值: {_yi(data.get('float_mv'))} 亿",
        f"- 每股净资产: {_num(data.get('bps'))}",
        "",
        f"**财报数据**({data.get('report_name', '-')})",
        f"- EPS: {_num(data.get('eps'))}",
        f"- ROE: {_pct(data.get('roe'))}",
        f"- 毛利率: {_pct(data.get('gross_margin'))}",
        f"- 净利率: {_pct(data.get('net_margin'))}",
        f"- 营业收入: {_yi(data.get('revenue'))} 亿(同比 {_pct(data.get('revenue_yoy'))})",
        f"- 归母净利润: {_yi(data.get('net_profit'))} 亿(同比 {_pct(data.get('profit_yoy'))})",
        f"- 资产负债率: {_pct(data.get('debt_ratio'))}",
    ]
    return "\n".join(lines)


def _ensure_pit_table(conn: sqlite3.Connection) -> None:
    """确保 Point-in-Time 历史财报表存在（按 ann_date <= trade_date 查询，避免未来函数）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS finance_history (
            code TEXT NOT NULL,
            report_period TEXT NOT NULL,
            ann_date TEXT NOT NULL,
            eps REAL,
            bps REAL,
            roe REAL,
            gross_margin REAL,
            net_margin REAL,
            revenue REAL,
            net_profit REAL,
            revenue_yoy REAL,
            profit_yoy REAL,
            debt_ratio REAL,
            PRIMARY KEY (code, report_period, ann_date)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_fin_hist_code_ann ON finance_history(code, ann_date)"
    )


def save_finance_history(rows: list[dict], db_path: Path | None = None) -> int:
    """批量写入 Point-in-Time 历史财报记录（供外部数据源如 Tushare/BaoStock 导入）。

    每条记录必须包含 code、report_period、ann_date（YYYYMMDD）。
    """
    if not rows:
        return 0
    db = Path(db_path) if db_path else DB_PATH
    conn = sqlite3.connect(str(db), timeout=10)
    try:
        _ensure_pit_table(conn)
        payload = []
        for r in rows:
            code = str(r.get("code", "")).strip()
            rp = str(r.get("report_period", "")).replace("-", "").strip()
            ann = str(r.get("ann_date", "")).replace("-", "").strip()
            if not (code and rp and ann):
                continue
            payload.append((
                code, rp, ann,
                r.get("eps"), r.get("bps"), r.get("roe"),
                r.get("gross_margin"), r.get("net_margin"),
                r.get("revenue"), r.get("net_profit"),
                r.get("revenue_yoy"), r.get("profit_yoy"), r.get("debt_ratio"),
            ))
        conn.executemany(
            """INSERT OR REPLACE INTO finance_history(
                code, report_period, ann_date, eps, bps, roe,
                gross_margin, net_margin, revenue, net_profit,
                revenue_yoy, profit_yoy, debt_ratio
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            payload,
        )
        conn.commit()
        return len(payload)
    finally:
        conn.close()


def query_finance_pit(code: str, trade_date: str, db_path: Path | None = None) -> dict | None:
    """按 Point-in-Time 口径查询某交易日可见的最新一期财报（严格 ann_date <= trade_date）。"""
    code = (code or "").strip()
    td = str(trade_date or "").replace("-", "").strip()
    if not (code and td):
        return None
    db = Path(db_path) if db_path else DB_PATH
    if not db.exists():
        return None
    conn = sqlite3.connect(str(db), timeout=5)
    try:
        _ensure_pit_table(conn)
        row = conn.execute(
            """SELECT code, report_period, ann_date, eps, bps, roe,
                      gross_margin, net_margin, revenue, net_profit,
                      revenue_yoy, profit_yoy, debt_ratio
               FROM finance_history
               WHERE code = ? AND ann_date <= ?
               ORDER BY ann_date DESC, report_period DESC
               LIMIT 1""",
            (code, td),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    keys = (
        "code", "report_period", "ann_date", "eps", "bps", "roe",
        "gross_margin", "net_margin", "revenue", "net_profit",
        "revenue_yoy", "profit_yoy", "debt_ratio",
    )
    return dict(zip(keys, row, strict=True))


if __name__ == "__main__":
    import sys

    code = sys.argv[1] if len(sys.argv) > 1 else "600519"
    d = fetch_finance(code)
    print(json.dumps(d, indent=2, ensure_ascii=False))
    print()
    print(fmt_finance(d))
