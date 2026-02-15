export interface BotStatus {
  running: boolean;
  trading_enabled: boolean;
  execution_mode: string;
  kill_switch_engaged: boolean;
  kill_switch_reason: string;
  market_count: number;
  uptime_seconds: number;
}

export interface MetricsSnapshot {
  opportunities_detected: number;
  opportunities_executed: number;
  opportunities_rejected: number;
  opportunities_failed: number;
  total_profit: number;
  total_cost: number;
  detections_per_minute: number;
  avg_latency_ms: number;
  success_rate: number;
  uptime_seconds: number;
  trade_count: number;
  winning_trades: number;
  losing_trades: number;
  win_rate: number;
  avg_profit_per_trade: number;
  max_drawdown: number;
  daily_pnl: number;
  total_exposure: number;
  open_positions: number;
  unrealized_pnl: number;
  live_successful_fills_count: number;
  live_fill_cap: number;
}

export interface TradeRecord {
  timestamp: string;
  opportunity_id: string;
  type: string;
  condition_id: string;
  expected_profit: number;
  expected_cost: number;
  actual_cost: number;
  actual_profit: number;
  slippage: number;
  latency_ms: number;
  success: boolean;
  error: string;
  execution_mode?: string;
  order_id?: string | null;
  venue?: string;
  fill_price?: number | null;
  fill_size?: number | null;
}

export interface InitialStateMessage {
  type: "initial_state";
  metrics: MetricsSnapshot;
  trades: TradeRecord[];
  status: BotStatus;
  positions: PositionRecord[];
}

export interface MetricsUpdateMessage {
  type: "metrics_update";
  metrics: MetricsSnapshot;
}

export interface NewTradeMessage {
  type: "new_trade";
  trade: TradeRecord;
}

export interface StatusUpdateMessage {
  type: "status_update";
  status: BotStatus;
}

export interface PositionRecord {
  id: string;
  type: string;
  condition_id: string;
  token_id: string;
  side: string;
  size: number;
  entry_price: number;
  entry_cost: number;
  current_price: number;
  unrealized_pnl: number;
  opened_at: string;
  status: string;
}

export interface PositionUpdateMessage {
  type: "position_update";
  positions: PositionRecord[];
}

export interface PositionClosedMessage {
  type: "position_closed";
  position: PositionRecord;
}

export type ServerMessage =
  | InitialStateMessage
  | MetricsUpdateMessage
  | NewTradeMessage
  | StatusUpdateMessage
  | PositionUpdateMessage
  | PositionClosedMessage;

export interface DashboardState {
  metrics: MetricsSnapshot | null;
  trades: TradeRecord[];
  status: BotStatus | null;
  positions: PositionRecord[];
  connected: boolean;
}

export interface StrategyControl {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  available: boolean;
  unavailable_reason: string;
  settlement_type: "instant" | "deferred" | string;
  open_positions: number;
}

export interface UpdateStrategyResponse {
  strategy: StrategyControl;
  changed: boolean;
  open_positions_closed: number;
  message: string;
}

export interface BotControlResponse {
  changed: boolean;
  trading_enabled: boolean;
  message: string;
}
