from __future__ import annotations


class PolyError(Exception):
    """Base exception for all polymarket-arb errors."""


class StaleDataError(PolyError):
    """Raised when data is too old to be trusted for trading decisions."""


class InsufficientLiquidityError(PolyError):
    """Raised when order book depth is insufficient for the desired trade size."""


class RiskLimitExceededError(PolyError):
    """Raised when a trade would breach risk limits."""


class ConnectionError(PolyError):
    """Raised when a connection to an external service fails."""


class OrderError(PolyError):
    """Raised when an order submission or cancellation fails."""
