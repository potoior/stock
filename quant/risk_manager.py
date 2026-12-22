class RiskManager:
    """风险控制模块

    不可逾越的红线：
    1. 永不全仓单只股票
    2. 永不加仓摊平亏损
    3. 单笔亏损超过阈值必须止损（固定比例或 ATR 波动率自适应）
    4. 大盘跌超 3% 当日停止交易
    5. 单日交易不超过 5 次
    6. 可选同行业/概念集中度上限与单笔风险预算仓位控制
    """

    def __init__(self, config=None):
        default = {
            "max_single_position": 0.20,  # 单股占总资金上限 20%
            "max_total_position": 0.80,  # 总仓位上限 80%
            "max_sector_position": 0.40,  # 单一行业/板块仓位上限 40%
            "stop_loss_pct": 0.05,  # 固定单笔止损 5%
            "take_profit_pct": 0.20,  # 固定止盈 20%
            "atr_stop_mult": 2.0,  # ATR 动态止损倍数
            "atr_take_mult": 3.0,  # ATR 动态止盈倍数
            "max_risk_per_trade": 0.01,  # 风险预算模式：单笔最大亏损占总资产 1%
            "max_daily_trades": 5,  # 单日最大交易次数
            "market_crash_pct": 0.03,  # 大盘跌超 3% 停止交易
            "no_averaging_down": True,  # 禁止摊平亏损
        }
        if config:
            default.update(config)
        self.config = default
        self.daily_trades = 0
        self.today = None

    def reset_daily(self, today):
        """新的一天重置交易计数"""
        if self.today != today:
            self.today = today
            self.daily_trades = 0

    def _estimate_total_value(self, code, price, portfolio):
        """用当前价估算总资产（其他持仓按成本估算）。"""
        est_mv = sum(p["cost"] * p["qty"] for p in portfolio.positions.values())
        extra = 0.0
        if code in portfolio.positions:
            p = portfolio.positions[code]
            extra = (price - p["cost"]) * p["qty"]
        return est_mv, portfolio.cash + est_mv + extra

    def _calc_buy_amount(self, price, total_value, atr=None, use_risk_budget=False):
        """计算建议买入金额：默认按单股上限，开启风险预算且有 ATR 时按波动率反推并受上限约束。"""
        cap = total_value * self.config["max_single_position"]
        if use_risk_budget and atr is not None and atr > 0 and price > 0:
            stop_dist = float(atr) * float(self.config["atr_stop_mult"])
            if stop_dist > 0:
                budget = total_value * float(self.config["max_risk_per_trade"])
                qty = budget / stop_dist
                return min(qty * price, cap)
        return cap

    def check_buy(
        self,
        code,
        price,
        portfolio,
        market_pct,
        position_has,
        atr=None,
        sector=None,
        sector_map=None,
        use_risk_budget=False,
    ):
        """检查是否可以买入，返回 (是否允许, 建议买入资金, 原因)。

        可选参数:
            atr: 个股 ATR 值（配合 use_risk_budget=True 按波动率反推仓位）
            sector: 本次买入股票所属行业/板块
            sector_map: {code: sector} 现有持仓板块映射
            use_risk_budget: 是否启用单笔风险预算仓位计算
        """
        if market_pct is not None and market_pct < -self.config["market_crash_pct"]:
            return False, 0, f"大盘跌 {market_pct:.2f}%，今日停止买入"
        if self.daily_trades >= self.config["max_daily_trades"]:
            return False, 0, "今日交易次数已达上限"
        if position_has and self.config["no_averaging_down"]:
            return False, 0, "已有持仓，禁止摊平"

        est_mv, total_value = self._estimate_total_value(code, price, portfolio)
        per_position = self._calc_buy_amount(
            price, total_value, atr=atr, use_risk_budget=use_risk_budget
        )
        if portfolio.cash < per_position:
            if use_risk_budget and portfolio.cash > 0:
                per_position = min(per_position, portfolio.cash)
            else:
                return False, 0, "可用资金不足"

        # 总仓位上限
        if (est_mv + per_position) > total_value * self.config["max_total_position"]:
            remaining = total_value * self.config["max_total_position"] - est_mv
            if remaining <= 0:
                return False, 0, f"总仓位已达上限 {self.config['max_total_position']:.0%}"
            per_position = min(per_position, remaining)

        # 行业/板块集中度上限（可选）
        if sector and sector_map:
            sector_mv = sum(
                p["cost"] * p["qty"]
                for c, p in portfolio.positions.items()
                if sector_map.get(c) == sector
            )
            max_sector_mv = total_value * self.config["max_sector_position"]
            if (sector_mv + per_position) > max_sector_mv:
                sector_rem = max_sector_mv - sector_mv
                if sector_rem <= 0:
                    return (
                        False,
                        0,
                        f"板块[{sector}]仓位已达上限 {self.config['max_sector_position']:.0%}",
                    )
                per_position = min(per_position, sector_rem)

        return True, per_position, "允许买入"

    def check_sell(self, code, price, portfolio, atr=None):
        """检查是否需要止损/止盈，返回 (是否卖出, 原因)。

        传入有效 atr (>0) 时启用 ATR 波动率自适应止损/止盈；否则使用固定比例。
        """
        if code not in portfolio.positions:
            return False, "无持仓"
        p = portfolio.positions[code]
        cost = p["cost"]
        if not cost:
            return False, ""
        pnl_pct = (price - cost) / cost

        if atr is not None and atr > 0:
            stop_pct = (float(atr) * float(self.config["atr_stop_mult"])) / cost
            take_pct = (float(atr) * float(self.config["atr_take_mult"])) / cost
            if pnl_pct <= -stop_pct:
                return True, f"ATR止损触发，亏损 {pnl_pct * 100:.2f}%（阈值 -{stop_pct * 100:.2f}%）"
            if pnl_pct >= take_pct:
                return True, f"ATR止盈触发，盈利 {pnl_pct * 100:.2f}%（阈值 +{take_pct * 100:.2f}%）"
            return False, ""

        if pnl_pct <= -self.config["stop_loss_pct"]:
            return True, f"止损触发，亏损 {pnl_pct * 100:.2f}%"
        if pnl_pct >= self.config["take_profit_pct"]:
            return True, f"止盈触发，盈利 {pnl_pct * 100:.2f}%"
        return False, ""

    def record_trade(self):
        self.daily_trades += 1

    def position_size(self, price, total_value, atr=None, use_risk_budget=False):
        """计算买入数量（默认按单股 20% 上限；可选风险预算模式）。"""
        if price <= 0:
            return 0
        max_amount = self._calc_buy_amount(
            price, total_value, atr=atr, use_risk_budget=use_risk_budget
        )
        qty = int(max_amount / price)
        return max(qty, 0)

    def get_status(self):
        return dict(self.config)
