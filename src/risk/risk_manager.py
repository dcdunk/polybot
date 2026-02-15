from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from config.settings import Settings
from src.core.enums import ArbitrageType, ExecutionMode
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
        self._live_daily_notional = 0.0
        self._live_consecutive_order_errors = 0
        self._live_successful_fills_count = 0

    def evaluate(
        self,
        opportunity: ArbitrageOpportunity,
        *,
        execution_mode: ExecutionMode | None = None,
    ) -> RiskDecision:
        """Evaluate whether an opportunity should be executed."""
        # Check 1: Kill switch
        if not self.kill_switch.check():
            return RiskDecision(
                approved=False,
                reason=f"Kill switch engaged: {self.kill_switch.reason}",
            )

        if execution_mode == ExecutionMode.LIVE:
            if self.settings.live_require_explicit_enable and not self.settings.live_enable:
                return RiskDecision(
                    approved=False,
                    reason="Live mode not armed (POLY_LIVE_ENABLE=false)",
                )

            enabled = self.settings.live_enabled_strategy_set()
            if opportunity.type.value not in enabled:
                return RiskDecision(
                    approved=False,
                    reason=f"Strategy {opportunity.type.value} is not enabled for live trading",
                )

            if opportunity.type != ArbitrageType.BTC_5M_ORDERFLOW:
                return RiskDecision(
                    approved=False,
                    reason=(
                        "Live trading is limited to btc_5m_orderflow "
                        "in this release"
                    ),
                )

            if opportunity.expected_cost > self.settings.live_max_notional_per_order:
                return RiskDecision(
                    approved=False,
                    reason=(
                        f"Live per-order notional cap: ${opportunity.expected_cost:.2f} "
                        f"> ${self.settings.live_max_notional_per_order:.2f}"
                    ),
                )

            if (
                self._live_daily_notional + opportunity.expected_cost
                > self.settings.live_max_daily_notional
            ):
                return RiskDecision(
                    approved=False,
                    reason=(
                        "Live daily notional cap exceeded: "
                        f"current=${self._live_daily_notional:.2f}, "
                        f"new=${opportunity.expected_cost:.2f}, "
                        f"limit=${self.settings.live_max_daily_notional:.2f}"
                    ),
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
        self._live_daily_notional = 0.0
        self._live_consecutive_order_errors = 0
        self._live_successful_fills_count = 0

    def record_live_order_success(self, notional: float) -> None:
        self._live_daily_notional += max(notional, 0.0)
        self._live_consecutive_order_errors = 0
        self._live_successful_fills_count += 1
        max_fills = self.settings.live_max_fills
        if max_fills > 0 and self._live_successful_fills_count >= max_fills:
            self.kill_switch.engage(
                "Live fill cap reached "
                f"({self._live_successful_fills_count}/{max_fills})",
            )

    def record_live_order_error(self, reason: str) -> None:
        self._live_consecutive_order_errors += 1
        if (
            self._live_consecutive_order_errors
            >= self.settings.live_max_consecutive_order_errors
        ):
            self.kill_switch.engage(
                "Live order error threshold reached "
                f"({self._live_consecutive_order_errors}): {reason}",
            )
        else:
            logger.warning(
                "Live order error (%d/%d): %s",
                self._live_consecutive_order_errors,
                self.settings.live_max_consecutive_order_errors,
                reason,
            )

    @property
    def daily_pnl(self) -> float:
        return self._daily_pnl

    @property
    def total_exposure(self) -> float:
        return self._total_exposure

    @property
    def live_daily_notional(self) -> float:
        return self._live_daily_notional

    @property
    def live_consecutive_order_errors(self) -> int:
        return self._live_consecutive_order_errors

    @property
    def live_successful_fills_count(self) -> int:
        return self._live_successful_fills_count

    @property
    def live_fill_cap(self) -> int:
        return self.settings.live_max_fills
