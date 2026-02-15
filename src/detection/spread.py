from __future__ import annotations

import logging
from typing import Optional

from src.core.enums import ArbitrageType, Side
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


class SpreadDetector(BaseDetector):
    """Detects market making opportunities based on bid-ask spread.

    For each token, if the spread exceeds a threshold, places limit orders
    inside the spread to capture a portion of it.

    Strategy: buy at (midpoint - edge) and sell at (midpoint + edge),
    where edge = spread * 0.25. This places orders inside the spread,
    improving on best bid/ask while capturing ~50% of the spread.

    In paper mode, assumes both sides fill at the limit prices.
    """

    def __init__(
        self,
        min_spread: float = 0.03,
        order_size: float = 50.0,
        max_position: float = 100.0,
    ) -> None:
        self._min_spread = min_spread
        self._order_size = order_size
        self._max_position = max_position
        # Virtual position tracking: token_id -> net shares held
        self._positions: dict[str, float] = {}

    @property
    def name(self) -> str:
        return "SpreadCapture"

    @property
    def is_stateful(self) -> bool:
        return True

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check if any token in this market has a tradeable spread."""
        yes_token = market.yes_token
        if yes_token is None:
            return None

        book = market.get_orderbook(yes_token.token_id)
        if book is None:
            return None

        spread = book.spread
        if spread is None or spread < self._min_spread:
            return None

        best_bid = book.best_bid
        best_ask = book.best_ask
        midpoint = book.midpoint
        if best_bid is None or best_ask is None or midpoint is None:
            return None

        # Check position limits
        current_pos = abs(self._positions.get(yes_token.token_id, 0.0))
        if current_pos >= self._max_position:
            return None

        # Check depth on both sides
        bid_size = book.best_bid_size
        ask_size = book.best_ask_size
        trade_size = min(self._order_size, bid_size, ask_size)
        if trade_size <= 0:
            return None

        # Place orders inside the spread:
        # Buy at midpoint - edge, sell at midpoint + edge
        # Edge = 25% of spread, so we capture 50% of the spread
        edge = spread * 0.25
        buy_price = midpoint - edge
        sell_price = midpoint + edge

        # Ensure prices stay within best bid/ask
        buy_price = max(buy_price, best_bid + 0.001)
        sell_price = min(sell_price, best_ask - 0.001)

        # Profit per share is the distance between our buy and sell
        profit_per_share = sell_price - buy_price
        if profit_per_share <= 0:
            return None

        total_profit = profit_per_share * trade_size
        total_cost = buy_price * trade_size

        trades = [
            PlannedTrade(
                token_id=yes_token.token_id,
                condition_id=market.condition_id,
                side=Side.BUY,
                size=trade_size,
                limit_price=buy_price,
                expected_fill_price=buy_price,
            ),
            PlannedTrade(
                token_id=yes_token.token_id,
                condition_id=market.condition_id,
                side=Side.SELL,
                size=trade_size,
                limit_price=sell_price,
                expected_fill_price=sell_price,
            ),
        ]

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.MARKET_MAKING,
            condition_id=market.condition_id,
            trades=trades,
            expected_profit=total_profit,
            expected_cost=total_cost,
            liquidity_available=min(total_cost, sell_price * trade_size),
        )

        logger.info(
            "Spread opportunity: %s | bid=%.4f ask=%.4f spread=%.4f | "
            "buy@%.4f sell@%.4f | profit=$%.2f | size=%.1f",
            market.question[:60],
            best_bid,
            best_ask,
            spread,
            buy_price,
            sell_price,
            total_profit,
            trade_size,
        )

        return opportunity

    def record_fill(self, token_id: str, side: Side, size: float) -> None:
        """Update virtual position after a fill."""
        current = self._positions.get(token_id, 0.0)
        if side == Side.BUY:
            self._positions[token_id] = current + size
        else:
            self._positions[token_id] = current - size
