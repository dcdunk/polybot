from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Optional

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


@dataclass
class TradeRecord:
    """A single observed trade for price history tracking."""

    token_id: str
    price: float
    timestamp: float  # monotonic time


class PriceTracker:
    """Tracks recent trade prices for tokens using bounded deques."""

    def __init__(self, window_size: int = 30) -> None:
        self._window_size = window_size
        self._trades: dict[str, deque[TradeRecord]] = {}

    def record_trade(self, token_id: str, price: float) -> None:
        if token_id not in self._trades:
            self._trades[token_id] = deque(maxlen=self._window_size)
        self._trades[token_id].append(
            TradeRecord(token_id=token_id, price=price, timestamp=time.monotonic())
        )

    def get_price_change(self, token_id: str) -> Optional[float]:
        """Return price change from oldest to newest in window."""
        trades = self._trades.get(token_id)
        if not trades or len(trades) < 2:
            return None
        return trades[-1].price - trades[0].price

    def get_trade_count(self, token_id: str) -> int:
        trades = self._trades.get(token_id)
        return len(trades) if trades else 0

    def get_latest_price(self, token_id: str) -> Optional[float]:
        trades = self._trades.get(token_id)
        if not trades:
            return None
        return trades[-1].price

    @property
    def tracked_tokens(self) -> list[str]:
        return list(self._trades.keys())


class MomentumDetector(BaseDetector):
    """Detects momentum / trend-following signals.

    Subscribes to WebSocket trade events to build price history.
    When a strong directional move is detected, generates a trade
    in the direction of the trend.

    Signals:
    - Price change over window exceeds threshold
    - Sufficient trade volume (number of trades in window)
    """

    def __init__(
        self,
        window_size: int = 30,
        price_change_threshold: float = 0.05,
        order_size: float = 50.0,
        min_volume: int = 10,
    ) -> None:
        self._window_size = window_size
        self._price_change_threshold = price_change_threshold
        self._order_size = order_size
        self._min_volume = min_volume
        self._tracker = PriceTracker(window_size=window_size)
        self._event_bus: Optional[EventBus] = None
        # Cooldown: prevent re-entering same signal
        self._last_signal: dict[str, float] = {}
        self._signal_cooldown = 30.0  # seconds

    @property
    def name(self) -> str:
        return "Momentum"

    @property
    def is_stateful(self) -> bool:
        return True

    @property
    def tracker(self) -> PriceTracker:
        """Expose tracker for testing."""
        return self._tracker

    async def initialize(self, **kwargs: Any) -> None:
        """Subscribe to trade events from the EventBus."""
        event_bus: Optional[EventBus] = kwargs.get("event_bus")
        if event_bus is None:
            raise ValueError("MomentumDetector requires event_bus for initialization")
        self._event_bus = event_bus
        event_bus.subscribe("trade", self._on_trade)
        logger.info("MomentumDetector initialized, subscribed to trade events")

    async def _on_trade(self, data: Any) -> None:
        """Handle a trade event from the WebSocket."""
        asset_id = data.get("asset_id", "")
        price_str = data.get("price", "")
        if asset_id and price_str:
            try:
                price = float(price_str)
                self._tracker.record_trade(asset_id, price)
            except (ValueError, TypeError):
                pass

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check if any token in this market has a momentum signal."""
        yes_token = market.yes_token
        if yes_token is not None:
            signal = self._check_signal(market, yes_token.token_id)
            if signal is not None:
                return signal

        no_token = market.no_token
        if no_token is not None:
            signal = self._check_signal(market, no_token.token_id)
            if signal is not None:
                return signal

        return None

    def _check_signal(
        self, market: Market, token_id: str
    ) -> Optional[ArbitrageOpportunity]:
        """Check a specific token for a momentum signal."""
        trade_count = self._tracker.get_trade_count(token_id)
        if trade_count < self._min_volume:
            return None

        price_change = self._tracker.get_price_change(token_id)
        if price_change is None:
            return None

        abs_change = abs(price_change)
        if abs_change < self._price_change_threshold:
            return None

        # Cooldown check
        now = time.monotonic()
        last = self._last_signal.get(token_id, 0.0)
        if now - last < self._signal_cooldown:
            return None

        # Determine direction
        if price_change > 0:
            side = Side.BUY
        else:
            side = Side.SELL

        book = market.get_orderbook(token_id)
        if book is None:
            return None

        if side == Side.BUY:
            if book.best_ask is None:
                return None
            vwap, fillable = book.simulate_buy(self._order_size)
            if fillable <= 0:
                return None
            limit_price = book.best_ask
            total_cost = vwap * fillable
        else:
            if book.best_bid is None:
                return None
            vwap, fillable = book.simulate_sell(self._order_size)
            if fillable <= 0:
                return None
            limit_price = book.best_bid
            total_cost = vwap * fillable

        actual_size = min(fillable, self._order_size)
        # Conservative: expect trend to continue by 50% of observed change
        expected_profit = abs_change * 0.5 * actual_size

        if expected_profit <= 0:
            return None

        trade = PlannedTrade(
            token_id=token_id,
            condition_id=market.condition_id,
            side=side,
            size=actual_size,
            limit_price=limit_price,
            expected_fill_price=vwap,
        )

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.MOMENTUM,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=expected_profit,
            expected_cost=total_cost if side == Side.BUY else 0.0,
            liquidity_available=total_cost,
        )

        # Record signal to prevent re-triggering
        self._last_signal[token_id] = now

        logger.info(
            "Momentum signal: %s | token=%s | side=%s | "
            "price_change=%.4f | expected_profit=$%.2f | size=%.1f",
            market.question[:60],
            token_id,
            side.value,
            price_change,
            expected_profit,
            actual_size,
        )

        return opportunity
