from __future__ import annotations

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, Side
from src.core.events import EventBus
from src.core.models import ArbitrageOpportunity, PlannedTrade
from src.data.market_store import MarketStore
from src.execution.executor import Executor


def test_btc5m_payout_uses_directional_branch():
    settings = Settings(execution_mode=ExecutionMode.PAPER)
    executor = Executor(settings, MarketStore(EventBus()))

    opp = ArbitrageOpportunity(
        type=ArbitrageType.BTC_5M_ORDERFLOW,
        condition_id="cond_1",
        trades=[
            PlannedTrade(
                token_id="tok_up",
                condition_id="cond_1",
                side=Side.BUY,
                size=50.0,
                limit_price=0.5,
                expected_fill_price=0.5,
            )
        ],
        expected_profit=3.0,
        expected_cost=25.0,
    )

    payout = executor._calculate_payout(
        opp,
        total_cost=25.0,
        total_revenue=0.0,
    )
    assert payout == 28.0
