"""ingest_baostock 单元测试：离线验证代码转换、字段标准化与 SQLite 写入（不依赖 baostock）。"""

import sqlite3

import ingest_baostock as ib
import market_state as ms


def test_code_conversions():
    assert ib._to_code6("sh.600519") == "600519"
    assert ib._to_code6("sz.000001") == "000001"
    assert ib._to_bs_code("600519") == "sh.600519"
    assert ib._to_bs_code("300750") == "sz.300750"
    assert ib._to_bs_code("830799") == "bj.830799"


def test_normalize_and_save_basic_and_calendar(tmp_path):
    db = tmp_path / "bs.db"
    basic = ib.normalize_stock_basic_row({
        "code": "sz.000001",
        "code_name": "平安银行",
        "ipoDate": "1991-04-03",
        "outDate": "",
        "status": "1",
    })
    delisted = ib.normalize_stock_basic_row({
        "code": "sh.600001",
        "code_name": "邯郸钢铁",
        "ipoDate": "1998-01-22",
        "outDate": "2009-12-29",
        "status": "0",
    })
    assert basic is not None and basic["is_active"] == 1
    assert delisted is not None and delisted["is_active"] == 0 and delisted["delist_date"] == "20091229"
    assert ib.save_stock_basic([basic, delisted], db_path=db) == 2

    cal = [
        ib.normalize_calendar_row({"calendar_date": "2024-01-01", "is_trading_day": "0"}),
        ib.normalize_calendar_row({"calendar_date": "2024-01-02", "is_trading_day": "1"}),
    ]
    assert ib.save_trade_calendar(cal, db_path=db) == 2

    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT COUNT(*) FROM stock_basic").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM trade_calendar WHERE is_open=1").fetchone()[0] == 1
    conn.close()


def test_normalize_daily_state_limits_and_st(tmp_path):
    db = tmp_path / "state.db"
    st_row = ib.normalize_daily_state_row({
        "code": "sz.000001",
        "date": "2024-01-02",
        "preclose": "10.00",
        "amount": "123456789",
        "turn": "1.25",
        "tradestatus": "1",
        "isST": "1",
    })
    assert st_row is not None
    assert st_row["is_st"] is True
    assert st_row["limit_up"] == 10.50
    assert st_row["limit_down"] == 9.50

    cyb_row = ib.normalize_daily_state_row({
        "code": "sz.300750",
        "date": "2024-01-02",
        "preclose": "100.00",
        "amount": "500000000",
        "turn": "2.00",
        "tradestatus": "0",
        "isST": "0",
    })
    assert cyb_row is not None
    assert cyb_row["is_suspended"] is True
    assert cyb_row["limit_up"] == 120.0
    assert cyb_row["limit_down"] == 80.0

    assert ms.upsert_daily_state([st_row, cyb_row], db_path=db) == 2
    loaded = ms.get_daily_state("300750", "20240102", db_path=db)
    assert loaded is not None and loaded["is_suspended"] == 1


def test_check_bs_error_blacklist_aborts():
    import pytest

    class FakeRs:
        error_code = "10001011"
        error_msg = "黑名单用户，请与管理员联系"

    with pytest.raises(ib.BaoStockAbortedError):
        ib._check_bs_error(FakeRs(), "000672")
