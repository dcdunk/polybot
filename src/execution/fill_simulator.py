from __future__ import annotations

from dataclasses import dataclass

from src.core.models import OrderBook


@dataclass
class FillEstimate:
    """Result of simulating a fill against an order book."""

    vwap: float  # Volume-weighted average price
    fillable_size: float  # How many shares can actually be filled
    total_cost: float  # Total cost (for buys) or revenue (for sells)
    levels_consumed: int  # How many price levels were walked


class FillSimulator:
    """Simulates order fills against a local order book snapshot.

    Used for pre-execution validation: estimate what price you'd actually
    get if you tried to fill a given size right now.
    """

    @staticmethod
    def simulate_buy(book: OrderBook, size: float) -> FillEstimate:
        """Simulate buying `size` shares by walking the ask side."""
        total_cost = 0.0
        filled = 0.0
        levels = 0

        for level in book.asks:
            available = min(level.size, size - filled)
            total_cost += available * level.price
            filled += available
            levels += 1
            if filled >= size:
                break

        vwap = total_cost / filled if filled > 0 else 0.0
        return FillEstimate(
            vwap=vwap,
            fillable_size=filled,
            total_cost=total_cost,
            levels_consumed=levels,
        )

    @staticmethod
    def simulate_sell(book: OrderBook, size: float) -> FillEstimate:
        """Simulate selling `size` shares by walking the bid side."""
        total_revenue = 0.0
        filled = 0.0
        levels = 0

        for level in book.bids:
            available = min(level.size, size - filled)
            total_revenue += available * level.price
            filled += available
            levels += 1
            if filled >= size:
                break

        vwap = total_revenue / filled if filled > 0 else 0.0
        return FillEstimate(
            vwap=vwap,
            fillable_size=filled,
            total_cost=total_revenue,
            levels_consumed=levels,
        )

    @staticmethod
    def estimate_slippage(book: OrderBook, size: float, side: str = "buy") -> float:
        """Estimate slippage as the difference between best price and VWAP.

        Returns slippage in absolute price terms (always positive).
        """
        if side == "buy":
            if not book.asks:
                return 0.0
            fill = FillSimulator.simulate_buy(book, size)
            return fill.vwap - book.asks[0].price if fill.fillable_size > 0 else 0.0
        else:
            if not book.bids:
                return 0.0
            fill = FillSimulator.simulate_sell(book, size)
            return book.bids[0].price - fill.vwap if fill.fillable_size > 0 else 0.0
