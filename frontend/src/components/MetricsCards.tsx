import type { MetricsSnapshot } from "../types";

interface Props {
  metrics: MetricsSnapshot | null;
}

interface CardDef {
  label: string;
  value: (m: MetricsSnapshot) => string;
  colorize?: (m: MetricsSnapshot) => "positive" | "negative" | "neutral";
}

const CARDS: CardDef[] = [
  {
    label: "Total P&L",
    value: (m) => `$${m.total_profit.toFixed(2)}`,
    colorize: (m) =>
      m.total_profit > 0 ? "positive" : m.total_profit < 0 ? "negative" : "neutral",
  },
  {
    label: "Daily P&L",
    value: (m) => `$${m.daily_pnl.toFixed(2)}`,
    colorize: (m) =>
      m.daily_pnl > 0 ? "positive" : m.daily_pnl < 0 ? "negative" : "neutral",
  },
  {
    label: "Trade Count",
    value: (m) => `${m.trade_count}`,
  },
  {
    label: "Win Rate",
    value: (m) => `${(m.win_rate * 100).toFixed(1)}%`,
  },
  {
    label: "Avg Profit/Trade",
    value: (m) => `$${m.avg_profit_per_trade.toFixed(2)}`,
    colorize: (m) =>
      m.avg_profit_per_trade > 0
        ? "positive"
        : m.avg_profit_per_trade < 0
          ? "negative"
          : "neutral",
  },
  {
    label: "Max Drawdown",
    value: (m) => `$${m.max_drawdown.toFixed(2)}`,
    colorize: (m) => (m.max_drawdown < 0 ? "negative" : "neutral"),
  },
  {
    label: "Detection Rate",
    value: (m) => `${m.detections_per_minute.toFixed(1)}/min`,
  },
  {
    label: "Avg Latency",
    value: (m) => `${m.avg_latency_ms.toFixed(1)}ms`,
  },
];

export function MetricsCards({ metrics }: Props) {
  return (
    <div className="metrics-grid">
      {CARDS.map((card) => {
        const color = metrics && card.colorize ? card.colorize(metrics) : "neutral";
        return (
          <div key={card.label} className="metric-card">
            <div className="metric-label">{card.label}</div>
            <div className={`metric-value ${color}`}>
              {metrics ? card.value(metrics) : "--"}
            </div>
          </div>
        );
      })}
    </div>
  );
}
