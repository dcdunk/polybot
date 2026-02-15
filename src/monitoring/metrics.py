from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class BotMetrics:
    """In-process metrics collection for the trading bot.

    Tracks rolling windows of opportunities, executions, and performance.
    """

    # Counters (lifetime)
    opportunities_detected: int = 0
    opportunities_executed: int = 0
    opportunities_rejected: int = 0
    opportunities_failed: int = 0

    # P&L
    total_profit: float = 0.0
    total_cost: float = 0.0

    # Rolling window (last 60 entries)
    _detection_times: deque[float] = field(
        default_factory=lambda: deque(maxlen=60)
    )
    _execution_latencies: deque[float] = field(
        default_factory=lambda: deque(maxlen=60)
    )
    _profits: deque[float] = field(default_factory=lambda: deque(maxlen=100))

    # Timing
    started_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    last_opportunity_at: datetime | None = None
    last_execution_at: datetime | None = None

    def record_detection(self) -> None:
        self.opportunities_detected += 1
        self._detection_times.append(time.monotonic())
        self.last_opportunity_at = datetime.now(timezone.utc)

    def record_execution(
        self, profit: float, cost: float, latency_ms: float, *, defer_profit: bool = False,
    ) -> None:
        self.opportunities_executed += 1
        self.total_profit += profit
        self.total_cost += cost
        self._execution_latencies.append(latency_ms)
        if not defer_profit:
            self._profits.append(profit)
        self.last_execution_at = datetime.now(timezone.utc)

    def record_position_close(self, realized_pnl: float) -> None:
        """Record a closed position's realized P&L."""
        self.total_profit += realized_pnl
        self._profits.append(realized_pnl)

    def record_rejection(self) -> None:
        self.opportunities_rejected += 1

    def record_failure(self) -> None:
        self.opportunities_failed += 1

    @property
    def detections_per_minute(self) -> float:
        """Rolling rate of detections per minute."""
        if len(self._detection_times) < 2:
            return 0.0
        elapsed = self._detection_times[-1] - self._detection_times[0]
        if elapsed <= 0:
            return 0.0
        return (len(self._detection_times) - 1) / elapsed * 60

    @property
    def avg_latency_ms(self) -> float:
        if not self._execution_latencies:
            return 0.0
        return sum(self._execution_latencies) / len(self._execution_latencies)

    @property
    def success_rate(self) -> float:
        total = self.opportunities_executed + self.opportunities_failed
        if total == 0:
            return 0.0
        return self.opportunities_executed / total * 100

    @property
    def avg_profit(self) -> float:
        if not self._profits:
            return 0.0
        return sum(self._profits) / len(self._profits)

    @property
    def uptime_seconds(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds()

    def summary(self) -> str:
        """Return a formatted summary of current metrics."""
        uptime_min = self.uptime_seconds / 60
        return (
            f"Uptime: {uptime_min:.1f}m | "
            f"Detected: {self.opportunities_detected} | "
            f"Executed: {self.opportunities_executed} | "
            f"Rejected: {self.opportunities_rejected} | "
            f"Failed: {self.opportunities_failed} | "
            f"P&L: ${self.total_profit:.2f} | "
            f"Rate: {self.detections_per_minute:.1f}/min | "
            f"Avg latency: {self.avg_latency_ms:.1f}ms"
        )
