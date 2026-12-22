"""market_state 单元测试：表创建、状态读写与 ST/停牌/涨跌停可成交判断。"""

import market_state as ms


def test_upsert_and_get_daily_state(tmp_path):
    db = tmp_path / "state.db"
    rows = [
        {
            "code": "600519",
            "date": "20240102",
            "amount": 5.2e9,
            "turnover": 0.45,
            "is_st": False,
            "is_suspended": False,
            "limit_up": 1800.0,
            "limit_down": 1472.0,
        }
    ]
    assert ms.upsert_daily_state(rows, db_path=db) == 1
    st = ms.get_daily_state("600519", "20240102", db_path=db)
    assert st is not None
    assert st["amount"] == 5.2e9
    assert st["limit_up"] == 1800.0
    assert ms.get_daily_state("600519", "20990101", db_path=db) is None


def test_is_tradable_rules():
    assert ms.is_tradable(None, 10.0, "buy")[0] is True
    assert ms.is_tradable({"is_suspended": 1}, 10.0, "buy") == (False, "停牌不可成交")
    assert ms.is_tradable({"is_st": 1}, 10.0, "buy", skip_st=True) == (False, "ST股过滤")
    assert ms.is_tradable({"is_st": 1}, 10.0, "buy", skip_st=False)[0] is True
    assert ms.is_tradable({"limit_up": 11.0}, 11.0, "buy") == (False, "涨停不可买入")
    assert ms.is_tradable({"limit_up": 11.0}, 10.5, "buy")[0] is True
    assert ms.is_tradable({"limit_down": 9.0}, 9.0, "sell") == (False, "跌停不可卖出")
    assert ms.is_tradable({"limit_down": 9.0}, 9.5, "sell")[0] is True
