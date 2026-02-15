from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Optional

from src.core.enums import ArbitrageType, Side
from src.core.models import (
    ArbitrageOpportunity,
    Market,
    PlannedTrade,
    WalletTrade,
)
from src.data.market_store import MarketStore
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


class CopyTradeDetector(BaseDetector):
    """Detects copy-trading opportunities from tracked wallet signals.

    Subscribes to "wallet_trade" events from WalletTracker. When a
    tracked wallet trades, generates a copy trade signal at a
    configurable fraction of their size.

    Like MomentumDetector, this is stateful: signals accumulate between
    detection scans and are consumed (popped) when detect() runs.
    """

    def __init__(
        self,
        size_pct: float = 0.5,
        min_trade_size: float = 50.0,
        cooldown: float = 300.0,
    ) -> None:
        self._size_pct = size_pct
        self._min_trade_size = min_trade_size
        self._cooldown = cooldown
        self._market_store: Optional[MarketStore] = None

        # Queue of pending signals from wallet_trade events
        self._pending_signals: deque[WalletTrade] = deque(maxlen=200)

        # Cooldown tracking: "wallet:condition_id" -> last signal time
        self._last_signal: dict[str, float] = {}

    @property
    def name(self) -> str:
        return "CopyTrade"

    @property
    def is_stateful(self) -> bool:
        return True

    async def initialize(self, **kwargs: Any) -> None:
        """Subscribe to wallet_trade events and get market_store reference."""
        from src.core.events import EventBus

        event_bus: Optional[EventBus] = kwargs.get("event_bus")
        market_store: Optional[MarketStore] = kwargs.get("market_store")

        if event_bus is None:
            raise ValueError("CopyTradeDetector requires event_bus for initialization")
        if market_store is None:
            raise ValueError("CopyTradeDetector requires market_store for initialization")

        self._market_store = market_store
        event_bus.subscribe("wallet_trade", self._on_wallet_trade)
        logger.info("CopyTradeDetector initialized, subscribed to wallet_trade events")

    async def _on_wallet_trade(self, data: Any) -> None:
        """Handle a wallet_trade event from WalletTracker."""
        if not isinstance(data, WalletTrade):
            return
        self._pending_signals.append(data)
        logger.debug(
            "Queued copy signal: %s %s from %s",
            data.side.value,
            data.token_id[:10],
            data.wallet_address[:10],
        )

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check pending signals for this market and return a copy opportunity.

        Called once per market per scan cycle. Drains signals matching
        this market's token IDs from the pending queue.
        """
        if not self._pending_signals:
            return None

        # Collect signals matching this market's tokens
        market_token_ids = {t.token_id for t in market.tokens}
        matching: list[WalletTrade] = []
        remaining: deque[WalletTrade] = deque()

        for signal in self._pending_signals:
            if signal.token_id in market_token_ids:
                matching.append(signal)
            else:
                remaining.append(signal)

        self._pending_signals = remaining

        if not matching:
            return None

        # Use the most recent signal
        signal = matching[-1]

        # Cooldown check
        cooldown_key = f"{signal.wallet_address}:{market.condition_id}"
        now = time.monotonic()
        last = self._last_signal.get(cooldown_key, 0.0)
        if now - last < self._cooldown:
            logger.debug(
                "Copy trade cooldown active for %s (%.0fs remaining)",
                cooldown_key[:30],
                self._cooldown - (now - last),
            )
            return None

        # Calculate copy size
        copy_size = signal.size * self._size_pct
        if copy_size < self._min_trade_size:
            copy_size = self._min_trade_size

        # Verify order book exists and simulate fill
        book = market.get_orderbook(signal.token_id)
        if book is None:
            return None

        side = signal.side
        if side == Side.BUY:
            if book.best_ask is None:
                return None
            vwap, fillable = book.simulate_buy(copy_size)
            if fillable <= 0:
                return None
            limit_price = book.best_ask
            actual_size = min(fillable, copy_size)
            total_cost = vwap * actual_size
        else:
            if book.best_bid is None:
                return None
            vwap, fillable = book.simulate_sell(copy_size)
            if fillable <= 0:
                return None
            limit_price = book.best_bid
            actual_size = min(fillable, copy_size)
            total_cost = vwap * actual_size

        # Conservative 3% edge estimate from whale's alpha
        expected_profit = total_cost * 0.03
        if expected_profit <= 0:
            return None

        trade = PlannedTrade(
            token_id=signal.token_id,
            condition_id=market.condition_id,
            side=side,
            size=actual_size,
            limit_price=limit_price,
            expected_fill_price=vwap,
        )

        opportunity = ArbitrageOpportunity(
            type=ArbitrageType.COPY_TRADE,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=expected_profit,
            expected_cost=total_cost if side == Side.BUY else 0.0,
            liquidity_available=total_cost,
        )

        # Record cooldown
        self._last_signal[cooldown_key] = now

        logger.info(
            "Copy trade signal: %s | whale=%s | %s %.0f@%.4f | "
            "copy_size=%.0f | expected_profit=$%.2f",
            market.question[:50],
            signal.wallet_address[:10] + "...",
            side.value,
            signal.size,
            signal.price,
            actual_size,
            expected_profit,
        )

        return opportunity
