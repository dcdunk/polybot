"""Tests for the momentum / signal-based detector."""

from __future__ import annotations

import time

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.detection.momentum import MomentumDetector, PriceTracker


class TestPriceTracker:
    """Test the PriceTracker utility class."""

    def test_record_and_get_price_change(self):
        tracker = PriceTracker(window_size=10)
        tracker.record_trade("t1", 0.40)
        tracker.record_trade("t1", 0.42)
        tracker.record_trade("t1", 0.45)

        change = tracker.get_price_change("t1")
        assert change == pytest.approx(0.05)

    def test_empty_tracker_returns_none(self):
        tracker = PriceTracker()
        assert tracker.get_price_change("t1") is None
        assert tracker.get_latest_price("t1") is None
        assert tracker.get_trade_count("t1") == 0

    def test_single_trade_returns_none(self):
        tracker = PriceTracker()
        tracker.record_trade("t1", 0.50)
        assert tracker.get_price_change("t1") is None

    def test_window_overflow_evicts_oldest(self):
        tracker = PriceTracker(window_size=3)
        tracker.record_trade("t1", 0.40)
        tracker.record_trade("t1", 0.42)
        tracker.record_trade("t1", 0.45)
        tracker.record_trade("t1", 0.50)  # Evicts 0.40

        assert tracker.get_trade_count("t1") == 3
        # Price change should now be from 0.42 to 0.50
        assert tracker.get_price_change("t1") == pytest.approx(0.08)

    def test_get_latest_price(self):
        tracker = PriceTracker()
        tracker.record_trade("t1", 0.40)
        tracker.record_trade("t1", 0.55)
        assert tracker.get_latest_price("t1") == pytest.approx(0.55)

    def test_tracked_tokens(self):
        tracker = PriceTracker()
        tracker.record_trade("t1", 0.40)
        tracker.record_trade("t2", 0.60)
        assert set(tracker.tracked_tokens) == {"t1", "t2"}

    def test_downward_price_change(self):
        tracker = PriceTracker()
        tracker.record_trade("t1", 0.60)
        tracker.record_trade("t1", 0.55)
        tracker.record_trade("t1", 0.50)

        change = tracker.get_price_change("t1")
        assert change == pytest.approx(-0.10)


class TestMomentumDetector:
    """Test the MomentumDetector."""

    def _make_market_with_book(
        self,
        token_id: str = "t_yes",
        bids: list[tuple[float, float]] | None = None,
        asks: list[tuple[float, float]] | None = None,
    ) -> Market:
        """Helper to create a market with a specific orderbook."""
        yes_token = Token(token_id=token_id, outcome="Yes", condition_id="cond_m")
        no_token = Token(token_id="t_no", outcome="No", condition_id="cond_m")
        bid_levels = [OrderBookLevel(price=p, size=s) for p, s in (bids or [(0.45, 100)])]
        ask_levels = [OrderBookLevel(price=p, size=s) for p, s in (asks or [(0.55, 100)])]
        bid_levels.sort(key=lambda x: x.price, reverse=True)
        ask_levels.sort(key=lambda x: x.price)
        book = OrderBook(token_id=token_id, bids=bid_levels, asks=ask_levels)
        return Market(
            condition_id="cond_m",
            question="Momentum test",
            tokens=[yes_token, no_token],
            orderbooks={token_id: book},
        )

    def test_detects_upward_momentum(self):
        """Strong upward price move should generate BUY signal."""
        detector = MomentumDetector(
            window_size=30,
            price_change_threshold=0.05,
            order_size=50.0,
            min_volume=5,
        )
        # Simulate upward trend
        for i in range(10):
            detector._tracker.record_trade("t_yes", 0.40 + i * 0.01)

        market = self._make_market_with_book(
            token_id="t_yes",
            asks=[(0.50, 200)],
            bids=[(0.48, 200)],
        )

        opp = detector.detect(market)
        assert opp is not None
        assert opp.type == ArbitrageType.MOMENTUM
        assert opp.trades[0].side == Side.BUY
        assert opp.expected_profit > 0

    def test_detects_downward_momentum(self):
        """Strong downward price move should generate SELL signal."""
        detector = MomentumDetector(
            window_size=30,
            price_change_threshold=0.05,
            order_size=50.0,
            min_volume=5,
        )
        for i in range(10):
            detector._tracker.record_trade("t_yes", 0.60 - i * 0.01)

        market = self._make_market_with_book(
            token_id="t_yes",
            asks=[(0.55, 200)],
            bids=[(0.50, 200)],
        )

        opp = detector.detect(market)
        assert opp is not None
        assert opp.trades[0].side == Side.SELL

    def test_insufficient_volume_returns_none(self):
        """Too few trades should return None."""
        detector = MomentumDetector(min_volume=10)
        # Only 3 trades
        for i in range(3):
            detector._tracker.record_trade("t_yes", 0.40 + i * 0.05)

        market = self._make_market_with_book()
        opp = detector.detect(market)
        assert opp is None

    def test_price_change_below_threshold(self):
        """Small price change should return None."""
        detector = MomentumDetector(
            price_change_threshold=0.10,
            min_volume=5,
        )
        # 10 trades with only 0.02 total change
        for i in range(10):
            detector._tracker.record_trade("t_yes", 0.50 + i * 0.002)

        market = self._make_market_with_book()
        opp = detector.detect(market)
        assert opp is None

    def test_cooldown_prevents_re_signal(self):
        """Second detect within cooldown should return None."""
        detector = MomentumDetector(
            price_change_threshold=0.05,
            min_volume=5,
            order_size=50.0,
        )
        detector._signal_cooldown = 60.0

        for i in range(10):
            detector._tracker.record_trade("t_yes", 0.40 + i * 0.01)

        market = self._make_market_with_book(
            token_id="t_yes",
            asks=[(0.50, 200)],
            bids=[(0.48, 200)],
        )

        # First detection should work
        opp1 = detector.detect(market)
        assert opp1 is not None

        # Second detection within cooldown should be None
        opp2 = detector.detect(market)
        assert opp2 is None

    def test_cooldown_expires(self):
        """After cooldown expires, signal should fire again."""
        detector = MomentumDetector(
            price_change_threshold=0.05,
            min_volume=5,
            order_size=50.0,
        )
        detector._signal_cooldown = 0.0  # No cooldown

        for i in range(10):
            detector._tracker.record_trade("t_yes", 0.40 + i * 0.01)

        market = self._make_market_with_book(
            token_id="t_yes",
            asks=[(0.50, 200)],
            bids=[(0.48, 200)],
        )

        opp1 = detector.detect(market)
        assert opp1 is not None

        opp2 = detector.detect(market)
        assert opp2 is not None

    @pytest.mark.asyncio
    async def test_initialize_subscribes_to_events(self):
        """initialize() should subscribe to trade events."""
        event_bus = EventBus()
        detector = MomentumDetector()

        await detector.initialize(event_bus=event_bus)

        # Verify subscription by publishing a trade event
        await event_bus.publish("trade", {
            "asset_id": "t_test",
            "price": "0.55",
        })

        assert detector._tracker.get_trade_count("t_test") == 1
        assert detector._tracker.get_latest_price("t_test") == pytest.approx(0.55)

    @pytest.mark.asyncio
    async def test_on_trade_processes_events(self):
        """Trade events should be recorded in the price tracker."""
        detector = MomentumDetector()

        await detector._on_trade({"asset_id": "t1", "price": "0.40"})
        await detector._on_trade({"asset_id": "t1", "price": "0.45"})

        assert detector._tracker.get_trade_count("t1") == 2
        assert detector._tracker.get_price_change("t1") == pytest.approx(0.05)

    @pytest.mark.asyncio
    async def test_on_trade_handles_invalid_data(self):
        """Invalid trade data should be silently ignored."""
        detector = MomentumDetector()

        await detector._on_trade({"asset_id": "", "price": "0.40"})
        await detector._on_trade({"asset_id": "t1", "price": ""})
        await detector._on_trade({"asset_id": "t1", "price": "not_a_number"})
        await detector._on_trade({})

        assert detector._tracker.get_trade_count("t1") == 0

    def test_is_stateful(self):
        """MomentumDetector should report as stateful."""
        detector = MomentumDetector()
        assert detector.is_stateful is True
        assert detector.is_multi_market is False
        assert detector.name == "Momentum"

    @pytest.mark.asyncio
    async def test_initialize_requires_event_bus(self):
        """initialize() without event_bus should raise ValueError."""
        detector = MomentumDetector()
        with pytest.raises(ValueError, match="event_bus"):
            await detector.initialize()
