import type { BotStatus, MetricsSnapshot } from "../types";

interface AccountCorePanelProps {
  metrics: MetricsSnapshot | null;
  status: BotStatus | null;
}

function fmtCurrency(value: number): string {
  return `$${value.toFixed(2)}`;
}

function fmtPct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

export function AccountCorePanel({ metrics, status }: AccountCorePanelProps) {
  return (
    <div className="account-panel">
      <div className="account-equity">
        {metrics ? fmtCurrency(metrics.total_cost + metrics.total_profit) : "--"}
      </div>
      <div className="account-row">
        <span className="account-label">Total P&L</span>
        <span
          className={
            metrics
              ? metrics.total_profit > 0
                ? "positive"
                : metrics.total_profit < 0
                  ? "negative"
                  : ""
              : ""
          }
        >
          {metrics ? fmtCurrency(metrics.total_profit) : "--"}
        </span>
      </div>
      <div className="account-row">
        <span className="account-label">Daily P&L</span>
        <span
          className={
            metrics
              ? metrics.daily_pnl > 0
                ? "positive"
                : metrics.daily_pnl < 0
                  ? "negative"
                  : ""
              : ""
          }
        >
          {metrics ? fmtCurrency(metrics.daily_pnl) : "--"}
        </span>
      </div>
      <div className="account-grid">
        <div>
          <div className="tiny-label">Win Rate</div>
          <div className="tiny-value">{metrics ? fmtPct(metrics.win_rate) : "--"}</div>
        </div>
        <div>
          <div className="tiny-label">Trades</div>
          <div className="tiny-value">{metrics ? metrics.trade_count : "--"}</div>
        </div>
        <div>
          <div className="tiny-label">Open Positions</div>
          <div className="tiny-value">{metrics ? metrics.open_positions : "--"}</div>
        </div>
        <div>
          <div className="tiny-label">Market Count</div>
          <div className="tiny-value">{status ? status.market_count : "--"}</div>
        </div>
      </div>
    </div>
  );
}
