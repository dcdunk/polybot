from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.core.models import ArbitrageOpportunity, ExecutionResult

logger = logging.getLogger(__name__)


@dataclass
class TradeRecord:
    """A single trade record for the journal."""

    timestamp: str
    opportunity_id: str
    type: str
    condition_id: str
    expected_profit: float
    expected_cost: float
    actual_cost: float
    actual_profit: float
    slippage: float
    latency_ms: float
    success: bool
    error: str = ""
    execution_mode: str = "paper"
    order_id: str | None = None
    venue: str = "simulated"
    fill_price: float | None = None
    fill_size: float | None = None


class PnLTracker:
    """Tracks paper P&L and maintains a trade journal.

    Writes each trade to a JSON-lines file for later analysis.
    """

    def __init__(self, journal_dir: str = "trades/") -> None:
        self._journal_dir = Path(journal_dir)
        self._journal_dir.mkdir(parents=True, exist_ok=True)

        # Daily journal file
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._journal_path = self._journal_dir / f"trades_{today}.jsonl"

        # Running totals
        self.total_profit = 0.0
        self.total_cost = 0.0
        self.trade_count = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self._max_drawdown = 0.0
        self._peak_pnl = 0.0

    def record_trade(
        self,
        opportunity: ArbitrageOpportunity,
        result: ExecutionResult,
    ) -> None:
        """Record a completed trade to the journal and update running totals."""
        record = TradeRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            opportunity_id=opportunity.id,
            type=opportunity.type.value,
            condition_id=opportunity.condition_id,
            expected_profit=opportunity.expected_profit,
            expected_cost=opportunity.expected_cost,
            actual_cost=result.total_cost,
            actual_profit=result.realized_profit,
            slippage=result.slippage,
            latency_ms=result.latency_ms,
            success=result.success,
            error=result.error,
            execution_mode=result.execution_mode,
            order_id=result.order_id,
            venue=result.venue,
            fill_price=result.fill_price,
            fill_size=result.fill_size,
        )

        # Update running totals
        if result.success:
            self.total_profit += result.realized_profit
            self.total_cost += result.total_cost
            self.trade_count += 1

            if result.realized_profit > 0:
                self.winning_trades += 1
            else:
                self.losing_trades += 1

            # Track drawdown
            if self.total_profit > self._peak_pnl:
                self._peak_pnl = self.total_profit
            drawdown = self._peak_pnl - self.total_profit
            if drawdown > self._max_drawdown:
                self._max_drawdown = drawdown

        # Write to journal
        self._write_record(record)

        logger.info(
            "Trade recorded: %s | profit=$%.2f | running P&L=$%.2f | "
            "trades=%d (W:%d/L:%d)",
            record.opportunity_id,
            record.actual_profit,
            self.total_profit,
            self.trade_count,
            self.winning_trades,
            self.losing_trades,
        )

    def record_position_close(self, position: Any) -> None:
        """Record a closed position from the PositionManager.

        Updates running totals and writes to journal, similar to
        record_trade() but sourced from position data instead of
        execution results.
        """
        record = TradeRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            opportunity_id=position.id,
            type=position.type.value,
            condition_id=position.condition_id,
            expected_profit=0.0,  # not tracked at position level
            expected_cost=position.entry_cost,
            actual_cost=position.entry_cost,
            actual_profit=position.realized_pnl,
            slippage=0.0,
            latency_ms=0.0,
            success=True,
            error="",
            execution_mode=getattr(position, "execution_mode", "paper"),
            order_id=getattr(position, "entry_order_id", None),
            venue=getattr(position, "venue", "simulated"),
            fill_price=position.exit_price if position.exit_price > 0 else None,
            fill_size=position.size,
        )

        # Update running totals
        self.total_profit += position.realized_pnl
        self.total_cost += position.entry_cost
        self.trade_count += 1

        if position.realized_pnl > 0:
            self.winning_trades += 1
        else:
            self.losing_trades += 1

        # Track drawdown
        if self.total_profit > self._peak_pnl:
            self._peak_pnl = self.total_profit
        drawdown = self._peak_pnl - self.total_profit
        if drawdown > self._max_drawdown:
            self._max_drawdown = drawdown

        # Write to journal
        self._write_record(record)

        logger.info(
            "Position closed: %s | status=%s | profit=$%.2f | running P&L=$%.2f | "
            "trades=%d (W:%d/L:%d)",
            record.opportunity_id,
            position.status.value,
            record.actual_profit,
            self.total_profit,
            self.trade_count,
            self.winning_trades,
            self.losing_trades,
        )

    def _write_record(self, record: TradeRecord) -> None:
        """Append a trade record to the journal file."""
        try:
            with open(self._journal_path, "a") as f:
                f.write(json.dumps(asdict(record)) + "\n")
        except OSError:
            logger.exception("Failed to write trade record to journal")

    @property
    def win_rate(self) -> float:
        if self.trade_count == 0:
            return 0.0
        return self.winning_trades / self.trade_count * 100

    @property
    def max_drawdown(self) -> float:
        return self._max_drawdown

    @property
    def avg_profit_per_trade(self) -> float:
        if self.trade_count == 0:
            return 0.0
        return self.total_profit / self.trade_count

    def summary(self) -> str:
        """Return a formatted P&L summary."""
        return (
            f"P&L: ${self.total_profit:.2f} | "
            f"Trades: {self.trade_count} | "
            f"Win rate: {self.win_rate:.1f}% | "
            f"Avg profit: ${self.avg_profit_per_trade:.2f} | "
            f"Max drawdown: ${self.max_drawdown:.2f}"
        )
