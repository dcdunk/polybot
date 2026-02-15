"""Tests for BTC 5-minute orderflow + microprice detector."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.events import EventBus
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.detection.btc_5m_orderflow import BTC5MOrderflowDetector


def _make_market(
    *,
    up_bids: list[tuple[float, float]] | None = None,
    up_asks: list[tuple[float, float]] | None = None,
    down_bids: list[tuple[float, float]] | None = None,
    down_asks: list[tuple[float, float]] | None = None,
    start_offset_sec: float = -60.0,
    end_offset_sec: float = 120.0,
) -> Market:
    now = datetime.now(timezone.utc)
    cond = "cond_btc5m"
    up_token = Token(token_id="tok_up", outcome="Up", condition_id=cond)
    down_token = Token(token_id="tok_down", outcome="Down", condition_id=cond)

    up_book = OrderBook(
        token_id="tok_up",
        bids=[OrderBookLevel(price=p, size=s) for p, s in (up_bids or [(0.50, 150)])],
        asks=[OrderBookLevel(price=p, size=s) for p, s in (up_asks or [(0.51, 150)])],
    )
    down_book = OrderBook(
        token_id="tok_down",
        bids=[OrderBookLevel(price=p, size=s) for p, s in (down_bids or [(0.49, 150)])],
        asks=[OrderBookLevel(price=p, size=s) for p, s in (down_asks or [(0.50, 150)])],
    )
    up_book.bids.sort(key=lambda x: x.price, reverse=True)
    up_book.asks.sort(key=lambda x: x.price)
    down_book.bids.sort(key=lambda x: x.price, reverse=True)
    down_book.asks.sort(key=lambda x: x.price)

    return Market(
        condition_id=cond,
        question="Bitcoin Up or Down - test",
        tokens=[up_token, down_token],
        orderbooks={
            up_token.token_id: up_book,
            down_token.token_id: down_book,
        },
        event_slug="btc-updown-5m-1234567890",
        event_start_time=now + timedelta(seconds=start_offset_sec),
        end_date=now + timedelta(seconds=end_offset_sec),
    )


class TestBTC5MOrderflowDetector:
    def test_detects_positive_edge_buy_up(self):
        detector = BTC5MOrderflowDetector(min_trades=6, edge_threshold=0.015)
        market = _make_market(
            up_bids=[(0.50, 200)],
            up_asks=[(0.52, 50)],
            down_asks=[(0.50, 500)],
        )
        for i in range(10):
            detector._tape.record("tok_up", 0.50 + i * 0.002)

        opp = detector.detect(market)

        assert opp is not None
        assert opp.type == ArbitrageType.BTC_5M_ORDERFLOW
        assert opp.trades[0].token_id == "tok_up"
        assert opp.trades[0].side == Side.BUY
        assert opp.expected_profit > 0

    def test_detects_negative_edge_buy_down(self):
        detector = BTC5MOrderflowDetector(min_trades=6, edge_threshold=0.015)
        market = _make_market(
            up_bids=[(0.48, 40)],
            up_asks=[(0.50, 220)],
            down_asks=[(0.52, 500)],
        )
        for i in range(10):
            detector._tape.record("tok_up", 0.52 - i * 0.002)

        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].token_id == "tok_down"
        assert opp.trades[0].side == Side.BUY

    def test_low_edge_returns_none(self):
        detector = BTC5MOrderflowDetector(min_trades=6, edge_threshold=0.02)
        market = _make_market(
            up_bids=[(0.50, 100)],
            up_asks=[(0.50, 100)],
        )
        for _ in range(8):
            detector._tape.record("tok_up", 0.50)

        opp = detector.detect(market)
        assert opp is None

    def test_insufficient_trades_returns_none(self):
        detector = BTC5MOrderflowDetector(min_trades=10)
        market = _make_market()
        for _ in range(5):
            detector._tape.record("tok_up", 0.50)

        opp = detector.detect(market)
        assert opp is None

    def test_entry_delay_gate_blocks_early_entry(self):
        detector = BTC5MOrderflowDetector(
            min_trades=2,
            edge_threshold=0.001,
            entry_delay_seconds=30.0,
        )
        market = _make_market(start_offset_sec=-5.0, end_offset_sec=120.0)
        detector._tape.record("tok_up", 0.50)
        detector._tape.record("tok_up", 0.52)

        opp = detector.detect(market)
        assert opp is None

    def test_no_entry_close_gate_blocks_late_entry(self):
        detector = BTC5MOrderflowDetector(
            min_trades=2,
            edge_threshold=0.001,
            no_entry_before_close_seconds=45.0,
        )
        market = _make_market(start_offset_sec=-100.0, end_offset_sec=20.0)
        detector._tape.record("tok_up", 0.50)
        detector._tape.record("tok_up", 0.52)

        opp = detector.detect(market)
        assert opp is None

    def test_single_entry_lock(self):
        detector = BTC5MOrderflowDetector(min_trades=2, edge_threshold=0.001)
        market = _make_market(
            up_bids=[(0.50, 200)],
            up_asks=[(0.52, 50)],
        )
        detector._tape.record("tok_up", 0.50)
        detector._tape.record("tok_up", 0.52)

        first = detector.detect(market)
        second = detector.detect(market)

        assert first is not None
        assert second is None

    def test_live_size_cap_clamps_signal_size(self):
        detector = BTC5MOrderflowDetector(
            order_size=50.0,
            max_live_order_size=5.0,
            min_trades=2,
            edge_threshold=0.001,
        )
        market = _make_market(
            up_bids=[(0.50, 500)],
            up_asks=[(0.52, 500)],
        )
        detector._tape.record("tok_up", 0.50)
        detector._tape.record("tok_up", 0.52)

        opp = detector.detect(market)

        assert opp is not None
        assert opp.trades[0].size <= 5.0

    @pytest.mark.asyncio
    async def test_initialize_requires_event_bus(self):
        detector = BTC5MOrderflowDetector()
        with pytest.raises(ValueError, match="event_bus"):
            await detector.initialize()

    @pytest.mark.asyncio
    async def test_initialize_subscribes_to_trade_events(self):
        event_bus = EventBus()
        detector = BTC5MOrderflowDetector(min_trades=2, edge_threshold=0.001)
        await detector.initialize(event_bus=event_bus)

        await event_bus.publish("trade", {"asset_id": "tok_up", "price": "0.50"})
        await event_bus.publish("trade", {"asset_id": "tok_up", "price": "0.51"})

        assert detector._tape.trade_count("tok_up") == 2
