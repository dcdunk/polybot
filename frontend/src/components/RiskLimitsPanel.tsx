import type { BotStatus, MetricsSnapshot } from "../types";

interface RiskLimitsPanelProps {
  metrics: MetricsSnapshot | null;
  status: BotStatus | null;
}

function fmtCurrency(value: number): string {
  return `$${value.toFixed(2)}`;
}

function formatRunState(status: BotStatus | null): string {
  if (!status) {
    return "--";
  }
  return status.trading_enabled ? "Trading Enabled" : "Trading Stopped";
}

export function RiskLimitsPanel({ metrics, status }: RiskLimitsPanelProps) {
  const liveFillLabel = metrics
    ? metrics.live_fill_cap > 0
      ? `${metrics.live_successful_fills_count} / ${metrics.live_fill_cap}`
      : `${metrics.live_successful_fills_count}`
    : "--";

  const rows = [
    ["State", formatRunState(status)],
    ["Kill Switch", status?.kill_switch_engaged ? status.kill_switch_reason : "Clear"],
    ["Live Fills", liveFillLabel],
    ["Exposure", metrics ? fmtCurrency(metrics.total_exposure) : "--"],
    ["Daily P&L", metrics ? fmtCurrency(metrics.daily_pnl) : "--"],
    ["Unrealized P&L", metrics ? fmtCurrency(metrics.unrealized_pnl) : "--"],
    ["Max Drawdown", metrics ? fmtCurrency(metrics.max_drawdown) : "--"],
    ["Open Positions", metrics ? `${metrics.open_positions}` : "--"],
  ];

  return (
    <div className="kv-table">
      {rows.map(([label, value]) => (
        <div key={label} className="kv-row">
          <span className="kv-label">{label}</span>
          <span className={`kv-value ${label.includes("P&L") && String(value).startsWith("$-") ? "negative" : ""}`}>
            {value}
          </span>
        </div>
      ))}
    </div>
  );
}
