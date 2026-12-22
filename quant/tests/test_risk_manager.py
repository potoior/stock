"""RiskManager 风险控制单元测试"""

import time

from risk_manager import RiskManager


class FakePositions:
    def __init__(self, cost):
        self.positions = {"600789": {"cost": cost}}


def test_init_config():
    rm = RiskManager()
    assert rm.config["max_single_position"] == 0.20


def test_daily_reset_and_record():
    rm = RiskManager()
    rm.reset_daily(time.strftime("%Y-%m-%d"))
    assert rm.daily_trades == 0
    rm.record_trade()
    assert rm.daily_trades == 1


def test_check_buy_allowed():
    rm = RiskManager()
    p = type("P", (object,), {"positions": {}, "cash": 100000})()
    ok, _, _ = rm.check_buy("600789", 10.0, p, 0, False)
    assert ok


def test_check_sell_stoploss():
    rm = RiskManager()
    fp = FakePositions(cost=10.0)
    sell, reason = rm.check_sell("600789", 9.0, fp)
    assert sell
    assert "止损" in reason


def test_check_sell_atr_dynamic():
    """高波动股(ATR=0.5)跌 6% 不被固定 5% 扫损，跌 11% 才触发 2*ATR 止损。"""
    rm = RiskManager({"atr_stop_mult": 2.0, "atr_take_mult": 3.0})
    fp = FakePositions(cost=10.0)
    # 2*ATR=1.0 -> -10% 止损；跌到 9.4 (-6%) 不触发
    sell, _ = rm.check_sell("600789", 9.4, fp, atr=0.5)
    assert not sell
    # 跌到 8.9 (-11%) 触发 ATR 止损
    sell, reason = rm.check_sell("600789", 8.9, fp, atr=0.5)
    assert sell and "ATR止损" in reason
    # 涨到 11.6 (+16%) 触发 3*ATR(+15%) 止盈
    sell, reason = rm.check_sell("600789", 11.6, fp, atr=0.5)
    assert sell and "ATR止盈" in reason


def test_check_buy_risk_budget():
    """风险预算模式下，高波动股仓位应低于低波动股。"""
    rm = RiskManager({"max_single_position": 0.20, "max_risk_per_trade": 0.01, "atr_stop_mult": 2.0})
    p = type("P", (object,), {"positions": {}, "cash": 100000})()
    ok_hi, amt_hi, _ = rm.check_buy("000001", 10.0, p, 0, False, atr=1.0, use_risk_budget=True)
    ok_lo, amt_lo, _ = rm.check_buy("600519", 10.0, p, 0, False, atr=0.2, use_risk_budget=True)
    assert ok_hi and ok_lo
    # atr=1.0 -> stop_dist=2.0 -> budget=1000 -> qty=500 -> amount=5000
    assert amt_hi == 5000.0
    # atr=0.2 -> 被单股上限 20% = 20000 截断
    assert amt_lo == 20000.0
    assert amt_hi < amt_lo


def test_check_buy_sector_concentration():
    """同板块仓位达到上限后禁止继续买入；未达上限时按剩余额度截断。"""
    rm = RiskManager({"max_single_position": 0.20, "max_sector_position": 0.30, "max_total_position": 0.80})
    # 总资产 100000，已持仓同板块“银行” 20000
    p = type("P", (object,), {
        "positions": {"600000": {"cost": 10.0, "qty": 2000}},
        "cash": 80000,
    })()
    sector_map = {"600000": "银行"}
    ok, amt, _ = rm.check_buy("601398", 5.0, p, 0, False, sector="银行", sector_map=sector_map)
    assert ok
    assert amt == 10000.0  # 仅剩 30% - 20% = 10% 板块额度

    # 已达 30% 板块上限时拒绝买入
    p_full = type("P", (object,), {
        "positions": {"600000": {"cost": 10.0, "qty": 3000}},
        "cash": 70000,
    })()
    ok, amt, reason = rm.check_buy("601398", 5.0, p_full, 0, False, sector="银行", sector_map=sector_map)
    assert not ok
    assert "板块[银行]" in reason
