"""data_fetcher 复权口径保护单元测试（不联网，使用 tmp_path sqlite）。"""

import sqlite3

import pandas as pd

import data_fetcher as fetcher


def _make_kline(code: str, dates: list[str], close: float, source: str, adjust: str) -> pd.DataFrame:
    df = pd.DataFrame([
        {
            "code": code,
            "date": d,
            "open": close,
            "close": close,
            "high": close,
            "low": close,
            "volume": 1000.0,
        }
        for d in dates
    ])
    df.attrs["source"] = source
    df.attrs["adjust"] = adjust
    return df


def _reset_fetcher_db(monkeypatch, tmp_path):
    db = tmp_path / "cache.db"
    monkeypatch.setattr(fetcher, "CACHE_DB", db)
    monkeypatch.setattr(fetcher, "_daily_table_inited", False)
    if hasattr(fetcher._tl, "conn"):
        try:
            fetcher._tl.conn.close()
        except Exception:
            pass
        delattr(fetcher._tl, "conn")
    return db


def test_qfq_cache_rejects_unadjusted_fallback_overwrite(monkeypatch, tmp_path):
    """已有 tencent/qfq 缓存时，不得用 sina/none fallback 覆盖混写。"""
    db = _reset_fetcher_db(monkeypatch, tmp_path)

    # 先写入昨日 tencent/qfq 数据
    qfq_df = _make_kline("600519", ["20240101", "20240102"], 100.0, "tencent", "qfq")
    monkeypatch.setattr(fetcher, "fetch_qfq_tencent", lambda code, datalen=320: qfq_df)
    res1 = fetcher.get_daily_data("600519", days=10)
    assert float(res1["close"].iloc[-1]) == 100.0

    # 模拟腾讯失败，fallback 返回 sina/none（价格不同，如未复权 500.0）
    sina_df = _make_kline("600519", ["20240102", "20240103"], 500.0, "sina", "none")
    monkeypatch.setattr(fetcher, "fetch_qfq_tencent", lambda code, datalen=320: sina_df)
    res2 = fetcher.get_daily_data("600519", days=10)

    # 必须保留原 tencent/qfq 数据，不被 500.0 混写污染
    assert len(res2) == 2
    assert float(res2["close"].iloc[-1]) == 100.0

    conn = sqlite3.connect(str(db))
    src, adj = conn.execute("SELECT source, adjust FROM daily_meta WHERE code='600519'").fetchone()
    conn.close()
    assert (src, adj) == ("tencent", "qfq")


def test_upgrade_from_unadjusted_to_qfq_replaces_cleanly(monkeypatch, tmp_path):
    """首次由 sina/none 建缓存后，下次拿到 tencent/qfq 应整股替换为干净序列。"""
    db = _reset_fetcher_db(monkeypatch, tmp_path)

    sina_df = _make_kline("000001", ["20240101", "20240102"], 20.0, "sina", "none")
    monkeypatch.setattr(fetcher, "fetch_qfq_tencent", lambda code, datalen=320: sina_df)
    fetcher.get_daily_data("000001", days=10)

    qfq_df = _make_kline("000001", ["20240102", "20240103"], 12.0, "tencent", "qfq")
    monkeypatch.setattr(fetcher, "fetch_qfq_tencent", lambda code, datalen=320: qfq_df)
    res = fetcher.get_daily_data("000001", days=10)

    # 应只剩新序列（不含旧 20240101 的 20.0）
    assert len(res) == 2
    assert (res["close"] == 12.0).all()

    conn = sqlite3.connect(str(db))
    src, adj = conn.execute("SELECT source, adjust FROM daily_meta WHERE code='000001'").fetchone()
    conn.close()
    assert (src, adj) == ("tencent", "qfq")
