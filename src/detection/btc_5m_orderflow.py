from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import ArbitrageOpportunity, Market, PlannedTrade, Token
from src.detection.base import BaseDetector

logger = logging.getLogger(__name__)


@dataclass
class TradePrint:
    """One observed trade print for short-horizon return estimation."""

    price: float
    ts: float


class TradeTape:
    """Per-token bounded trade tape."""

    def __init__(self, window_size: int) -> None:
        self._window_size = window_size
        self._prints: dict[str, deque[TradePrint]] = {}

    def record(self, token_id: str, price: float) -> None:
        if token_id not in self._prints:
            self._prints[token_id] = deque(maxlen=self._window_size)
        self._prints[token_id].append(TradePrint(price=price, ts=time.monotonic()))

    def trade_count(self, token_id: str) -> int:
        prints = self._prints.get(token_id)
        return len(prints) if prints else 0

    def short_return(self, token_id: str) -> Optional[float]:
        prints = self._prints.get(token_id)
        if not prints or len(prints) < 2:
            return None
        return prints[-1].price - prints[0].price


class BTC5MOrderflowDetector(BaseDetector):
    """Directional BTC 5M strategy using microprice + imbalance + short return."""

    def __init__(
        self,
        order_size: float = 50.0,
        max_live_order_size: float | None = None,
        min_trades: int = 6,
        trade_window_size: int = 20,
        entry_delay_seconds: float = 20.0,
        no_entry_before_close_seconds: float = 45.0,
        edge_threshold: float = 0.015,
        edge_cap: float = 0.05,
        weight_microprice: float = 0.50,
        weight_imbalance: float = 0.35,
        weight_return: float = 0.15,
    ) -> None:
        self._order_size = order_size
        self._max_live_order_size = max_live_order_size
        self._min_trades = min_trades
        self._entry_delay_seconds = entry_delay_seconds
        self._no_entry_before_close_seconds = no_entry_before_close_seconds
        self._edge_threshold = edge_threshold
        self._edge_cap = edge_cap
        self._w_micro = weight_microprice
        self._w_imb = weight_imbalance
        self._w_ret = weight_return
        self._tape = TradeTape(window_size=trade_window_size)

        # condition_id -> end timestamp, used to enforce one entry per 5M condition
        self._entered_conditions: dict[str, datetime] = {}
        self._event_bus: Optional[EventBus] = None

    @property
    def name(self) -> str:
        return "BTC5MOrderflow"

    @property
    def is_stateful(self) -> bool:
        return True

    async def initialize(self, **kwargs: Any) -> None:
        event_bus: Optional[EventBus] = kwargs.get("event_bus")
        if event_bus is None:
            raise ValueError("BTC5MOrderflowDetector requires event_bus for initialization")
        self._event_bus = event_bus
        event_bus.subscribe("trade", self._on_trade)
        logger.info("BTC5MOrderflowDetector initialized, subscribed to trade events")

    async def _on_trade(self, data: Any) -> None:
        asset_id = data.get("asset_id", "")
        price_raw = data.get("price", "")
        if not asset_id or price_raw in ("", None):
            return
        try:
            price = float(price_raw)
        except (ValueError, TypeError):
            return
        self._tape.record(asset_id, price)

    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        if not (market.event_slug or "").startswith("btc-updown-5m-"):
            return None

        now = datetime.now(timezone.utc)
        self._prune_entered(now)

        if market.condition_id in self._entered_conditions:
            return None
        if market.end_date is None:
            return None

        start = market.event_start_time or market.start_date
        if start is None:
            return None

        # Entry gate: avoid immediate open noise and final seconds before close.
        if now < start + self._seconds(self._entry_delay_seconds):
            return None
        if now >= market.end_date - self._seconds(self._no_entry_before_close_seconds):
            return None
        if now >= market.end_date:
            return None

        up_token, down_token = self._get_up_down_tokens(market)
        if up_token is None or down_token is None:
            return None

        up_book = market.get_orderbook(up_token.token_id)
        down_book = market.get_orderbook(down_token.token_id)
        if up_book is None or down_book is None:
            return None

        if up_book.best_bid is None or up_book.best_ask is None:
            return None
        if up_book.best_bid_size <= 0 or up_book.best_ask_size <= 0:
            return None

        trade_count = self._tape.trade_count(up_token.token_id)
        if trade_count < self._min_trades:
            return None
        short_ret = self._tape.short_return(up_token.token_id)
        if short_ret is None:
            return None

        imbalance = up_book.best_bid_size / (up_book.best_bid_size + up_book.best_ask_size)
        microprice = (
            up_book.best_ask * up_book.best_bid_size
            + up_book.best_bid * up_book.best_ask_size
        ) / (up_book.best_bid_size + up_book.best_ask_size)

        edge = (
            self._w_micro * (microprice - 0.5)
            + self._w_imb * (imbalance - 0.5)
            + self._w_ret * short_ret
        )
        if abs(edge) < self._edge_threshold:
            return None

        target_token_id = up_token.token_id if edge > 0 else down_token.token_id
        target_book = up_book if edge > 0 else down_book
        if target_book.best_ask is None:
            return None

        requested_size = self._order_size
        if self._max_live_order_size is not None:
            requested_size = min(requested_size, self._max_live_order_size)

        vwap, fillable = target_book.simulate_buy(requested_size)
        if fillable <= 0:
            return None

        fill_size = min(fillable, requested_size)
        fill_cost = vwap * fill_size
        edge_used = min(abs(edge), self._edge_cap)
        expected_profit = fill_cost * edge_used
        if expected_profit <= 0:
            return None

        self._entered_conditions[market.condition_id] = market.end_date

        logger.info(
            "BTC5M signal: %s | edge=%.5f | micro=%.4f | imb=%.4f | ret=%.5f | "
            "side=BUY %s | size=%.1f | ttc=%.1fs",
            market.event_slug,
            edge,
            microprice,
            imbalance,
            short_ret,
            "Up" if edge > 0 else "Down",
            fill_size,
            (market.end_date - now).total_seconds(),
        )

        trade = PlannedTrade(
            token_id=target_token_id,
            condition_id=market.condition_id,
            side=Side.BUY,
            size=fill_size,
            limit_price=target_book.best_ask,
            expected_fill_price=vwap,
        )
        return ArbitrageOpportunity(
            type=ArbitrageType.BTC_5M_ORDERFLOW,
            condition_id=market.condition_id,
            trades=[trade],
            expected_profit=expected_profit,
            expected_cost=fill_cost,
            liquidity_available=fillable,
        )

    @staticmethod
    def _get_up_down_tokens(market: Market) -> tuple[Token | None, Token | None]:
        up: Token | None = None
        down: Token | None = None
        for token in market.tokens:
            outcome = token.outcome.lower()
            if outcome == "up":
                up = token
            elif outcome == "down":
                down = token
        return up, down

    @staticmethod
    def _seconds(value: float):
        from datetime import timedelta

        return timedelta(seconds=value)

    def _prune_entered(self, now: datetime) -> None:
        stale = [
            cid for cid, end_at in self._entered_conditions.items()
            if now >= end_at + self._seconds(120.0)
        ]
        for cid in stale:
            self._entered_conditions.pop(cid, None)
