from __future__ import annotations

import pytest

from src.core.models import OrderBook, OrderBookLevel
from src.data.orderbook import LocalOrderBook


class TestLocalOrderBook:
    def test_apply_snapshot(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [
                {"price": "0.50", "size": "100"},
                {"price": "0.48", "size": "200"},
            ],
            "asks": [
                {"price": "0.55", "size": "150"},
                {"price": "0.60", "size": "300"},
            ],
            "hash": "abc123",
            "asset_id": "token_1",
        })

        book = ob.book
        assert book.best_bid == 0.50
        assert book.best_ask == 0.55
        assert len(book.bids) == 2
        assert len(book.asks) == 2
        assert book.book_hash == "abc123"

    def test_apply_snapshot_sorted_correctly(self):
        ob = LocalOrderBook("token_1")
        # Provide unsorted data
        ob.apply_snapshot({
            "bids": [
                {"price": "0.40", "size": "100"},
                {"price": "0.50", "size": "200"},
            ],
            "asks": [
                {"price": "0.70", "size": "100"},
                {"price": "0.55", "size": "200"},
            ],
        })

        book = ob.book
        # Bids should be descending
        assert book.bids[0].price == 0.50
        assert book.bids[1].price == 0.40
        # Asks should be ascending
        assert book.asks[0].price == 0.55
        assert book.asks[1].price == 0.70

    def test_apply_delta_add_level(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [{"price": "0.50", "size": "100"}],
            "asks": [{"price": "0.55", "size": "100"}],
        })

        # Add a new bid level
        ob.apply_delta([{"price": "0.48", "size": "200"}], "buy")

        book = ob.book
        assert len(book.bids) == 2
        assert book.bids[0].price == 0.50
        assert book.bids[1].price == 0.48
        assert book.bids[1].size == 200

    def test_apply_delta_update_level(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [{"price": "0.50", "size": "100"}],
            "asks": [],
        })

        # Update existing level size
        ob.apply_delta([{"price": "0.50", "size": "300"}], "buy")

        book = ob.book
        assert len(book.bids) == 1
        assert book.bids[0].size == 300

    def test_apply_delta_remove_level(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [
                {"price": "0.50", "size": "100"},
                {"price": "0.48", "size": "200"},
            ],
            "asks": [],
        })

        # Remove a level (size = 0)
        ob.apply_delta([{"price": "0.50", "size": "0"}], "buy")

        book = ob.book
        assert len(book.bids) == 1
        assert book.bids[0].price == 0.48

    def test_get_cost_to_buy(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [],
            "asks": [
                {"price": "0.50", "size": "100"},
                {"price": "0.55", "size": "200"},
            ],
        })

        # Buy 50 shares: all at 0.50
        cost, filled = ob.get_cost_to_buy(50)
        assert filled == 50
        assert cost == pytest.approx(25.0)  # 50 * 0.50

        # Buy 150 shares: 100 at 0.50 + 50 at 0.55
        cost, filled = ob.get_cost_to_buy(150)
        assert filled == 150
        assert cost == pytest.approx(100 * 0.50 + 50 * 0.55)  # 77.50

    def test_get_cost_to_buy_insufficient_liquidity(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [],
            "asks": [{"price": "0.50", "size": "100"}],
        })

        # Try to buy 200 but only 100 available
        cost, filled = ob.get_cost_to_buy(200)
        assert filled == 100
        assert cost == pytest.approx(50.0)

    def test_get_revenue_from_sell(self):
        ob = LocalOrderBook("token_1")
        ob.apply_snapshot({
            "bids": [
                {"price": "0.50", "size": "100"},
                {"price": "0.45", "size": "200"},
            ],
            "asks": [],
        })

        # Sell 50 shares: all at 0.50
        revenue, filled = ob.get_revenue_from_sell(50)
        assert filled == 50
        assert revenue == pytest.approx(25.0)

        # Sell 150 shares: 100 at 0.50 + 50 at 0.45
        revenue, filled = ob.get_revenue_from_sell(150)
        assert filled == 150
        assert revenue == pytest.approx(100 * 0.50 + 50 * 0.45)  # 72.50

    def test_empty_book(self):
        ob = LocalOrderBook("token_1")
        book = ob.book
        assert book.best_bid is None
        assert book.best_ask is None
        assert book.midpoint is None
        assert book.spread is None


class TestOrderBookModel:
    def test_simulate_buy(self, make_orderbook):
        book = make_orderbook(
            asks=[(0.50, 100), (0.55, 200), (0.60, 300)],
        )

        # Buy 50 shares, all at first level
        vwap, filled = book.simulate_buy(50)
        assert filled == 50
        assert vwap == pytest.approx(0.50)

        # Buy 200 shares: 100 at 0.50, 100 at 0.55
        vwap, filled = book.simulate_buy(200)
        assert filled == 200
        expected_vwap = (100 * 0.50 + 100 * 0.55) / 200
        assert vwap == pytest.approx(expected_vwap)

    def test_simulate_sell(self, make_orderbook):
        book = make_orderbook(
            bids=[(0.50, 100), (0.45, 200)],
        )

        vwap, filled = book.simulate_sell(100)
        assert filled == 100
        assert vwap == pytest.approx(0.50)

    def test_spread_and_midpoint(self, make_orderbook):
        book = make_orderbook(
            bids=[(0.48, 100)],
            asks=[(0.52, 100)],
        )
        assert book.spread == pytest.approx(0.04)
        assert book.midpoint == pytest.approx(0.50)
