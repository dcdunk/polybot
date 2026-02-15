from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode, OpportunityStatus, Side
from src.core.exceptions import OrderError
from src.core.models import ArbitrageOpportunity, ExecutionResult
from src.data.market_store import MarketStore
from src.execution.fill_simulator import FillSimulator
from src.execution.live_client import LiveClient, LiveOrderResult

logger = logging.getLogger(__name__)


class Executor:
    """Executes arbitrage opportunities.

    In PAPER mode: simulates fills against the current order book and
    records virtual P&L without submitting real orders.

    In LIVE mode (v1): submits real FOK limit orders for BTC 5M only.
    """

    def __init__(
        self,
        settings: Settings,
        market_store: MarketStore,
        live_client: LiveClient | None = None,
    ) -> None:
        self.settings = settings
        self.market_store = market_store
        self.mode = settings.execution_mode
        self._live_client = live_client

    async def execute(self, opportunity: ArbitrageOpportunity) -> ExecutionResult:
        """Execute an arbitrage opportunity.

        Re-verifies prices against current order book state before executing.
        """
        start = time.monotonic()
        opportunity.status = OpportunityStatus.EXECUTING

        if self.mode == ExecutionMode.PAPER:
            result = self._paper_execute(opportunity)
        else:
            result = await self._live_execute(opportunity)

        result.latency_ms = (time.monotonic() - start) * 1000
        return result

    async def preflight_live(self) -> dict[str, str]:
        """Validate live client credentials/connectivity for live mode."""
        if self.mode != ExecutionMode.LIVE:
            return {}
        client = self._get_live_client()
        details = await client.preflight()
        address = str(details.get("address", ""))
        logger.info(
            "Live execution preflight passed",
            execution_mode=self.mode.value,
            live_enable=self.settings.live_enable,
            address=address,
        )
        return {"address": address}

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
                execution_mode="paper",
                venue="simulated",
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
            execution_mode="paper",
            venue="simulated",
            fill_price=(net_cost / opportunity.trades[0].size if opportunity.trades else None),
            fill_size=(opportunity.trades[0].size if opportunity.trades else None),
        )

    async def _live_execute(self, opportunity: ArbitrageOpportunity) -> ExecutionResult:
        """Submit real orders to Polymarket CLOB with strict guards."""
        if self.settings.live_require_explicit_enable and not self.settings.live_enable:
            return self._live_failure(opportunity, "Live mode not armed (POLY_LIVE_ENABLE=false)")

        live_enabled = self.settings.live_enabled_strategy_set()
        if opportunity.type.value not in live_enabled:
            return self._live_failure(
                opportunity,
                f"Strategy {opportunity.type.value} is not enabled for live execution",
            )

        if opportunity.type != ArbitrageType.BTC_5M_ORDERFLOW:
            return self._live_failure(
                opportunity,
                "Live execution is limited to btc_5m_orderflow in this release",
            )

        if len(opportunity.trades) != 1:
            return self._live_failure(opportunity, "BTC5m live execution expects exactly one trade")

        trade = opportunity.trades[0]
        if trade.side != Side.BUY:
            return self._live_failure(opportunity, "BTC5m live execution supports BUY entries only")

        protected_limit = self._protected_limit_price(trade.limit_price, trade.side)
        protected_notional = protected_limit * trade.size

        if protected_notional > self.settings.live_max_notional_per_order:
            return self._live_failure(
                opportunity,
                (
                    f"Live notional exceeds per-order cap: ${protected_notional:.2f} "
                    f"> ${self.settings.live_max_notional_per_order:.2f}"
                ),
            )

        client = self._get_live_client()

        try:
            submit = await client.place_limit_order_fok(
                token_id=trade.token_id,
                side=trade.side,
                size=trade.size,
                limit_price=protected_limit,
            )
        except OrderError as exc:
            return self._live_failure(opportunity, str(exc))

        logger.info(
            "[LIVE] Order submit: opp=%s token=%s size=%.4f limit=%.4f accepted=%s order_id=%s",
            opportunity.id,
            trade.token_id,
            trade.size,
            protected_limit,
            submit.accepted,
            submit.order_id,
        )

        if not submit.accepted:
            return self._live_failure(
                opportunity,
                submit.message or submit.status or "Live order rejected",
                order_id=submit.order_id,
            )

        fill_price = submit.fill_price
        fill_size = submit.fill_size
        if (
            submit.order_id
            and (fill_price is None or fill_size is None or fill_size < trade.size * 0.99)
        ):
            reconciled = await self._reconcile_live_fill(submit.order_id)
            if reconciled is not None:
                fill_price = reconciled.fill_price if reconciled.fill_price is not None else fill_price
                fill_size = reconciled.fill_size if reconciled.fill_size is not None else fill_size

        if fill_price is None or fill_size is None:
            return self._live_failure(
                opportunity,
                "Live fill details unavailable after reconciliation",
                order_id=submit.order_id,
            )

        if fill_size < trade.size * 0.99:
            return self._live_failure(
                opportunity,
                f"Live order not fully filled: {fill_size:.4f}/{trade.size:.4f}",
                order_id=submit.order_id,
                fill_price=fill_price,
                fill_size=fill_size,
            )

        total_cost = fill_price * fill_size
        slippage = total_cost - opportunity.expected_cost

        max_allowed_price = trade.expected_fill_price * (1 + self.settings.max_slippage_bps / 10_000)
        if fill_price > max_allowed_price:
            return self._live_failure(
                opportunity,
                (
                    f"Live fill price exceeded slippage guard: {fill_price:.4f} "
                    f"> {max_allowed_price:.4f}"
                ),
                order_id=submit.order_id,
                fill_price=fill_price,
                fill_size=fill_size,
            )

        total_payout = self._calculate_payout(opportunity, total_cost, 0.0)

        opportunity.status = OpportunityStatus.EXECUTED
        logger.info(
            "[LIVE] Executed %s (%s) | order_id=%s | fill=%.4f x %.4f | cost=$%.2f",
            opportunity.id,
            opportunity.type.value,
            submit.order_id,
            fill_price,
            fill_size,
            total_cost,
        )

        return ExecutionResult(
            opportunity_id=opportunity.id,
            success=True,
            total_cost=total_cost,
            total_payout=total_payout,
            realized_profit=total_payout - total_cost,
            slippage=slippage,
            execution_mode="live",
            order_id=submit.order_id,
            venue="polymarket_clob",
            fill_price=fill_price,
            fill_size=fill_size,
        )

    async def _reconcile_live_fill(self, order_id: str) -> LiveOrderResult | None:
        timeout_s = max(self.settings.live_order_reconcile_timeout_seconds, 0.1)
        deadline = time.monotonic() + timeout_s
        client = self._get_live_client()

        while time.monotonic() < deadline:
            try:
                current = await client.get_order(order_id)
            except OrderError:
                await asyncio.sleep(0.2)
                continue

            if current.fill_size is not None and current.fill_size > 0:
                return current

            await asyncio.sleep(0.2)

        return None

    def _protected_limit_price(self, base_limit: float, side: Side) -> float:
        protection = self.settings.live_price_protection_bps / 10_000
        if side == Side.BUY:
            return min(0.9999, base_limit * (1 + protection))
        return max(0.0001, base_limit * (1 - protection))

    def _get_live_client(self) -> LiveClient:
        if self._live_client is None:
            self._live_client = LiveClient(self.settings)
        return self._live_client

    def _live_failure(
        self,
        opportunity: ArbitrageOpportunity,
        message: str,
        *,
        order_id: str | None = None,
        fill_price: float | None = None,
        fill_size: float | None = None,
    ) -> ExecutionResult:
        opportunity.status = OpportunityStatus.FAILED
        logger.error("[LIVE] Execution failed: %s | %s", opportunity.id, message)
        return ExecutionResult(
            opportunity_id=opportunity.id,
            success=False,
            error=message,
            execution_mode="live",
            order_id=order_id,
            venue="polymarket_clob",
            fill_price=fill_price,
            fill_size=fill_size,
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
