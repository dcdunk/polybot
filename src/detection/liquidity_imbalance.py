"""Liquidity Imbalance / Order Flow Toxicity detector.

Monitors buy vs sell volume in a sliding time window to detect
when informed traders are aggressively hitting one side of a market.
A strong imbalance (e.g. 80% buys) suggests the price hasn't fully
adjusted yet, creating a short-lived directional opportunity.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import (
    ArbitrageOpportunity,
    Market,
    OrderBook,
    PlannedTrade,
)
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OrderFlowTracker — tracks buy/sell volume in a time-based sliding window
# ---------------------------------------------------------------------------


@dataclass
class FlowRecord:
    """A single trade record for order flow analysis."""

    token_id: str
    side: Side
    size: float
    timestamp: float  # time.monotonic()


class OrderFlowTracker:
    """Tracks per-token buy/sell volume in a sliding time window.

    Unlike PriceTracker (count-based window), this uses a time-based
    window so we measure flow over a fixed calendar period.
    """

    def __init__(self, window_seconds: float = 120.0) -> None:
        self._window = window_seconds
        self._trades: dict[str, deque[FlowRecord]] = {}

    def record_trade(
        self, token_id: str, side: Side, size: float,
    ) -> None:
        """Record a trade and prune expired entries."""
        now = time.monotonic()
        if token_id not in self._trades:
            self._trades[token_id] = deque()

        self._trades[token_id].append(
            FlowRecord(token_id=token_id, side=side, size=size, timestamp=now),
        )
        self._prune(token_id, now)

    def get_imbalance(
        self, token_id: str,
    ) -> Optional[tuple[float, float, int]]:
        """Get the current order flow imbalance for a token.

        Returns:
            (buy_ratio, total_volume, trade_count) or None if no data.

            buy_ratio: fraction of volume that is buys (0.0 to 1.0)
                - > 0.75 → bullish imbalance (buy pressure)
                - < 0.25 → bearish imbalance (sell pressure)
            total_volume: sum of all trade sizes in shares
            trade_count: number of trades in window
        """
        if token_id not in self._trades:
            return None

        self._prune(token_id, time.monotonic())
        trades = self._trades[token_id]

        if not trades:
            return None

        buy_volume = 0.0
        sell_volume = 0.0
        for record in trades:
            if record.side == Side.BUY:
                buy_volume += record.size
            else:
                sell_volume += record.size

        total = buy_volume + sell_volume
        if total <= 0:
            return None

        return (buy_volume / total, total, len(trades))

    def get_trade_count(self, token_id: str) -> int:
        """Number of trades in current window for a token."""
        if token_id not in self._trades:
            return 0
        self._prune(token_id, time.monotonic())
        return len(self._trades[token_id])

    @property
    def tracked_tokens(self) -> list[str]:
        """List all tokens being tracked."""
        return list(self._trades.keys())

    def _prune(self, token_id: str, now: float) -> None:
        """Remove trades older than the window."""
        trades = self._trades.get(token_id)
        if not trades:
            return
        cutoff = now - self._window
        while trades and trades[0].timestamp < cutoff:
            trades.popleft()


# ---------------------------------------------------------------------------
# LiquidityImbalanceDetector
# ---------------------------------------------------------------------------


class LiquidityImbalanceDetector(BaseDetector):
    """Detects toxic order flow by measuring buy/sell volume imbalance.

    Subscribes to WebSocket trade events, tracks buy vs sell volume
    in a sliding window, and generates directional signals when the
    imbalance exceeds a configurable threshold.
    """

    def __init__(
        self,
        window_seconds: float = 120.0,
        threshold: float = 0.75,
        min_volume: float = 500.0,
        order_size: float = 50.0,
    ) -> None:
        self._threshold = threshold
        self._min_volume = min_volume
        self._order_size = order_size
        self._tracker = OrderFlowTracker(window_seconds=window_seconds)
        self._event_bus: Optional[EventBus] = None
        self._last_signal: dict[str, float] = {}
        self._signal_cooldown = 60.0  # seconds

    @property
    def name(self) -> str:
        return "LiquidityImbalance"

    @property
    def is_stateful(self) -> bool:
        return True

    @property
    def is_multi_market(self) -> bool:
        return False

    async def initialize(self, **kwargs: Any) -> None:
        """Subscribe to trade events from the EventBus."""
        event_bus: Optional[EventBus] = kwargs.get("event_bus")
        if event_bus is None:
            raise ValueError(
                "LiquidityImbalanceDetector requires event_bus for initialization"
            )
        self._event_bus = event_bus
        event_bus.subscribe("trade", self._on_trade)

    async def _on_trade(self, data: Any) -> None:
        """Handle a trade event from the WebSocket.

        WebSocket last_trade_price messages contain:
            {"asset_id": "...", "side": "BUY", "size": "100.5",
             "price": "0.55", "event_type": "last_trade_price", ...}
        """
        asset_id = data.get("asset_id", "")
        side_str = str(data.get("side", "")).upper()
        size_str = data.get("size", "")

        if not asset_id or side_str not in ("BUY", "SELL") or not size_str:
            return

        try:
            size = float(size_str)
            if size <= 0:
                return
        except (ValueError, TypeError):
            return

        side = Side.BUY if side_str == "BUY" else Side.SELL
        self._tracker.record_trade(asset_id, side, size)

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check each token in the market for order flow imbalance."""
        for token in market.tokens:
            opp = self._check_imbalance(token.token_id, market)
            if opp is not None:
                return opp
        return None

    def _check_imbalance(
        self, token_id: str, market: Market,
    ) -> Optional[ArbitrageOpportunity]:
        """Check a single token for order flow imbalance signal."""
        result = self._tracker.get_imbalance(token_id)
        if result is None:
            return None

        buy_ratio, total_volume, trade_count = result

        # Check minimum volume
        if total_volume < self._min_volume:
            return None

        # Determine signal direction
        if buy_ratio >= self._threshold:
            side = Side.BUY
        elif buy_ratio <= (1.0 - self._threshold):
            side = Side.SELL
        else:
            return None  # No significant imbalance

        # Cooldown check
        now = time.monotonic()
        last = self._last_signal.get(token_id, 0.0)
        if now - last < self._signal_cooldown:
            return None

        # Get order book and simulate fill
        book = market.orderbooks.get(token_id)
        if book is None:
            return None

        if side == Side.BUY:
            if not book.asks:
                return None
            vwap, fillable = book.simulate_buy(self._order_size)
        else:
            if not book.bids:
                return None
            vwap, fillable = book.simulate_sell(self._order_size)

        if fillable <= 0:
            return None

        fill_size = min(self._order_size, fillable)
        fill_cost = vwap * fill_size

        # Profit estimation based on imbalance strength
        # imbalance_strength: 0→1 scale, higher = more extreme imbalance
        imbalance_strength = abs(buy_ratio - 0.5) * 2.0
        expected_profit = fill_cost * 0.02 * imbalance_strength

        if expected_profit <= 0:
            return None

        # Record cooldown
        self._last_signal[token_id] = now

        logger.info(
            "LiquidityImbalance: %s buy_ratio=%.2f, volume=%.0f, "
            "trades=%d, signal=%s, strength=%.2f",
            token_id[:10] + "...",
            buy_ratio,
            total_volume,
            trade_count,
            side.value,
            imbalance_strength,
        )

        trade = PlannedTrade(
            token_id=token_id,
            condition_id=market.condition_id,
            side=side,
            size=fill_size,
            limit_price=vwap,
            expected_fill_price=vwap,
        )

        return ArbitrageOpportunity(
            type=ArbitrageType.LIQUIDITY_IMBALANCE,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=expected_profit,
            expected_cost=fill_cost,
            liquidity_available=fillable,
        )
