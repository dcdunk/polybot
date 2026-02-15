"""Tests for the NegRisk cross-market arbitrage detector."""

from __future__ import annotations

import pytest

from src.core.enums import ArbitrageType, Side
from src.detection.negrisk import NegRiskDetector


class TestNegRiskDetector:
    """Test the NegRisk cross-market detector."""

    def test_detects_arb_three_outcomes(self, make_negrisk_event):
        """3-outcome event with sum of YES asks < $1.00 should detect arb."""
        # 0.25 + 0.30 + 0.25 = 0.80 < 1.00
        markets = make_negrisk_event()
        detector = NegRiskDetector(min_profit_threshold=0.01)

        results = detector.detect_multi(markets)

        assert len(results) == 1
        opp = results[0]
        assert opp.type == ArbitrageType.NEGRISK_REBALANCE
        assert len(opp.trades) == 3
        assert all(t.side == Side.BUY for t in opp.trades)
        # Profit per share = 1.0 - 0.80 = 0.20, * 500 shares = $100
        assert opp.expected_profit == pytest.approx(100.0, rel=0.01)

    def test_no_arb_sum_exceeds_one(self, make_negrisk_event):
        """No arb when sum of YES asks >= $1.00."""
        markets = make_negrisk_event(outcomes=[
            {"name": "A", "yes_ask": 0.40, "yes_ask_size": 500},
            {"name": "B", "yes_ask": 0.35, "yes_ask_size": 500},
            {"name": "C", "yes_ask": 0.30, "yes_ask_size": 500},
        ])
        detector = NegRiskDetector()

        results = detector.detect_multi(markets)
        assert results == []

    def test_two_outcome_arb(self, make_negrisk_event):
        """2-outcome event should still work."""
        markets = make_negrisk_event(outcomes=[
            {"name": "A", "yes_ask": 0.30, "yes_ask_size": 500},
            {"name": "B", "yes_ask": 0.30, "yes_ask_size": 500},
        ])
        detector = NegRiskDetector(min_profit_threshold=0.01)

        results = detector.detect_multi(markets)
        assert len(results) == 1
        assert len(results[0].trades) == 2

    def test_missing_orderbook_returns_empty(self, make_negrisk_event):
        """Missing order book on one outcome should return empty."""
        markets = make_negrisk_event()
        # Remove orderbook from one market
        markets[1].orderbooks.clear()
        detector = NegRiskDetector()

        results = detector.detect_multi(markets)
        assert results == []

    def test_below_profit_threshold(self, make_negrisk_event):
        """Marginal profit below threshold should be filtered."""
        # 0.33 + 0.33 + 0.33 = 0.99, profit = 0.01 * 500 = $5
        markets = make_negrisk_event(outcomes=[
            {"name": "A", "yes_ask": 0.33, "yes_ask_size": 500},
            {"name": "B", "yes_ask": 0.33, "yes_ask_size": 500},
            {"name": "C", "yes_ask": 0.33, "yes_ask_size": 500},
        ])
        detector = NegRiskDetector(min_profit_threshold=10.0)

        results = detector.detect_multi(markets)
        assert results == []

    def test_size_limited_by_smallest_side(self, make_negrisk_event):
        """Executable shares should be capped by the smallest book."""
        markets = make_negrisk_event(outcomes=[
            {"name": "A", "yes_ask": 0.25, "yes_ask_size": 50},
            {"name": "B", "yes_ask": 0.30, "yes_ask_size": 500},
            {"name": "C", "yes_ask": 0.25, "yes_ask_size": 500},
        ])
        detector = NegRiskDetector(min_profit_threshold=0.01)

        results = detector.detect_multi(markets)
        assert len(results) == 1
        # All trades should be 50 shares (limited by A)
        for trade in results[0].trades:
            assert trade.size == pytest.approx(50.0)

    def test_single_market_detect_returns_none(self, make_negrisk_event):
        """Single-market detect() should always return None for NegRisk."""
        markets = make_negrisk_event()
        detector = NegRiskDetector()

        result = detector.detect(markets[0])
        assert result is None

    def test_is_multi_market(self):
        """NegRiskDetector should report as multi-market."""
        detector = NegRiskDetector()
        assert detector.is_multi_market is True
        assert detector.name == "NegRisk"
