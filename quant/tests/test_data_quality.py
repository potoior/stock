"""data_quality 单元测试：OHLC 逻辑、重复日、极端跳空、零成交、停更检测。"""

import sqlite3

import pandas as pd

import data_quality as dq


def _make_df(rows: list[tuple]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])


def test_audit_dataframe_clean():
    df = _make_df([
        ("20240102", 10.0, 10.2, 10.3, 9.9, 10000),
        ("20240103", 10.2, 10.5, 10.6, 10.1, 12000),
    ])
    assert dq.audit_dataframe(df, "600519", latest_market_date="20240105") == []


def test_audit_dataframe_detects_all_anomalies():
    df = _make_df([
        ("20240102", 10.0, 10.0, 9.5, 10.5, 0),      # ohlc_mismatch (high < low)
        ("20240102", 10.0, 10.0, 10.1, 9.9, 0),      # duplicate_date
        ("20240103", 10.0, 0.0, 10.0, 0.0, 0),       # invalid_price
        ("20240104", 10.0, 20.0, 20.0, 10.0, 0),     # extreme_jump (+100% vs prev valid)
    ])
    issues = dq.audit_dataframe(df, "000001", latest_market_date="20240201", jump_threshold=0.35, stale_days=14)
    types = {it["type"] for it in issues}
    assert "duplicate_date" in types
    assert "ohlc_mismatch" in types
    assert "invalid_price" in types
    assert "high_zero_volume" in types
    assert "stale_data" in types


def test_run_audit_and_write_report(tmp_path):
    db = tmp_path / "daily.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE daily(code TEXT, date TEXT, open REAL, close REAL, high REAL, low REAL, volume REAL)"
    )
    conn.executemany(
        "INSERT INTO daily VALUES(?,?,?,?,?,?,?)",
        [
            ("600519", "20240102", 100.0, 102.0, 103.0, 99.0, 5000.0),
            ("600519", "20240103", 102.0, 160.0, 161.0, 101.0, 8000.0),  # +56.9% jump
        ],
    )
    conn.commit()
    conn.close()

    report = dq.run_audit(db_path=db, jump_threshold=0.35)
    assert report["stocks_checked"] == 1
    assert report["rows_checked"] == 2
    assert report["counts_by_type"]["extreme_jump"] == 1

    md_p = tmp_path / "dq.md"
    js_p = tmp_path / "dq.json"
    dq.write_report(report, md_path=md_p, json_path=js_p)
    assert "extreme_jump" in md_p.read_text(encoding="utf-8")
    assert js_p.exists()
