from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from src.core.models import OrderBook, OrderBookLevel

logger = logging.getLogger(__name__)


class LocalOrderBook:
    """Maintains a local mirror of the order book for a token.

    Supports two update modes:
    1. Full snapshot (from REST API or WebSocket 'book' message)
    2. Incremental delta (from WebSocket 'price_change' message)

    Thread safety: This class is not thread-safe. In the async bot,
    all updates come from the single WebSocket reader task, so
    concurrent access is not an issue.
    """

    def __init__(self, token_id: str) -> None:
        self.token_id = token_id
        self._book = OrderBook(token_id=token_id)

    @property
    def book(self) -> OrderBook:
        return self._book

    def apply_snapshot(self, data: dict[str, Any]) -> None:
        """Replace entire book from a snapshot.

        Expected format (from CLOB API /book or WebSocket 'book' message):
        {
            "bids": [{"price": "0.50", "size": "100"}, ...],
            "asks": [{"price": "0.55", "size": "200"}, ...],
            "hash": "abc123",
            "asset_id": "token_id",
            "timestamp": 1234567890
        }
        """
        bids = [
            OrderBookLevel(price=float(b["price"]), size=float(b["size"]))
            for b in data.get("bids", [])
        ]
        asks = [
            OrderBookLevel(price=float(a["price"]), size=float(a["size"]))
            for a in data.get("asks", [])
        ]

        bids.sort(key=lambda x: x.price, reverse=True)
        asks.sort(key=lambda x: x.price)

        self._book = OrderBook(
            token_id=self.token_id,
            bids=bids,
            asks=asks,
            timestamp=datetime.now(timezone.utc),
            book_hash=str(data.get("hash", "")),
        )

    def apply_delta(self, changes: list[dict[str, Any]], side: str) -> None:
        """Apply incremental price/size changes from WebSocket 'price_change'.

        Each change has format: {"price": "0.50", "size": "150"}
        If size is "0", the level is removed.

        Args:
            changes: List of price level changes.
            side: "buy" (bids) or "sell" (asks).
        """
        if side == "buy":
            levels = {level.price: level for level in self._book.bids}
        else:
            levels = {level.price: level for level in self._book.asks}

        for change in changes:
            price = float(change["price"])
            size = float(change["size"])
            if size == 0:
                levels.pop(price, None)
            else:
                levels[price] = OrderBookLevel(price=price, size=size)

        sorted_levels = sorted(levels.values(), key=lambda x: x.price)

        if side == "buy":
            sorted_levels.reverse()
            self._book.bids = sorted_levels
        else:
            self._book.asks = sorted_levels

        self._book.timestamp = datetime.now(timezone.utc)

    def get_cost_to_buy(self, size: float) -> tuple[float, float]:
        """Calculate cost to buy `size` shares by walking the ask side.

        Returns:
            (total_cost, fillable_size)
        """
        total_cost = 0.0
        filled = 0.0
        for level in self._book.asks:
            available = min(level.size, size - filled)
            total_cost += available * level.price
            filled += available
            if filled >= size:
                break
        return total_cost, filled

    def get_revenue_from_sell(self, size: float) -> tuple[float, float]:
        """Calculate revenue from selling `size` shares by walking the bid side.

        Returns:
            (total_revenue, fillable_size)
        """
        total_revenue = 0.0
        filled = 0.0
        for level in self._book.bids:
            available = min(level.size, size - filled)
            total_revenue += available * level.price
            filled += available
            if filled >= size:
                break
        return total_revenue, filled
