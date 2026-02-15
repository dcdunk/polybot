"""Tests for the market making / spread capture detector."""

from __future__ import annotations

import pytest

from src.core.enums import ArbitrageType, Side
from src.core.models import Market, OrderBook, OrderBookLevel, Token
from src.detection.spread import SpreadDetector


class TestSpreadDetector:
    """Test the SpreadDetector for market making opportunities."""

    def test_detects_wide_spread(self, wide_spread_market):
        """Wide spread (0.10) should generate a trade pair."""
        detector = SpreadDetector(min_spread=0.03, order_size=50.0)

        opp = detector.detect(wide_spread_market)

        assert opp is not None
        assert opp.type == ArbitrageType.MARKET_MAKING
        assert len(opp.trades) == 2
        buy_trade = opp.trades[0]
        sell_trade = opp.trades[1]
        assert buy_trade.side == Side.BUY
        assert sell_trade.side == Side.SELL
        # Midpoint = 0.45, edge = 0.10 * 0.25 = 0.025
        # buy_price = 0.45 - 0.025 = 0.425
        # sell_price = 0.45 + 0.025 = 0.475
        # profit_per_share = 0.475 - 0.425 = 0.05
        assert buy_trade.expected_fill_price == pytest.approx(0.425, abs=0.01)
        assert sell_trade.expected_fill_price == pytest.approx(0.475, abs=0.01)
        assert opp.expected_profit == pytest.approx(0.05 * 50.0, rel=0.1)

    def test_rejects_narrow_spread(self, make_orderbook):
        """Narrow spread below threshold should return None."""
        yes_token = Token(token_id="t_yes", outcome="Yes", condition_id="c1")
        no_token = Token(token_id="t_no", outcome="No", condition_id="c1")
        yes_book = make_orderbook(
            token_id="t_yes",
            bids=[(0.49, 100)],
            asks=[(0.50, 100)],
        )
        market = Market(
            condition_id="c1",
            question="Narrow spread",
            tokens=[yes_token, no_token],
            orderbooks={"t_yes": yes_book},
        )
        detector = SpreadDetector(min_spread=0.03)

        opp = detector.detect(market)
        assert opp is None

    def test_no_bids_returns_none(self, make_orderbook):
        """No bids on the book should return None."""
        yes_token = Token(token_id="t_yes", outcome="Yes", condition_id="c1")
        no_token = Token(token_id="t_no", outcome="No", condition_id="c1")
        yes_book = make_orderbook(
            token_id="t_yes",
            bids=[],
            asks=[(0.50, 100)],
        )
        market = Market(
            condition_id="c1",
            question="No bids",
            tokens=[yes_token, no_token],
            orderbooks={"t_yes": yes_book},
        )
        detector = SpreadDetector(min_spread=0.01)

        opp = detector.detect(market)
        assert opp is None

    def test_position_limit_blocks(self, wide_spread_market):
        """At max position, detector should return None."""
        detector = SpreadDetector(min_spread=0.03, max_position=10.0)
        detector._positions["token_yes"] = 10.0

        opp = detector.detect(wide_spread_market)
        assert opp is None

    def test_trade_size_capped_by_depth(self, make_orderbook):
        """Trade size should be limited by available book depth."""
        yes_token = Token(token_id="t_yes", outcome="Yes", condition_id="c1")
        no_token = Token(token_id="t_no", outcome="No", condition_id="c1")
        yes_book = make_orderbook(
            token_id="t_yes",
            bids=[(0.40, 5)],
            asks=[(0.50, 5)],
        )
        market = Market(
            condition_id="c1",
            question="Small book",
            tokens=[yes_token, no_token],
            orderbooks={"t_yes": yes_book},
        )
        detector = SpreadDetector(min_spread=0.03, order_size=100.0)

        opp = detector.detect(market)
        assert opp is not None
        # Size should be capped at 5 (min of bid_size, ask_size)
        assert opp.trades[0].size == pytest.approx(5.0)

    def test_record_fill_updates_position(self):
        """record_fill should update virtual position tracking."""
        detector = SpreadDetector()
        detector.record_fill("token_a", Side.BUY, 50.0)
        assert detector._positions["token_a"] == 50.0

        detector.record_fill("token_a", Side.SELL, 30.0)
        assert detector._positions["token_a"] == 20.0

    def test_is_stateful(self):
        """SpreadDetector should report as stateful."""
        detector = SpreadDetector()
        assert detector.is_stateful is True
        assert detector.is_multi_market is False
        assert detector.name == "SpreadCapture"

    def test_profit_proportional_to_spread(self, make_orderbook):
        """Wider spread should give higher profit."""
        def make_market(bid, ask):
            yes_token = Token(token_id="t_yes", outcome="Yes", condition_id="c1")
            no_token = Token(token_id="t_no", outcome="No", condition_id="c1")
            yes_book = make_orderbook(
                token_id="t_yes",
                bids=[(bid, 200)],
                asks=[(ask, 200)],
            )
            return Market(
                condition_id="c1",
                question="Test",
                tokens=[yes_token, no_token],
                orderbooks={"t_yes": yes_book},
            )

        detector = SpreadDetector(min_spread=0.03, order_size=50.0)

        # Spread = 0.10
        opp1 = detector.detect(make_market(0.40, 0.50))
        # Spread = 0.20
        opp2 = detector.detect(make_market(0.35, 0.55))

        assert opp1 is not None
        assert opp2 is not None
        assert opp2.expected_profit > opp1.expected_profit

    def test_no_yes_token_returns_none(self):
        """Market without YES token should return None."""
        token = Token(token_id="t_other", outcome="Maybe", condition_id="c1")
        market = Market(
            condition_id="c1",
            question="No yes",
            tokens=[token],
            orderbooks={},
        )
        detector = SpreadDetector()

        opp = detector.detect(market)
        assert opp is None
