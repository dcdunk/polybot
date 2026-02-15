from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from src.core.models import ArbitrageOpportunity, Market


class BaseDetector(ABC):
    """Abstract base class for arbitrage detectors.

    Each detector implements a specific arbitrage detection strategy.
    Detectors are stateless by default: they receive a market snapshot and return
    an opportunity if one exists, or None.

    Multi-market detectors (is_multi_market=True) override detect_multi() to
    analyze groups of related markets together (e.g., NegRisk events).

    Stateful detectors (is_stateful=True) maintain internal state between scans
    and use initialize() for setup (e.g., subscribing to EventBus events).
    """

    @abstractmethod
    def detect(self, market: Market) -> Optional[ArbitrageOpportunity]:
        """Check a market for arbitrage opportunities.

        Args:
            market: A market with current order book data.

        Returns:
            An ArbitrageOpportunity if one is found, None otherwise.
        """
        ...

    def detect_multi(self, markets: list[Market]) -> list[ArbitrageOpportunity]:
        """Check multiple related markets for cross-market opportunities.

        Override this for strategies that need to analyze groups of markets
        together (e.g., NegRisk events). Default implementation calls
        detect() on each market individually.
        """
        results = []
        for market in markets:
            opp = self.detect(market)
            if opp is not None:
                results.append(opp)
        return results

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable name of this detector."""
        ...

    @property
    def is_multi_market(self) -> bool:
        """Whether this detector operates on groups of markets.

        Multi-market detectors will have detect_multi() called with grouped
        markets instead of detect() being called per-market.
        """
        return False

    @property
    def is_stateful(self) -> bool:
        """Whether this detector maintains internal state between scans."""
        return False

    async def initialize(self, **kwargs: Any) -> None:
        """Optional async initialization hook.

        Called once during bot startup. Stateful detectors can use this
        to subscribe to EventBus events or load historical data.
        """
        pass
