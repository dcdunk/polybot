from __future__ import annotations

import pytest

from src.execution.fill_simulator import FillSimulator


class TestFillSimulator:
    def test_buy_single_level(self, make_orderbook):
        book = make_orderbook(asks=[(0.50, 100)])
        fill = FillSimulator.simulate_buy(book, 50)
        assert fill.vwap == pytest.approx(0.50)
        assert fill.fillable_size == 50
        assert fill.total_cost == pytest.approx(25.0)
        assert fill.levels_consumed == 1

    def test_buy_multiple_levels(self, make_orderbook):
        book = make_orderbook(asks=[(0.50, 100), (0.55, 100)])
        fill = FillSimulator.simulate_buy(book, 150)
        assert fill.fillable_size == 150
        expected_cost = 100 * 0.50 + 50 * 0.55  # 77.50
        assert fill.total_cost == pytest.approx(expected_cost)
        assert fill.vwap == pytest.approx(expected_cost / 150)
        assert fill.levels_consumed == 2

    def test_buy_exceeds_liquidity(self, make_orderbook):
        book = make_orderbook(asks=[(0.50, 100)])
        fill = FillSimulator.simulate_buy(book, 200)
        assert fill.fillable_size == 100  # Only 100 available
        assert fill.total_cost == pytest.approx(50.0)

    def test_buy_empty_book(self, make_orderbook):
        book = make_orderbook(asks=[])
        fill = FillSimulator.simulate_buy(book, 100)
        assert fill.fillable_size == 0
        assert fill.vwap == 0.0
        assert fill.total_cost == 0.0

    def test_sell_single_level(self, make_orderbook):
        book = make_orderbook(bids=[(0.50, 100)])
        fill = FillSimulator.simulate_sell(book, 50)
        assert fill.vwap == pytest.approx(0.50)
        assert fill.fillable_size == 50
        assert fill.total_cost == pytest.approx(25.0)

    def test_sell_multiple_levels(self, make_orderbook):
        book = make_orderbook(bids=[(0.55, 100), (0.50, 100)])
        fill = FillSimulator.simulate_sell(book, 150)
        assert fill.fillable_size == 150
        expected_revenue = 100 * 0.55 + 50 * 0.50
        assert fill.total_cost == pytest.approx(expected_revenue)

    def test_slippage_no_slippage(self, make_orderbook):
        book = make_orderbook(asks=[(0.50, 1000)])
        slippage = FillSimulator.estimate_slippage(book, 100, side="buy")
        assert slippage == pytest.approx(0.0)

    def test_slippage_with_depth(self, make_orderbook):
        book = make_orderbook(asks=[(0.50, 50), (0.55, 100)])
        slippage = FillSimulator.estimate_slippage(book, 100, side="buy")
        # VWAP = (50*0.50 + 50*0.55) / 100 = 0.525
        # Best ask = 0.50
        # Slippage = 0.525 - 0.50 = 0.025
        assert slippage == pytest.approx(0.025)
