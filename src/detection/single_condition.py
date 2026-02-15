from __future__ import annotations

import logging
from typing import Optional

from src.core.enums import ArbitrageType, Side
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


class SingleConditionDetector(BaseDetector):
    """Detects single-condition arbitrage: YES + NO != $1.00.

    For a binary market, buying one YES share and one NO share guarantees
    a $1.00 payout at resolution (one wins, one loses, winner pays $1).

    Arbitrage exists when:
    - best_ask(YES) + best_ask(NO) < 1.00: buy both sides for guaranteed profit
    - best_bid(YES) + best_bid(NO) > 1.00: sell both sides (requires existing positions)

    Phase 1 only implements the buy-both-sides case (no position tracking yet).
    """

    def __init__(
        self,
        min_profit_threshold: float = 0.05,
        min_liquidity: float = 10.0,
        max_trade_size: float = 5000.0,
    ) -> None:
        self._min_profit = min_profit_threshold
        self._min_liquidity = min_liquidity
        self._max_trade_size = max_trade_size

    @property
    def name(self) -> str:
        return "SingleCondition"

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check if YES + NO < $1.00 with sufficient liquidity."""
        yes_token = market.yes_token
        no_token = market.no_token

        if yes_token is None or no_token is None:
            return None

        yes_book = market.get_orderbook(yes_token.token_id)
        no_book = market.get_orderbook(no_token.token_id)

        if yes_book is None or no_book is None:
            return None

        yes_ask = yes_book.best_ask
        no_ask = no_book.best_ask

        if yes_ask is None or no_ask is None:
            return None

        combined_cost = yes_ask + no_ask

        # Check for buy-both-sides arbitrage
        if combined_cost >= 1.0:
            return None

        gross_profit_per_share = 1.0 - combined_cost

        # Determine executable size: min of available liquidity on both sides
        yes_available = yes_book.best_ask_size
        no_available = no_book.best_ask_size
        executable_shares = min(yes_available, no_available, self._max_trade_size)

        if executable_shares <= 0:
            return None

        # Walk the book for the full size to get actual VWAP
        yes_vwap, yes_fillable = yes_book.simulate_buy(executable_shares)
        no_vwap, no_fillable = no_book.simulate_buy(executable_shares)

        # Actual executable size is the min of what both sides can fill
        actual_shares = min(yes_fillable, no_fillable)
        if actual_shares <= 0:
            return None

        # Recalculate with VWAP
        actual_combined_cost_per_share = yes_vwap + no_vwap
        if actual_combined_cost_per_share >= 1.0:
            return None

        actual_profit_per_share = 1.0 - actual_combined_cost_per_share
        total_profit = actual_profit_per_share * actual_shares
        total_cost = actual_combined_cost_per_share * actual_shares

        # Check thresholds
        if total_profit < self._min_profit:
            return None

        if total_cost < self._min_liquidity:
            return None

        # Build planned trades
        trades = [
            PlannedTrade(
                token_id=yes_token.token_id,
                condition_id=market.condition_id,
                side=Side.BUY,
                size=actual_shares,
                limit_price=yes_ask,
                expected_fill_price=yes_vwap,
            ),
            PlannedTrade(
                token_id=no_token.token_id,
                condition_id=market.condition_id,
                side=Side.BUY,
                size=actual_shares,
                limit_price=no_ask,
                expected_fill_price=no_vwap,
            ),
        ]

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.SINGLE_CONDITION,
            condition_id=market.condition_id,
            trades=trades,
            expected_profit=total_profit,
            expected_cost=total_cost,
            liquidity_available=total_cost,
        )

        logger.info(
            "Arbitrage detected: %s | YES=%.4f NO=%.4f | cost=%.4f | "
            "profit=$%.2f (%.1f%%) | shares=%.1f",
            market.question[:60],
            yes_vwap,
            no_vwap,
            actual_combined_cost_per_share,
            total_profit,
            opportunity.profit_pct,
            actual_shares,
        )

        return opportunity
