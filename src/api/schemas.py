from __future__ import annotations

from pydantic import BaseModel


class BotStatus(BaseModel):
    running: bool
    trading_enabled: bool
    execution_mode: str
    kill_switch_engaged: bool
    kill_switch_reason: str
    market_count: int
    uptime_seconds: float


class MetricsSnapshot(BaseModel):
    opportunities_detected: int
    opportunities_executed: int
    opportunities_rejected: int
    opportunities_failed: int
    total_profit: float
    total_cost: float
    detections_per_minute: float
    avg_latency_ms: float
    success_rate: float
    uptime_seconds: float
    trade_count: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    avg_profit_per_trade: float
    max_drawdown: float
    daily_pnl: float
    total_exposure: float
    open_positions: int
    unrealized_pnl: float
    live_successful_fills_count: int = 0
    live_fill_cap: int = 0


class TradeRecord(BaseModel):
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


class PositionRecord(BaseModel):
    id: str
    type: str
    condition_id: str
    token_id: str
    side: str
    size: float
    entry_price: float
    entry_cost: float
    current_price: float
    unrealized_pnl: float
    opened_at: str
    status: str


class InitialState(BaseModel):
    type: str = "initial_state"
    metrics: MetricsSnapshot
    trades: list[TradeRecord]
    status: BotStatus
    positions: list[PositionRecord]


class MetricsUpdate(BaseModel):
    type: str = "metrics_update"
    metrics: MetricsSnapshot


class NewTrade(BaseModel):
    type: str = "new_trade"
    trade: TradeRecord


class StatusUpdate(BaseModel):
    type: str = "status_update"
    status: BotStatus


class PositionUpdate(BaseModel):
    type: str = "position_update"
    positions: list[PositionRecord]


class PositionClosed(BaseModel):
    type: str = "position_closed"
    position: PositionRecord


class StrategyControl(BaseModel):
    id: str
    name: str
    description: str
    enabled: bool
    available: bool
    unavailable_reason: str = ""
    settlement_type: str
    open_positions: int


class UpdateStrategyRequest(BaseModel):
    enabled: bool
    force_close_open_positions: bool = False


class UpdateStrategyResponse(BaseModel):
    strategy: StrategyControl
    changed: bool
    open_positions_closed: int
    message: str


class BotControlRequest(BaseModel):
    trading_enabled: bool


class BotControlResponse(BaseModel):
    changed: bool
    trading_enabled: bool
    message: str
