"""Tests for the Liquidity Imbalance / Order Flow Toxicity detector."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.detection.liquidity_imbalance import (
    LiquidityImbalanceDetector,
    OrderFlowTracker,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_market(
    token_id: str = "t_yes",
    bids: list[tuple[float, float]] | None = None,
    asks: list[tuple[float, float]] | None = None,
) -> Market:
    yes_token = Token(token_id=token_id, outcome="Yes", condition_id="cond_1")
    no_token = Token(token_id="t_no", outcome="No", condition_id="cond_1")
    bid_levels = [OrderBookLevel(price=p, size=s) for p, s in (bids or [(0.45, 200)])]
    ask_levels = [OrderBookLevel(price=p, size=s) for p, s in (asks or [(0.55, 200)])]
    bid_levels.sort(key=lambda x: x.price, reverse=True)
    ask_levels.sort(key=lambda x: x.price)
    book = OrderBook(token_id=token_id, bids=bid_levels, asks=ask_levels)
    return Market(
        condition_id="cond_1",
        question="Imbalance test",
        tokens=[yes_token, no_token],
        orderbooks={token_id: book},
    )


# ---------------------------------------------------------------------------
# OrderFlowTracker tests
# ---------------------------------------------------------------------------


class TestOrderFlowTracker:
    """Test the OrderFlowTracker utility class."""

    def test_record_and_get_imbalance(self):
        tracker = OrderFlowTracker(window_seconds=60.0)
        tracker.record_trade("t1", Side.BUY, 100.0)
        tracker.record_trade("t1", Side.BUY, 100.0)
        tracker.record_trade("t1", Side.SELL, 50.0)

        result = tracker.get_imbalance("t1")
        assert result is not None
        buy_ratio, total_vol, count = result
        # 200 buy / 250 total = 0.80
        assert buy_ratio == pytest.approx(0.80)
        assert total_vol == pytest.approx(250.0)
        assert count == 3

    def test_all_buys_returns_ratio_1(self):
        tracker = OrderFlowTracker()
        tracker.record_trade("t1", Side.BUY, 100.0)
        tracker.record_trade("t1", Side.BUY, 200.0)

        result = tracker.get_imbalance("t1")
        assert result is not None
        assert result[0] == pytest.approx(1.0)

    def test_all_sells_returns_ratio_0(self):
        tracker = OrderFlowTracker()
        tracker.record_trade("t1", Side.SELL, 100.0)
        tracker.record_trade("t1", Side.SELL, 200.0)

        result = tracker.get_imbalance("t1")
        assert result is not None
        assert result[0] == pytest.approx(0.0)

    def test_empty_returns_none(self):
        tracker = OrderFlowTracker()
        assert tracker.get_imbalance("t1") is None
        assert tracker.get_trade_count("t1") == 0

    def test_window_expiry(self):
        """Old trades should be pruned from the window."""
        tracker = OrderFlowTracker(window_seconds=10.0)

        base_time = 1000.0
        # Record an old BUY trade
        with patch("src.detection.liquidity_imbalance.time") as mock_time:
            mock_time.monotonic.return_value = base_time
            tracker.record_trade("t1", Side.BUY, 100.0)

        # Record a recent SELL trade 15 seconds later (old one expired)
        with patch("src.detection.liquidity_imbalance.time") as mock_time:
            mock_time.monotonic.return_value = base_time + 15.0
            tracker.record_trade("t1", Side.SELL, 100.0)
            result = tracker.get_imbalance("t1")

        assert result is not None
        # Only the SELL trade should remain
        assert result[0] == pytest.approx(0.0)
        assert result[2] == 1  # trade count

    def test_volume_calculation(self):
        tracker = OrderFlowTracker()
        tracker.record_trade("t1", Side.BUY, 150.0)
        tracker.record_trade("t1", Side.SELL, 50.0)
        tracker.record_trade("t1", Side.BUY, 300.0)

        result = tracker.get_imbalance("t1")
        assert result is not None
        _, total_vol, _ = result
        assert total_vol == pytest.approx(500.0)

    def test_multiple_tokens_independent(self):
        tracker = OrderFlowTracker()
        tracker.record_trade("t1", Side.BUY, 100.0)
        tracker.record_trade("t2", Side.SELL, 100.0)

        r1 = tracker.get_imbalance("t1")
        r2 = tracker.get_imbalance("t2")

        assert r1 is not None
        assert r1[0] == pytest.approx(1.0)  # all buys
        assert r2 is not None
        assert r2[0] == pytest.approx(0.0)  # all sells

    def test_tracked_tokens(self):
        tracker = OrderFlowTracker()
        tracker.record_trade("t1", Side.BUY, 100.0)
        tracker.record_trade("t2", Side.SELL, 100.0)
        assert set(tracker.tracked_tokens) == {"t1", "t2"}


# ---------------------------------------------------------------------------
# LiquidityImbalanceDetector tests
# ---------------------------------------------------------------------------


class TestLiquidityImbalanceDetector:
    """Test the LiquidityImbalanceDetector."""

    def test_is_stateful(self):
        detector = LiquidityImbalanceDetector()
        assert detector.is_stateful is True
        assert detector.is_multi_market is False
        assert detector.name == "LiquidityImbalance"

    @pytest.mark.asyncio
    async def test_initialize_requires_event_bus(self):
        detector = LiquidityImbalanceDetector()
        with pytest.raises(ValueError, match="event_bus"):
            await detector.initialize()

    @pytest.mark.asyncio
    async def test_initialize_subscribes_to_events(self):
        event_bus = EventBus()
        detector = LiquidityImbalanceDetector()
        await detector.initialize(event_bus=event_bus)

        # Publish a trade event — should be recorded
        await event_bus.publish("trade", {
            "asset_id": "t_test",
            "side": "BUY",
            "size": "100.0",
        })

        assert detector._tracker.get_trade_count("t_test") == 1

    @pytest.mark.asyncio
    async def test_on_trade_handles_invalid_data(self):
        detector = LiquidityImbalanceDetector()

        await detector._on_trade({"asset_id": "", "side": "BUY", "size": "100"})
        await detector._on_trade({"asset_id": "t1", "side": "", "size": "100"})
        await detector._on_trade({"asset_id": "t1", "side": "BUY", "size": ""})
        await detector._on_trade({"asset_id": "t1", "side": "BUY", "size": "bad"})
        await detector._on_trade({"asset_id": "t1", "side": "INVALID", "size": "100"})
        await detector._on_trade({})

        assert detector._tracker.get_trade_count("t1") == 0

    def test_detects_bullish_imbalance(self):
        """80% buys should trigger a BUY signal."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )

        # Simulate 800 shares buy, 200 shares sell = 80% buy ratio
        for _ in range(8):
            detector._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(2):
            detector._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        assert opp.type == ArbitrageType.LIQUIDITY_IMBALANCE
        assert opp.trades[0].side == Side.BUY
        assert opp.expected_profit > 0

    def test_detects_bearish_imbalance(self):
        """80% sells should trigger a SELL signal."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )

        for _ in range(2):
            detector._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(8):
            detector._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].side == Side.SELL

    def test_below_threshold_returns_none(self):
        """60% buys (below 75% threshold) should return None."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )

        for _ in range(6):
            detector._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(4):
            detector._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market()
        opp = detector.detect(market)
        assert opp is None

    def test_insufficient_volume_returns_none(self):
        """Volume below min_volume should return None."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=1000.0, order_size=50.0,
        )

        # All buys but only 100 shares total (below 1000 threshold)
        detector._tracker.record_trade("t_yes", Side.BUY, 100.0)

        market = _make_market()
        opp = detector.detect(market)
        assert opp is None

    def test_cooldown_prevents_duplicate(self):
        """Second detect within cooldown should return None."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )
        detector._signal_cooldown = 60.0

        for _ in range(8):
            detector._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(2):
            detector._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        opp1 = detector.detect(market)
        assert opp1 is not None

        opp2 = detector.detect(market)
        assert opp2 is None

    def test_cooldown_expired_allows_new_signal(self):
        """After cooldown expires, signal should fire again."""
        detector = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )
        detector._signal_cooldown = 0.0  # No cooldown

        for _ in range(8):
            detector._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(2):
            detector._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])

        opp1 = detector.detect(market)
        assert opp1 is not None

        opp2 = detector.detect(market)
        assert opp2 is not None

    def test_imbalance_strength_affects_profit(self):
        """Higher imbalance should yield higher expected profit."""
        # 80% imbalance
        det80 = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )
        for _ in range(8):
            det80._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(2):
            det80._tracker.record_trade("t_yes", Side.SELL, 100.0)

        market = _make_market(asks=[(0.55, 500)], bids=[(0.45, 500)])
        opp80 = det80.detect(market)

        # 95% imbalance
        det95 = LiquidityImbalanceDetector(
            threshold=0.75, min_volume=100.0, order_size=50.0,
        )
        for _ in range(19):
            det95._tracker.record_trade("t_yes", Side.BUY, 100.0)
        for _ in range(1):
            det95._tracker.record_trade("t_yes", Side.SELL, 100.0)

        opp95 = det95.detect(market)

        assert opp80 is not None
        assert opp95 is not None
        assert opp95.expected_profit > opp80.expected_profit
