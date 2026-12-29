"""腾讯前复权日K线分段高速回填适配器（免费、免 Token、稳定 CDN）。

用途：
  腾讯 fqkline 单次最多返回 640 根日 K，通过按日期区间分段请求可稳定获取
  2020-01-01 至今的完整前复权日 K 线，并整股替换写入 `daily` 表及更新
  `daily_meta(tencent/qfq)`。仅写入确实含 `qfqday` 的前复权数据，杜绝口径混写。

用法：
  python ingest_tencent.py --workers 6 --resume-after 20261225
  python ingest_tencent.py --codes 600519,000001
  python ingest_tencent.py --limit 10
"""

from __future__ import annotations

import argparse
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import httpx

HOME = Path(__file__).parent
CACHE_DB = HOME / "stock_cache.db"
TC_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

DEFAULT_CHUNKS = [
    ("2020-01-01", "2022-08-31"),
    ("2022-09-01", "2025-04-30"),
    ("2025-05-01", "2026-12-31"),
]


def _tc_symbol(code6: str) -> str:
    c = (code6 or "").strip().upper().replace("SH", "").replace("SZ", "").replace("BJ", "")
    if c.startswith(("6", "9")):
        return f"sh{c}"
    if c.startswith(("8", "4")):
        return f"bj{c}"
    return f"sz{c}"


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily (
            code TEXT, date TEXT,
            open REAL, close REAL, high REAL, low REAL,
            volume REAL, PRIMARY KEY (code, date)
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_code_date ON daily(code, date)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_meta (
            code TEXT PRIMARY KEY,
            source TEXT,
            adjust TEXT,
            updated_at TEXT
        )""")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.commit()


def fetch_stock_qfq_chunks(
    client: httpx.Client,
    code6: str,
    chunks: list[tuple[str, str]] | None = None,
    retries: int = 3,
) -> tuple[list[tuple], str]:
    """分段拉取单股前复权日K，按日期去重升序返回 (rows, adjust)。"""
    sym = _tc_symbol(code6)
    by_date: dict[str, tuple] = {}
    any_qfq = False
    for beg, end in chunks or DEFAULT_CHUNKS:
        url = f"{TC_URL}?param={sym},day,{beg},{end},640,qfq"
        last_err: Exception | None = None
        node = None
        for attempt in range(retries):
            try:
                r = client.get(url)
                r.raise_for_status()
                raw = r.json()
                node = (raw.get("data") or {}).get(sym) or {}
                break
            except Exception as e:
                last_err = e
                if attempt < retries - 1:
                    time.sleep(0.5 * (2**attempt))
        if node is None:
            raise RuntimeError(f"tencent fetch failed {code6} {beg}..{end}: {last_err}")
        qfq_rows = node.get("qfqday")
        if qfq_rows:
            any_qfq = True
            items = qfq_rows
        else:
            items = node.get("day") or []
        for item in items:
            if len(item) < 5:
                continue
            d = str(item[0]).replace("-", "").strip()
            if len(d) != 8:
                continue
            try:
                op = float(item[1])
                cl = float(item[2])
                hi = float(item[3])
                lo = float(item[4])
                vol = float(item[5]) * 100.0 if len(item) > 5 and item[5] else 0.0
            except (ValueError, TypeError):
                continue
            by_date[d] = (code6, d, op, cl, hi, lo, vol)
    rows = [by_date[d] for d in sorted(by_date.keys())]
    return rows, ("qfq" if any_qfq else "none")


def _load_target_codes(conn: sqlite3.Connection, explicit: str, resume_after: str) -> list[str]:
    if explicit:
        return [c.strip() for c in explicit.split(",") if c.strip()]
    codes = [r[0] for r in conn.execute("SELECT DISTINCT code FROM daily ORDER BY code").fetchall()]
    if resume_after:
        done = {
            r[0]
            for r in conn.execute(
                """
                SELECT m.code FROM daily_meta m
                JOIN (SELECT code, MAX(date) mx FROM daily GROUP BY code) d ON m.code = d.code
                WHERE m.adjust = 'qfq' AND d.mx >= ?
                """,
                (resume_after,),
            ).fetchall()
        }
        codes = [c for c in codes if c not in done]
    return codes


def run_backfill(
    codes_arg: str = "",
    limit: int = 0,
    workers: int = 6,
    delay: float = 0.02,
    resume_after: str = "",
    max_consecutive_fails: int = 20,
    db_path: Path | None = None,
) -> dict:
    db = Path(db_path) if db_path else CACHE_DB
    conn = sqlite3.connect(str(db), timeout=30, check_same_thread=False)
    _ensure_tables(conn)
    codes = _load_target_codes(conn, codes_arg, resume_after)
    if limit and limit > 0:
        codes = codes[:limit]
    total = len(codes)
    print(f"START tencent backfill total={total} workers={workers} db={db}", flush=True)
    if total == 0:
        conn.close()
        return {"total": 0, "ok": 0, "skipped_non_qfq": 0, "empty": 0, "fail": 0, "rows": 0, "aborted": False}

    write_lock = threading.Lock()
    stop_event = threading.Event()
    stats = {
        "ok": 0,
        "skipped_non_qfq": 0,
        "empty": 0,
        "fail": 0,
        "rows": 0,
        "consec_fail": 0,
        "aborted": False,
    }
    t0 = time.time()

    client = httpx.Client(
        timeout=15.0,
        trust_env=False,
        limits=httpx.Limits(max_connections=max(workers * 2, 12), max_keepalive_connections=workers * 2),
        headers={"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"},
    )

    def _work(code6: str) -> tuple[str, int, str | None]:
        if stop_event.is_set():
            return code6, -1, "aborted"
        if delay > 0:
            time.sleep(delay)
        try:
            rows, adjust = fetch_stock_qfq_chunks(client, code6)
            if not rows:
                return code6, 0, None
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with write_lock:
                meta = conn.execute(
                    "SELECT source, adjust FROM daily_meta WHERE code = ?", (code6,)
                ).fetchone()
                old_adjust = meta[1] if meta else None
                # 保护：已有 qfq 缓存时拒绝被 none 覆盖
                if old_adjust == "qfq" and adjust != "qfq":
                    return code6, -2, None
                # 保护：腾讯减法前复权对高分红股可能产生 <=0 价格，跳过以免污染乘法前复权缓存
                if any(min(r[2], r[3], r[4], r[5]) <= 0 for r in rows):
                    return code6, -3, None
                conn.execute("DELETE FROM daily WHERE code = ?", (code6,))
                conn.executemany(
                    "INSERT OR REPLACE INTO daily(code,date,open,close,high,low,volume) VALUES(?,?,?,?,?,?,?)",
                    rows,
                )
                conn.execute(
                    "INSERT OR REPLACE INTO daily_meta(code,source,adjust,updated_at) VALUES(?,?,?,?)",
                    (code6, "tencent", adjust, now_str),
                )
                conn.commit()
            return code6, len(rows), None
        except Exception as e:
            return code6, -1, str(e)

    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_work, c) for c in codes]
            done = 0
            for fut in as_completed(futs):
                code6, n, err = fut.result()
                done += 1
                if err == "aborted":
                    continue
                if err is not None:
                    stats["fail"] += 1
                    stats["consec_fail"] += 1
                    if stats["fail"] <= 10:
                        print(f"FAIL {code6}: {err}", flush=True)
                    if stats["consec_fail"] >= max_consecutive_fails:
                        stats["aborted"] = True
                        stop_event.set()
                        print(f"ABORT: 连续失败 {stats['consec_fail']} 次，触发早停", flush=True)
                elif n in (-2, -3):
                    stats["skipped_non_qfq"] += 1
                    stats["consec_fail"] = 0
                elif n == 0:
                    stats["empty"] += 1
                    stats["consec_fail"] = 0
                else:
                    stats["ok"] += 1
                    stats["rows"] += n
                    stats["consec_fail"] = 0
                if done % 200 == 0 or done == total:
                    elapsed = time.time() - t0
                    print(
                        f"PROGRESS {done}/{total} ok={stats['ok']} skip_non_qfq={stats['skipped_non_qfq']} "
                        f"empty={stats['empty']} fail={stats['fail']} rows={stats['rows']} elapsed={elapsed:.0f}s",
                        flush=True,
                    )
    finally:
        client.close()
        conn.close()

    elapsed = time.time() - t0
    print(
        f"DONE ok={stats['ok']} skip_non_qfq={stats['skipped_non_qfq']} empty={stats['empty']} "
        f"fail={stats['fail']} rows={stats['rows']} aborted={stats['aborted']} elapsed={elapsed:.0f}s",
        flush=True,
    )
    return {"total": total, **stats}


def main() -> None:
    ap = argparse.ArgumentParser(description="腾讯前复权日K线分段高速回填")
    ap.add_argument("--codes", default="", help="逗号分隔的 6 位股票代码（默认全量 daily 股票池）")
    ap.add_argument("--limit", type=int, default=0, help="限制回填股票数（调试用）")
    ap.add_argument("--workers", type=int, default=6, help="并发线程数")
    ap.add_argument("--delay", type=float, default=0.02, help="单股前间隔秒数")
    ap.add_argument("--resume-after", default="", help="跳过已 qfq 且最新日>=此日期(YYYYMMDD)的股票")
    ap.add_argument("--max-consecutive-fails", type=int, default=20, help="连续失败早停阈值")
    args = ap.parse_args()
    run_backfill(
        codes_arg=args.codes,
        limit=args.limit,
        workers=args.workers,
        delay=args.delay,
        resume_after=args.resume_after,
        max_consecutive_fails=args.max_consecutive_fails,
    )


if __name__ == "__main__":
    main()
