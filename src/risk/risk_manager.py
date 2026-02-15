from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from config.settings import Settings
from src.core.models import ArbitrageOpportunity
from src.risk.kill_switch import KillSwitch

logger = logging.getLogger(__name__)


@dataclass
class RiskDecision:
    """Result of a risk evaluation."""

    approved: bool
    reason: str = ""
    adjusted_size: Optional[float] = None


class RiskManager:
    """Central risk gate that approves or rejects trade execution.

    Checks (in order):
    1. Kill switch not engaged
    2. Daily loss limit not breached
    3. Per-market position limit not exceeded
    4. Total exposure limit not exceeded
    5. Minimum profit threshold met
    """

    def __init__(self, settings: Settings, kill_switch: KillSwitch) -> None:
        self.settings = settings
        self.kill_switch = kill_switch
        self._daily_pnl = 0.0
        self._total_exposure = 0.0
        self._market_exposure: dict[str, float] = {}  # condition_id -> exposure

    def evaluate(self, opportunity: ArbitrageOpportunity) -> RiskDecision:
        """Evaluate whether an opportunity should be executed."""
        # Check 1: Kill switch
        if not self.kill_switch.check():
            return RiskDecision(
                approved=False,
                reason=f"Kill switch engaged: {self.kill_switch.reason}",
            )

        # Check 2: Daily loss limit
        if self._daily_pnl <= -self.settings.daily_loss_limit:
            self.kill_switch.engage("Daily loss limit breached")
            return RiskDecision(
                approved=False,
                reason=f"Daily loss limit breached: ${self._daily_pnl:.2f}",
            )

        # Check 3: Per-market position limit
        current_market_exposure = self._market_exposure.get(
            opportunity.condition_id, 0.0
        )
        if (
            current_market_exposure + opportunity.expected_cost
            > self.settings.max_position_per_market
        ):
            return RiskDecision(
                approved=False,
                reason=(
                    f"Market position limit: current=${current_market_exposure:.2f}, "
                    f"new=${opportunity.expected_cost:.2f}, "
                    f"limit=${self.settings.max_position_per_market:.2f}"
                ),
            )

        # Check 4: Total exposure limit
        if (
            self._total_exposure + opportunity.expected_cost
            > self.settings.max_total_exposure
        ):
            return RiskDecision(
                approved=False,
                reason=(
                    f"Total exposure limit: current=${self._total_exposure:.2f}, "
                    f"new=${opportunity.expected_cost:.2f}, "
                    f"limit=${self.settings.max_total_exposure:.2f}"
                ),
            )

        # Check 5: Minimum profit threshold
        if opportunity.expected_profit < self.settings.min_profit_threshold:
            return RiskDecision(
                approved=False,
                reason=(
                    f"Below profit threshold: ${opportunity.expected_profit:.4f} "
                    f"< ${self.settings.min_profit_threshold:.4f}"
                ),
            )

        logger.info(
            "Risk approved: %s | profit=$%.2f | cost=$%.2f",
            opportunity.id,
            opportunity.expected_profit,
            opportunity.expected_cost,
        )

        return RiskDecision(approved=True)

    def record_execution(self, condition_id: str, cost: float, pnl: float) -> None:
        """Record an executed trade for risk tracking."""
        self._daily_pnl += pnl
        self._total_exposure += cost
        self._market_exposure[condition_id] = (
            self._market_exposure.get(condition_id, 0.0) + cost
        )

    def reset_daily(self) -> None:
        """Reset daily P&L tracking (call at start of each day)."""
        logger.info("Resetting daily P&L. Previous: $%.2f", self._daily_pnl)
        self._daily_pnl = 0.0

    @property
    def daily_pnl(self) -> float:
        return self._daily_pnl

    @property
    def total_exposure(self) -> float:
        return self._total_exposure
