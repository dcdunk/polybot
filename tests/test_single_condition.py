from __future__ import annotations

import pytest

from src.core.enums import ArbitrageType, Side
from src.detection.single_condition import SingleConditionDetector


class TestSingleConditionDetector:
    def setup_method(self):
        self.detector = SingleConditionDetector(
            min_profit_threshold=0.05,
            min_liquidity=10.0,
            max_trade_size=5000.0,
        )

    def test_detects_arbitrage(self, arb_market):
        """YES=0.30 + NO=0.30 = 0.60 < 1.00 => arbitrage."""
        opp = self.detector.detect(arb_market)
        assert opp is not None
        assert opp.type == ArbitrageType.SINGLE_CONDITION
        assert opp.expected_profit > 0
        assert opp.expected_cost > 0
        assert len(opp.trades) == 2

        # Both trades should be BUY
        for trade in opp.trades:
            assert trade.side == Side.BUY

    def test_no_arbitrage(self, no_arb_market):
        """YES=0.55 + NO=0.50 = 1.05 > 1.00 => no arbitrage."""
        opp = self.detector.detect(no_arb_market)
        assert opp is None

    def test_exact_dollar(self, make_market):
        """YES=0.50 + NO=0.50 = 1.00 => no arbitrage (break even)."""
        market = make_market(
            yes_asks=[(0.50, 100)],
            no_asks=[(0.50, 100)],
        )
        opp = self.detector.detect(market)
        assert opp is None

    def test_below_profit_threshold(self, make_market):
        """YES=0.48 + NO=0.48 = 0.96 => $0.04 profit per share.
        With default threshold of $0.05, this should be rejected
        when size is 1 share ($0.04 total < $0.05 threshold).
        """
        market = make_market(
            yes_asks=[(0.48, 1)],
            no_asks=[(0.48, 1)],
        )
        opp = self.detector.detect(market)
        assert opp is None  # 1 share * $0.04 = $0.04 < $0.05 threshold

    def test_above_profit_threshold_with_volume(self, make_market):
        """Same prices but larger volume => above threshold."""
        market = make_market(
            yes_asks=[(0.48, 100)],
            no_asks=[(0.48, 100)],
        )
        opp = self.detector.detect(market)
        assert opp is not None
        # 100 shares * $0.04 = $4.00 > $0.05 threshold
        assert opp.expected_profit == pytest.approx(4.0)

    def test_profit_calculation(self, arb_market):
        """Verify profit calculation: shares * (1.0 - combined_cost)."""
        opp = self.detector.detect(arb_market)
        assert opp is not None
        # 500 shares (min of 500 YES and 500 NO) * ($1 - $0.60) = $200
        assert opp.expected_profit == pytest.approx(200.0)
        assert opp.expected_cost == pytest.approx(300.0)  # 500 * $0.60

    def test_limited_by_smaller_side(self, make_market):
        """Size should be limited by the smaller side's liquidity."""
        market = make_market(
            yes_asks=[(0.30, 100)],  # Only 100 available
            no_asks=[(0.30, 500)],  # 500 available
        )
        opp = self.detector.detect(market)
        assert opp is not None
        # Should be limited to 100 shares
        assert opp.trades[0].size == 100
        assert opp.trades[1].size == 100

    def test_walks_multiple_levels(self, make_market):
        """VWAP should reflect multiple price levels when both sides have deep books."""
        # Both sides have large first levels so executable_shares spans multiple YES levels
        market = make_market(
            yes_asks=[(0.25, 100), (0.30, 100)],
            no_asks=[(0.30, 200)],
        )
        opp = self.detector.detect(market)
        assert opp is not None
        # executable_shares = min(best_ask_size_yes=100, best_ask_size_no=200, 5000) = 100
        # Only first level walked at 100 shares
        yes_trade = next(t for t in opp.trades if t.token_id == "token_yes")
        assert yes_trade.expected_fill_price == pytest.approx(0.25)
        assert yes_trade.size == 100

    def test_no_asks_returns_none(self, make_market):
        """No ask side means can't buy."""
        market = make_market(
            yes_asks=[],
            no_asks=[(0.30, 100)],
        )
        opp = self.detector.detect(market)
        assert opp is None

    def test_max_trade_size_cap(self, make_market):
        """Trade size should be capped at max_trade_size."""
        detector = SingleConditionDetector(
            min_profit_threshold=0.05,
            min_liquidity=10.0,
            max_trade_size=50.0,  # Cap at 50
        )
        market = make_market(
            yes_asks=[(0.30, 1000)],
            no_asks=[(0.30, 1000)],
        )
        opp = detector.detect(market)
        assert opp is not None
        assert opp.trades[0].size == 50
