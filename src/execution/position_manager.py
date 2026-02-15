"""Position manager for directional (deferred-settle) strategies.

Holds positions open for a configurable period, marks them to market
against live order book midpoints, and closes via take-profit,
stop-loss, or time expiry.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from src.core.enums import ArbitrageType, PositionStatus, Side

if TYPE_CHECKING:
    from config.settings import Settings
    from src.core.events import EventBus
    from src.data.market_store import MarketStore
    from src.monitoring.metrics import BotMetrics
    from src.monitoring.pnl_tracker import PnLTracker
    from src.risk.risk_manager import RiskManager

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """A held position opened by a directional strategy."""

    id: str  # Same as opportunity_id
    type: ArbitrageType
    condition_id: str
    token_id: str
    side: Side  # BUY or SELL
    size: float  # Number of shares
    entry_price: float  # VWAP fill price
    entry_cost: float  # size * entry_price
    opened_at: datetime
    status: PositionStatus = PositionStatus.OPEN
    current_price: float = 0.0  # Latest midpoint price
    unrealized_pnl: float = 0.0
    closed_at: datetime | None = None
    exit_price: float = 0.0
    realized_pnl: float = 0.0
    execution_mode: str = "paper"
    entry_order_id: str | None = None
    venue: str = "simulated"


class PositionManager:
    """Manages open positions for directional strategies.

    Runs a mark-to-market loop that reprices open positions against
    live order book midpoints and checks exit conditions (TP / SL / time).
    """

    # Strategies that require deferred settlement via position tracking.
    # All others (SingleCondition, NegRisk, MarketMaking, ExpiryConvergence,
    # Combinatorial) settle instantly — guaranteed payouts or captured spreads.
    DEFERRED_TYPES: frozenset[ArbitrageType] = frozenset({
        ArbitrageType.MOMENTUM,
        ArbitrageType.COPY_TRADE,
        ArbitrageType.LIQUIDITY_IMBALANCE,
        ArbitrageType.NEWS_DRIVEN,
        ArbitrageType.BTC_5M_ORDERFLOW,
    })

    def __init__(
        self,
        settings: Settings,
        market_store: MarketStore,
        pnl_tracker: PnLTracker,
        metrics: BotMetrics,
        risk_manager: RiskManager,
        event_bus: EventBus,
    ) -> None:
        self.settings = settings
        self.market_store = market_store
        self.pnl_tracker = pnl_tracker
        self.metrics = metrics
        self.risk_manager = risk_manager
        self.event_bus = event_bus

        self._positions: dict[str, Position] = {}
        self._running = False
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    @classmethod
    def is_deferred(cls, arb_type: ArbitrageType) -> bool:
        """Return True if the strategy type needs deferred settlement."""
        return arb_type in cls.DEFERRED_TYPES

    @property
    def open_positions(self) -> list[Position]:
        """Return all currently open positions."""
        return [p for p in self._positions.values() if p.status == PositionStatus.OPEN]

    @property
    def total_unrealized_pnl(self) -> float:
        """Sum of unrealized P&L across all open positions."""
        return sum(p.unrealized_pnl for p in self.open_positions)

    @property
    def open_position_count(self) -> int:
        return len(self.open_positions)

    def count_open_positions_by_type(self, arb_type: ArbitrageType) -> int:
        """Return open position count for one strategy type."""
        return sum(
            1 for pos in self.open_positions
            if pos.type == arb_type
        )

    # ------------------------------------------------------------------
    # Position lifecycle
    # ------------------------------------------------------------------

    def open_position(self, opportunity: Any, execution_result: Any) -> Position:
        """Open a new position from a successful directional execution.

        Uses the first trade's token_id and side, with the executor's
        VWAP fill price as the entry price.
        """
        trade = opportunity.trades[0]
        # VWAP entry price: net_cost / size
        entry_price = execution_result.total_cost / trade.size if trade.size else 0.0

        pos = Position(
            id=opportunity.id,
            type=opportunity.type,
            condition_id=opportunity.condition_id,
            token_id=trade.token_id,
            side=trade.side,
            size=trade.size,
            entry_price=entry_price,
            entry_cost=execution_result.total_cost,
            opened_at=datetime.now(timezone.utc),
            current_price=entry_price,
            execution_mode=execution_result.execution_mode,
            entry_order_id=execution_result.order_id,
            venue=execution_result.venue,
        )
        self._positions[pos.id] = pos

        logger.info(
            "Position opened: %s (%s) | %s %s @ $%.4f | cost=$%.2f",
            pos.id,
            pos.type.value,
            pos.side.value,
            pos.token_id,
            pos.entry_price,
            pos.entry_cost,
        )
        return pos

    def _mark_to_market(self) -> list[Position]:
        """Reprice all open positions and check exit conditions.

        Returns a list of positions that were closed this cycle
        (for async event publishing in the caller).
        """
        closed: list[Position] = []
        now = datetime.now(timezone.utc)

        for pos in list(self.open_positions):
            # Get current midpoint from live order book
            ob = self.market_store.get_orderbook(pos.token_id)
            if ob is None:
                continue

            midpoint = ob.book.midpoint
            if midpoint is None:
                continue

            pos.current_price = midpoint

            # Update unrealized P&L
            if pos.side == Side.BUY:
                pos.unrealized_pnl = (midpoint - pos.entry_price) * pos.size
            else:
                pos.unrealized_pnl = (pos.entry_price - midpoint) * pos.size

            # Check exit conditions
            closed_status = self._check_exit(pos, now)
            if closed_status is not None:
                self._close_position(pos, closed_status)
                closed.append(pos)

        return closed

    def _check_exit(self, pos: Position, now: datetime) -> PositionStatus | None:
        """Check whether a position should be closed.

        Returns the PositionStatus to close with, or None to keep open.
        """
        if pos.entry_cost == 0:
            return None

        pnl_pct = pos.unrealized_pnl / pos.entry_cost

        # Take-profit
        if pnl_pct >= self.settings.position_take_profit_pct:
            return PositionStatus.CLOSED_TP

        # Stop-loss
        if pnl_pct <= -self.settings.position_stop_loss_pct:
            return PositionStatus.CLOSED_SL

        # Time expiry
        hold_seconds = (now - pos.opened_at).total_seconds()
        if hold_seconds >= self.settings.position_hold_seconds:
            return PositionStatus.CLOSED_TIME

        return None

    def _close_position(self, pos: Position, status: PositionStatus) -> None:
        """Close a position and record realized P&L.

        Note: event publishing is handled by the caller (async run loop).
        """
        pos.status = status
        pos.closed_at = datetime.now(timezone.utc)
        pos.exit_price = pos.current_price
        pos.realized_pnl = pos.unrealized_pnl

        # Update P&L tracker (trade journal, win/loss counts)
        self.pnl_tracker.record_position_close(pos)

        # Update metrics
        self.metrics.record_position_close(pos.realized_pnl)

        # Update risk manager with realized P&L
        self.risk_manager.record_execution(
            condition_id=pos.condition_id,
            cost=0.0,  # cost already recorded at open
            pnl=pos.realized_pnl,
        )

        logger.info(
            "Position closed: %s (%s) | status=%s | pnl=$%.4f | "
            "entry=$%.4f | exit=$%.4f | held=%.1fs",
            pos.id,
            pos.type.value,
            status.value,
            pos.realized_pnl,
            pos.entry_price,
            pos.exit_price,
            (pos.closed_at - pos.opened_at).total_seconds(),
        )

    # ------------------------------------------------------------------
    # Async task
    # ------------------------------------------------------------------

    async def close_positions_by_strategy(
        self,
        arb_type: ArbitrageType,
    ) -> tuple[int, float]:
        """Force-close open positions for one strategy type.

        Returns:
            (closed_count, realized_pnl_sum)
        """
        matching = [
            pos for pos in self.open_positions
            if pos.type == arb_type
        ]
        if not matching:
            return 0, 0.0

        total_realized = 0.0
        for pos in matching:
            ob = self.market_store.get_orderbook(pos.token_id)
            if ob is not None:
                midpoint = ob.book.midpoint
                if midpoint is not None:
                    pos.current_price = midpoint
                    if pos.side == Side.BUY:
                        pos.unrealized_pnl = (midpoint - pos.entry_price) * pos.size
                    else:
                        pos.unrealized_pnl = (pos.entry_price - midpoint) * pos.size

            self._close_position(pos, PositionStatus.CLOSED_MANUAL)
            total_realized += pos.realized_pnl
            await self.event_bus.publish("position_closed", {"position": pos})

        logger.info(
            "Force-closed %d %s positions | realized_pnl=$%.2f",
            len(matching),
            arb_type.value,
            total_realized,
        )
        return len(matching), total_realized

    async def run(self) -> None:
        """Mark-to-market loop — runs as an asyncio task."""
        self._running = True
        logger.info(
            "Position manager started (interval=%.1fs, TP=%.1f%%, SL=%.1f%%, hold=%ds)",
            self.settings.position_mtm_interval,
            self.settings.position_take_profit_pct * 100,
            self.settings.position_stop_loss_pct * 100,
            int(self.settings.position_hold_seconds),
        )

        while self._running:
            try:
                newly_closed = self._mark_to_market()

                # Publish events for closed positions (async)
                for pos in newly_closed:
                    await self.event_bus.publish("position_closed", {
                        "position": pos,
                    })

                # Publish periodic position update if there are open positions
                if self.open_positions:
                    await self.event_bus.publish("position_update", {
                        "positions": self.open_positions,
                    })

            except Exception:
                logger.exception("Error in mark-to-market cycle")

            await asyncio.sleep(self.settings.position_mtm_interval)

    async def stop(self) -> None:
        """Close all remaining open positions and stop the MTM loop."""
        self._running = False

        # Close remaining positions as CLOSED_MANUAL
        remaining = list(self.open_positions)
        for pos in remaining:
            # One final mark-to-market before closing
            ob = self.market_store.get_orderbook(pos.token_id)
            if ob is not None:
                midpoint = ob.book.midpoint
                if midpoint is not None:
                    pos.current_price = midpoint
                    if pos.side == Side.BUY:
                        pos.unrealized_pnl = (midpoint - pos.entry_price) * pos.size
                    else:
                        pos.unrealized_pnl = (pos.entry_price - midpoint) * pos.size

            self._close_position(pos, PositionStatus.CLOSED_MANUAL)
            await self.event_bus.publish("position_closed", {"position": pos})

        if remaining:
            logger.info(
                "Closed %d remaining positions on shutdown (total realized P&L: $%.2f)",
                len(remaining),
                sum(p.realized_pnl for p in remaining),
            )
