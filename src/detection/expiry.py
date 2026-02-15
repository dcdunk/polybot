"""Expiry Convergence detector — buy near-certain outcomes near resolution.

Markets approaching their resolution date sometimes still trade at a discount
(e.g., YES at $0.93 when the outcome is already all but decided).  Buying
these outcomes yields guaranteed profit when the market resolves to $1.00.

This detector is **non-stateful**: it only inspects the market's ``end_date``
and current order book prices.  No EventBus subscription is needed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from src.core.enums import ArbitrageType, Side
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


class ExpiryConvergenceDetector(BaseDetector):
    """Detects near-certain outcomes in markets approaching resolution.

    If a market is within *max_days* of expiry and an outcome trades at a
    high price (e.g., YES at $0.93), buying that outcome yields guaranteed
    profit when the market resolves to $1.00.

    Also checks the NO side: if YES is very cheap (best ask < 1 - min_price),
    buying NO is equivalent to buying a near-certain outcome.
    """

    def __init__(
        self,
        max_days: float = 3.0,
        min_price: float = 0.90,
        max_price: float = 0.99,
        order_size: float = 100.0,
        min_profit_per_share: float = 0.01,
        min_total_profit: float = 0.05,
    ) -> None:
        self._max_days = max_days
        self._min_price = min_price
        self._max_price = max_price
        self._order_size = order_size
        self._min_profit_per_share = min_profit_per_share
        self._min_total_profit = min_total_profit

    # ------------------------------------------------------------------
    # BaseDetector interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "ExpiryConvergence"

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check if *market* is near expiry with a near-certain outcome."""

        # Gate 1: must have an end_date
        if market.end_date is None:
            return None

        # Gate 2: must be within the expiry window
        now = datetime.now(timezone.utc)
        end_date = market.end_date
        # Ensure timezone-aware comparison (treat naive dates as UTC)
        if end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=timezone.utc)
        time_to_expiry = end_date - now
        days_remaining = time_to_expiry.total_seconds() / 86400.0

        if days_remaining < 0:
            return None  # already expired / resolved
        if days_remaining > self._max_days:
            return None  # too far from expiry

        # Gate 3: need both tokens
        yes_token = market.yes_token
        no_token = market.no_token
        if yes_token is None or no_token is None:
            return None

        # Check YES side: is YES near-certain?  (ask in [min_price, max_price])
        yes_opp = self._check_side(market, yes_token.token_id, days_remaining)
        if yes_opp is not None:
            return yes_opp

        # Check NO side: is NO near-certain?
        no_opp = self._check_side(market, no_token.token_id, days_remaining)
        if no_opp is not None:
            return no_opp

        return None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _check_side(
        self,
        market: Market,
        token_id: str,
        days_remaining: float,
    ) -> Optional[ArbitrageOpportunity]:
        """Return an opportunity if *token_id*'s ask is in the buy zone."""
        book = market.get_orderbook(token_id)
        if book is None:
            return None

        best_ask = book.best_ask
        if best_ask is None:
            return None

        # Price must sit in the [min_price, max_price] band
        if best_ask < self._min_price or best_ask > self._max_price:
            return None

        # Quick profit-per-share sanity check (before fill simulation)
        profit_per_share = 1.0 - best_ask
        if profit_per_share < self._min_profit_per_share:
            return None

        # Walk the ask book for a realistic VWAP fill
        vwap, fillable = book.simulate_buy(self._order_size)
        if fillable <= 0:
            return None

        actual_size = min(fillable, self._order_size)

        # VWAP-based profit check (VWAP >= best_ask → less profit)
        actual_profit_per_share = 1.0 - vwap
        if actual_profit_per_share < self._min_profit_per_share:
            return None

        total_profit = actual_profit_per_share * actual_size
        total_cost = vwap * actual_size

        if total_profit < self._min_total_profit:
            return None

        trade = PlannedTrade(
            token_id=token_id,
            condition_id=market.condition_id,
            side=Side.BUY,
            size=actual_size,
            limit_price=best_ask,
            expected_fill_price=vwap,
        )

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.EXPIRY_CONVERGENCE,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=total_profit,
            expected_cost=total_cost,
            liquidity_available=total_cost,
        )

        logger.info(
            "Expiry convergence: %s | token=%s | ask=%.4f | vwap=%.4f | "
            "profit=$%.2f (%.1f%%) | shares=%.1f | expires_in=%.1f days",
            market.question[:60],
            token_id,
            best_ask,
            vwap,
            total_profit,
            opportunity.profit_pct,
            actual_size,
            days_remaining,
        )

        return opportunity
