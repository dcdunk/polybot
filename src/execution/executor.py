from __future__ import annotations

import logging
import time
from typing import Optional

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, OpportunityStatus, Side
from src.core.models import ArbitrageOpportunity, ExecutionResult
from src.data.market_store import MarketStore
from src.execution.fill_simulator import FillSimulator

logger = logging.getLogger(__name__)


class Executor:
    """Executes arbitrage opportunities.

    In PAPER mode: simulates fills against the current order book and
    records virtual P&L without submitting real orders.

    In LIVE mode: (Phase 2) would submit real orders via py-clob-client.
    """

    def __init__(self, settings: Settings, market_store: MarketStore) -> None:
        self.settings = settings
        self.market_store = market_store
        self.mode = settings.execution_mode

    async def execute(self, opportunity: ArbitrageOpportunity) -> ExecutionResult:
        """Execute an arbitrage opportunity.

        Re-verifies prices against current order book state before executing.
        """
        start = time.monotonic()
        opportunity.status = OpportunityStatus.EXECUTING

        if self.mode == ExecutionMode.PAPER:
            result = self._paper_execute(opportunity)
        else:
            result = self._live_execute(opportunity)

        result.latency_ms = (time.monotonic() - start) * 1000
        return result

    def _paper_execute(self, opportunity: ArbitrageOpportunity) -> ExecutionResult:
        """Simulate execution against current order book state."""
        total_cost = 0.0
        total_revenue = 0.0
        all_filled = True

        for trade in opportunity.trades:
            ob = self.market_store.get_orderbook(trade.token_id)
            if ob is None:
                logger.warning(
                    "No orderbook for token %s during paper execution",
                    trade.token_id,
                )
                all_filled = False
                break

            # Limit order strategies (e.g., market making): assume fill at
            # the limit price. The detector already validated book depth and
            # spread. Walking the book would incorrectly reject these orders
            # since limit orders sit inside the spread, not at market.
            if opportunity.type == ArbitrageType.MARKET_MAKING:
                fill_cost = trade.expected_fill_price * trade.size
                if trade.side == Side.BUY:
                    total_cost += fill_cost
                else:
                    total_revenue += fill_cost
                continue

            # Market order strategies: walk the book for realistic fills
            book = ob.book

            if trade.side == Side.SELL:
                fill = FillSimulator.simulate_sell(book, trade.size)
            else:
                fill = FillSimulator.simulate_buy(book, trade.size)

            if fill.fillable_size < trade.size * 0.95:
                logger.warning(
                    "Insufficient liquidity for %s: wanted %.1f, available %.1f",
                    trade.token_id,
                    trade.size,
                    fill.fillable_size,
                )
                all_filled = False
                break

            # Check if price has moved against us (direction depends on side)
            if trade.side == Side.BUY and fill.vwap > trade.limit_price * 1.01:
                logger.warning(
                    "Price moved up: expected %.4f, now %.4f for %s",
                    trade.expected_fill_price,
                    fill.vwap,
                    trade.token_id,
                )
                all_filled = False
                break
            elif trade.side == Side.SELL and fill.vwap < trade.limit_price * 0.99:
                logger.warning(
                    "Price moved down: expected %.4f, now %.4f for %s",
                    trade.expected_fill_price,
                    fill.vwap,
                    trade.token_id,
                )
                all_filled = False
                break

            if trade.side == Side.BUY:
                total_cost += fill.total_cost
            else:
                total_revenue += fill.total_cost  # simulate_sell returns revenue

        if not all_filled:
            opportunity.status = OpportunityStatus.FAILED
            return ExecutionResult(
                opportunity_id=opportunity.id,
                success=False,
                error="Insufficient liquidity or price moved",
            )

        # Strategy-specific payout calculation
        total_payout = self._calculate_payout(opportunity, total_cost, total_revenue)
        net_cost = total_cost - total_revenue
        slippage = net_cost - opportunity.expected_cost

        opportunity.status = OpportunityStatus.EXECUTED

        logger.info(
            "[PAPER] Executed %s (%s) | cost=$%.2f | revenue=$%.2f | "
            "payout=$%.2f | profit=$%.2f | slippage=$%.4f",
            opportunity.id,
            opportunity.type.value,
            total_cost,
            total_revenue,
            total_payout,
            total_payout - net_cost,
            slippage,
        )

        return ExecutionResult(
            opportunity_id=opportunity.id,
            success=True,
            total_cost=net_cost,
            total_payout=total_payout,
            realized_profit=total_payout - net_cost,
            slippage=slippage,
        )

    def _calculate_payout(
        self,
        opportunity: ArbitrageOpportunity,
        total_cost: float,
        total_revenue: float,
    ) -> float:
        """Calculate expected payout based on strategy type."""
        if opportunity.type in (
            ArbitrageType.SINGLE_CONDITION,
            ArbitrageType.NEGRISK_REBALANCE,
            ArbitrageType.EXPIRY_CONVERGENCE,
        ):
            # Guaranteed $1 per share at resolution
            shares = opportunity.trades[0].size
            return shares

        elif opportunity.type == ArbitrageType.MARKET_MAKING:
            # Profit is spread captured: revenue from sell side
            return total_revenue

        elif opportunity.type in (
            ArbitrageType.MOMENTUM,
            ArbitrageType.COPY_TRADE,
            ArbitrageType.LIQUIDITY_IMBALANCE,
            ArbitrageType.NEWS_DRIVEN,
            ArbitrageType.BTC_5M_ORDERFLOW,
        ):
            # Expected value based on predicted movement / flow / news impact
            return total_cost + opportunity.expected_profit

        else:
            return total_cost + opportunity.expected_profit

    def _live_execute(self, opportunity: ArbitrageOpportunity) -> ExecutionResult:
        """Live execution (Phase 2 - not implemented yet)."""
        logger.error("Live execution not implemented yet")
        opportunity.status = OpportunityStatus.FAILED
        return ExecutionResult(
            opportunity_id=opportunity.id,
            success=False,
            error="Live execution not implemented",
        )
