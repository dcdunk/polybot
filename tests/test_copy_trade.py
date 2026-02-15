"""Tests for the CopyTradeDetector."""

from __future__ import annotations

import time
from typing import Optional

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import (
    ArbitrageOpportunity,
    Market,
    OrderBook,
    OrderBookLevel,
    Token,
    WalletTrade,
)
from src.data.market_store import MarketStore
from src.detection.copy_trade import CopyTradeDetector


def _make_market(
    condition_id: str = "cond_1",
    token_yes: str = "t_yes",
    token_no: str = "t_no",
    bids: list[tuple[float, float]] | None = None,
    asks: list[tuple[float, float]] | None = None,
) -> Market:
    """Helper to create a market with an orderbook."""
    yes_token = Token(token_id=token_yes, outcome="Yes", condition_id=condition_id)
    no_token = Token(token_id=token_no, outcome="No", condition_id=condition_id)
    bid_levels = [OrderBookLevel(price=p, size=s) for p, s in (bids or [(0.45, 200)])]
    ask_levels = [OrderBookLevel(price=p, size=s) for p, s in (asks or [(0.55, 200)])]
    bid_levels.sort(key=lambda x: x.price, reverse=True)
    ask_levels.sort(key=lambda x: x.price)
    book = OrderBook(token_id=token_yes, bids=bid_levels, asks=ask_levels)
    return Market(
        condition_id=condition_id,
        question="Copy trade test market",
        tokens=[yes_token, no_token],
        orderbooks={token_yes: book},
    )


def _make_wallet_trade(
    *,
    wallet: str = "0xwhale123",
    token_id: str = "t_yes",
    condition_id: str = "cond_1",
    side: Side = Side.BUY,
    size: float = 200.0,
    price: float = 0.55,
) -> WalletTrade:
    return WalletTrade(
        wallet_address=wallet,
        token_id=token_id,
        condition_id=condition_id,
        side=side,
        size=size,
        price=price,
        timestamp=1700000000,
        trade_id="0xtx_test",
        market_question="Test question",
    )


class TestCopyTradeDetector:
    """Test the CopyTradeDetector."""

    def test_is_stateful(self):
        detector = CopyTradeDetector()
        assert detector.is_stateful is True
        assert detector.is_multi_market is False
        assert detector.name == "CopyTrade"

    @pytest.mark.asyncio
    async def test_initialize_requires_event_bus(self):
        detector = CopyTradeDetector()
        with pytest.raises(ValueError, match="event_bus"):
            await detector.initialize(market_store=MarketStore(EventBus()))

    @pytest.mark.asyncio
    async def test_initialize_requires_market_store(self):
        detector = CopyTradeDetector()
        with pytest.raises(ValueError, match="market_store"):
            await detector.initialize(event_bus=EventBus())

    @pytest.mark.asyncio
    async def test_initialize_subscribes_to_events(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector()

        await detector.initialize(event_bus=event_bus, market_store=market_store)

        # Publish a wallet trade event — should be queued
        trade = _make_wallet_trade()
        await event_bus.publish("wallet_trade", trade)

        assert len(detector._pending_signals) == 1

    def test_no_signal_returns_none(self):
        detector = CopyTradeDetector()
        market = _make_market()
        opp = detector.detect(market)
        assert opp is None

    @pytest.mark.asyncio
    async def test_buy_signal_generates_buy_opportunity(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(size_pct=0.5, min_trade_size=50.0)
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        # Queue a BUY signal
        trade = _make_wallet_trade(side=Side.BUY, size=200.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(
            asks=[(0.55, 500)],
            bids=[(0.45, 500)],
        )
        opp = detector.detect(market)

        assert opp is not None
        assert opp.type == ArbitrageType.COPY_TRADE
        assert len(opp.trades) == 1
        assert opp.trades[0].side == Side.BUY
        # copy_size = 200 * 0.5 = 100
        assert opp.trades[0].size == pytest.approx(100.0)
        assert opp.expected_profit > 0

    @pytest.mark.asyncio
    async def test_sell_signal_generates_sell_opportunity(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(size_pct=0.5, min_trade_size=50.0)
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        trade = _make_wallet_trade(side=Side.SELL, size=200.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(
            asks=[(0.55, 500)],
            bids=[(0.45, 500)],
        )
        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].side == Side.SELL

    @pytest.mark.asyncio
    async def test_cooldown_prevents_duplicate(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(
            size_pct=0.5, min_trade_size=50.0, cooldown=300.0,
        )
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        trade = _make_wallet_trade(side=Side.BUY, size=200.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        # First detection should succeed
        opp1 = detector.detect(market)
        assert opp1 is not None

        # Queue another signal from same wallet + market
        await event_bus.publish("wallet_trade", trade)

        # Second detection within cooldown should fail
        opp2 = detector.detect(market)
        assert opp2 is None

    @pytest.mark.asyncio
    async def test_cooldown_expired_allows_new_signal(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(
            size_pct=0.5, min_trade_size=50.0, cooldown=0.0,  # no cooldown
        )
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        trade = _make_wallet_trade(side=Side.BUY, size=200.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        opp1 = detector.detect(market)
        assert opp1 is not None

        # Queue another signal — should work with zero cooldown
        await event_bus.publish("wallet_trade", trade)
        opp2 = detector.detect(market)
        assert opp2 is not None

    @pytest.mark.asyncio
    async def test_min_trade_size_floor(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(
            size_pct=0.1, min_trade_size=50.0,
        )
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        # Whale trades 100 shares, 10% = 10, but min is 50
        trade = _make_wallet_trade(side=Side.BUY, size=100.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].size == pytest.approx(50.0)

    @pytest.mark.asyncio
    async def test_size_pct_applied(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(
            size_pct=0.25, min_trade_size=10.0,
        )
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        trade = _make_wallet_trade(side=Side.BUY, size=400.0)
        await event_bus.publish("wallet_trade", trade)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        # 400 * 0.25 = 100
        assert opp.trades[0].size == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_no_orderbook_returns_none(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector()
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        trade = _make_wallet_trade(side=Side.BUY, size=200.0)
        await event_bus.publish("wallet_trade", trade)

        # Market with no orderbook for the signal's token
        market = _make_market(token_yes="t_other")
        # The signal's token_id is "t_yes" which won't match "t_other"
        # but the market has tokens "t_other" and "t_no"
        # The signal won't match this market's token_ids, so it stays queued
        opp = detector.detect(market)
        assert opp is None

        # Signal should still be in the queue for a matching market
        assert len(detector._pending_signals) == 1

    @pytest.mark.asyncio
    async def test_unmatched_signal_stays_in_queue(self):
        event_bus = EventBus()
        market_store = MarketStore(event_bus)
        detector = CopyTradeDetector(size_pct=0.5, min_trade_size=50.0)
        await detector.initialize(event_bus=event_bus, market_store=market_store)

        # Signal for token "t_yes"
        trade = _make_wallet_trade(token_id="t_yes", size=200.0)
        await event_bus.publish("wallet_trade", trade)

        # Scan a different market — signal should not be consumed
        other_market = _make_market(
            condition_id="cond_other",
            token_yes="t_other",
            token_no="t_other_no",
            asks=[(0.55, 500)],
            bids=[(0.45, 500)],
        )
        opp = detector.detect(other_market)
        assert opp is None
        assert len(detector._pending_signals) == 1

        # Now scan the matching market — signal should be consumed
        matching_market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(matching_market)
        assert opp is not None
        assert len(detector._pending_signals) == 0
