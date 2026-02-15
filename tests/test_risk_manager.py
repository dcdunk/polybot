from __future__ import annotations

import pytest

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, Side
from src.core.models import ArbitrageOpportunity, PlannedTrade
from src.risk.kill_switch import KillSwitch
from src.risk.risk_manager import RiskManager


def _make_opportunity(
    profit: float = 1.0,
    cost: float = 10.0,
    condition_id: str = "cond_1",
) -> ArbitrageOpportunity:
    return ArbitrageOpportunity(
        type=ArbitrageType.SINGLE_CONDITION,
        condition_id=condition_id,
        trades=[
            PlannedTrade(
                token_id="yes_1",
                condition_id=condition_id,
                side=Side.BUY,
                size=cost / 2,
                limit_price=0.50,
                expected_fill_price=0.50,
            ),
        ],
        expected_profit=profit,
        expected_cost=cost,
    )


class TestKillSwitch:
    def test_default_not_engaged(self):
        ks = KillSwitch()
        assert not ks.is_engaged
        assert ks.check()

    def test_engage(self):
        ks = KillSwitch()
        ks.engage("test reason")
        assert ks.is_engaged
        assert not ks.check()
        assert ks.reason == "test reason"

    def test_reset(self):
        ks = KillSwitch()
        ks.engage("test")
        ks.reset()
        assert not ks.is_engaged
        assert ks.check()

    def test_double_engage_no_op(self):
        ks = KillSwitch()
        ks.engage("first")
        ks.engage("second")
        assert ks.reason == "first"  # First reason preserved


class TestRiskManager:
    def setup_method(self):
        self.settings = Settings(
            min_profit_threshold=0.05,
            max_position_per_market=100.0,
            max_total_exposure=500.0,
            daily_loss_limit=50.0,
        )
        self.kill_switch = KillSwitch()
        self.rm = RiskManager(self.settings, self.kill_switch)

    def test_approve_valid_opportunity(self):
        opp = _make_opportunity(profit=1.0, cost=10.0)
        decision = self.rm.evaluate(opp)
        assert decision.approved

    def test_reject_kill_switch_engaged(self):
        self.kill_switch.engage("manual stop")
        opp = _make_opportunity()
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert "Kill switch" in decision.reason

    def test_reject_below_profit_threshold(self):
        opp = _make_opportunity(profit=0.01, cost=10.0)
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert "profit threshold" in decision.reason

    def test_reject_per_market_limit(self):
        # Fill up market exposure
        self.rm.record_execution("cond_1", cost=90.0, pnl=5.0)
        # Try to add more to same market
        opp = _make_opportunity(profit=1.0, cost=20.0, condition_id="cond_1")
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert "Market position limit" in decision.reason

    def test_reject_total_exposure_limit(self):
        # Fill up total exposure
        self.rm.record_execution("cond_a", cost=480.0, pnl=10.0)
        opp = _make_opportunity(profit=1.0, cost=30.0, condition_id="cond_b")
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert "Total exposure" in decision.reason

    def test_daily_loss_limit_triggers_kill_switch(self):
        # Record losses exceeding daily limit
        self.rm.record_execution("cond_1", cost=100.0, pnl=-60.0)
        opp = _make_opportunity()
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert self.kill_switch.is_engaged

    def test_reset_daily(self):
        self.rm.record_execution("cond_1", cost=10.0, pnl=-5.0)
        assert self.rm.daily_pnl == -5.0
        self.rm.reset_daily()
        assert self.rm.daily_pnl == 0.0

    def test_different_markets_independent_limits(self):
        self.rm.record_execution("cond_1", cost=90.0, pnl=5.0)
        # Different market should still be allowed
        opp = _make_opportunity(profit=1.0, cost=90.0, condition_id="cond_2")
        decision = self.rm.evaluate(opp)
        assert decision.approved

    def test_live_rejects_per_order_notional_cap(self):
        self.settings.live_enable = True
        self.settings.live_max_notional_per_order = 5.0
        self.settings.live_enabled_strategies = "btc_5m_orderflow"
        opp = ArbitrageOpportunity(
            type=ArbitrageType.BTC_5M_ORDERFLOW,
            condition_id="cond_live",
            trades=[
                PlannedTrade(
                    token_id="tok_up",
                    condition_id="cond_live",
                    side=Side.BUY,
                    size=20.0,
                    limit_price=0.5,
                    expected_fill_price=0.5,
                )
            ],
            expected_profit=1.0,
            expected_cost=10.0,
        )

        decision = self.rm.evaluate(opp, execution_mode=ExecutionMode.LIVE)

        assert not decision.approved
        assert "per-order notional cap" in decision.reason

    def test_live_rejects_non_btc5m_strategy(self):
        self.settings.live_enable = True
        self.settings.live_enabled_strategies = "single_condition"
        opp = _make_opportunity(profit=1.0, cost=10.0)

        decision = self.rm.evaluate(opp, execution_mode=ExecutionMode.LIVE)

        assert not decision.approved
        assert "limited to btc_5m_orderflow" in decision.reason

    def test_live_rejects_daily_notional_cap(self):
        self.settings.live_enable = True
        self.settings.live_max_daily_notional = 15.0
        self.settings.live_max_notional_per_order = 100.0
        self.settings.live_enabled_strategies = "btc_5m_orderflow"
        self.rm.record_live_order_success(10.0)
        opp = ArbitrageOpportunity(
            type=ArbitrageType.BTC_5M_ORDERFLOW,
            condition_id="cond_live",
            trades=[
                PlannedTrade(
                    token_id="tok_up",
                    condition_id="cond_live",
                    side=Side.BUY,
                    size=20.0,
                    limit_price=0.5,
                    expected_fill_price=0.5,
                )
            ],
            expected_profit=1.0,
            expected_cost=10.0,
        )

        decision = self.rm.evaluate(opp, execution_mode=ExecutionMode.LIVE)

        assert not decision.approved
        assert "daily notional cap exceeded" in decision.reason

    def test_live_order_error_threshold_engages_kill_switch(self):
        self.settings.live_max_consecutive_order_errors = 2
        self.rm.record_live_order_error("first failure")
        assert not self.kill_switch.is_engaged

        self.rm.record_live_order_error("second failure")

        assert self.kill_switch.is_engaged
        assert "Live order error threshold reached" in self.kill_switch.reason

    def test_live_fill_counter_increments_and_resets(self):
        self.settings.live_max_fills = 0
        self.rm.record_live_order_success(1.0)
        self.rm.record_live_order_success(1.5)

        assert self.rm.live_successful_fills_count == 2
        assert self.rm.live_daily_notional == pytest.approx(2.5)

        self.rm.reset_daily()
        assert self.rm.live_successful_fills_count == 0
        assert self.rm.live_daily_notional == 0.0

    def test_live_fill_cap_engages_kill_switch(self):
        self.settings.live_max_fills = 2

        self.rm.record_live_order_success(1.0)
        assert not self.kill_switch.is_engaged

        self.rm.record_live_order_success(1.0)

        assert self.kill_switch.is_engaged
        assert "Live fill cap reached (2/2)" in self.kill_switch.reason

        opp = _make_opportunity(profit=1.0, cost=10.0)
        decision = self.rm.evaluate(opp)
        assert not decision.approved
        assert "Kill switch engaged" in decision.reason
