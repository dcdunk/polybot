from __future__ import annotations

import logging
from typing import Optional

from src.core.enums import ArbitrageType, Side
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


class NegRiskDetector(BaseDetector):
    """Detects NegRisk cross-market arbitrage.

    In a NegRisk event, multiple binary markets share the same underlying
    event (e.g., "Who wins the election?" with outcomes A, B, C).
    Each outcome has a YES/NO market.

    Arbitrage: sum of best_ask(YES) across all outcomes < $1.00.
    Buying YES on every outcome guarantees exactly one pays $1.
    """

    def __init__(
        self,
        min_profit_threshold: float = 0.02,
        min_liquidity: float = 10.0,
        max_trade_size: float = 5000.0,
    ) -> None:
        self._min_profit = min_profit_threshold
        self._min_liquidity = min_liquidity
        self._max_trade_size = max_trade_size

    @property
    def name(self) -> str:
        return "NegRisk"

    @property
    def is_multi_market(self) -> bool:
        return True

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Single-market detect is not applicable for NegRisk."""
        return None

    def detect_multi(self, markets: list[Market]) -> list[ArbitrageOpportunity]:
        """Check if sum of YES asks across event markets < $1.00."""
        if len(markets) < 2:
            return []

        # Collect YES token asks for each market
        market_asks: list[tuple[Market, float, float]] = []
        for m in markets:
            yes_token = m.yes_token
            if yes_token is None:
                return []
            book = m.get_orderbook(yes_token.token_id)
            if book is None or book.best_ask is None:
                return []
            market_asks.append((m, book.best_ask, book.best_ask_size))

        # Check if sum of asks < 1.00
        total_ask = sum(ask for _, ask, _ in market_asks)
        if total_ask >= 1.0:
            return []

        # Size limited by smallest side
        executable_shares = min(size for _, _, size in market_asks)
        executable_shares = min(executable_shares, self._max_trade_size)
        if executable_shares <= 0:
            return []

        # Walk books for VWAP
        vwaps: list[tuple[Market, float, float]] = []
        for m, _, _ in market_asks:
            yes_token = m.yes_token
            book = m.get_orderbook(yes_token.token_id)
            vwap, fillable = book.simulate_buy(executable_shares)
            vwaps.append((m, vwap, fillable))

        actual_shares = min(f for _, _, f in vwaps)
        if actual_shares <= 0:
            return []

        actual_total_ask = sum(v for _, v, _ in vwaps)
        if actual_total_ask >= 1.0:
            return []

        actual_profit_per_share = 1.0 - actual_total_ask
        total_profit = actual_profit_per_share * actual_shares
        total_cost = actual_total_ask * actual_shares

        if total_profit < self._min_profit:
            return []
        if total_cost < self._min_liquidity:
            return []

        # Build trades - BUY YES on every outcome
        trades = []
        primary_condition_id = markets[0].condition_id
        for m, vwap, _ in vwaps:
            yes_token = m.yes_token
            book = m.get_orderbook(yes_token.token_id)
            trades.append(PlannedTrade(
                token_id=yes_token.token_id,
                condition_id=m.condition_id,
                side=Side.BUY,
                size=actual_shares,
                limit_price=book.best_ask,
                expected_fill_price=vwap,
            ))

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.NEGRISK_REBALANCE,
            condition_id=primary_condition_id,
            trades=trades,
            expected_profit=total_profit,
            expected_cost=total_cost,
            liquidity_available=total_cost,
        )

        logger.info(
            "NegRisk arb detected: %d outcomes | sum_ask=%.4f | "
            "profit=$%.2f (%.1f%%) | shares=%.1f",
            len(markets),
            actual_total_ask,
            total_profit,
            opportunity.profit_pct,
            actual_shares,
        )

        return [opportunity]
