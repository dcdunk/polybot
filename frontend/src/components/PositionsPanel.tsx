import type { PositionRecord } from "../types";

interface PositionsPanelProps {
  positions: PositionRecord[];
}

function formatPrice(value: number): string {
  return `$${value.toFixed(3)}`;
}

function formatOpenedAt(value: string): string {
  return new Date(value).toLocaleTimeString();
}

export function PositionsPanel({ positions }: PositionsPanelProps) {
  if (positions.length === 0) {
    return <div className="panel-empty">No open positions</div>;
  }

  return (
    <div className="positions-list">
      {positions.map((position) => (
        <article key={position.id} className="positions-item">
          <div className="positions-row">
            <span className="positions-token">{position.token_id}</span>
            <span className={`badge ${position.side === "BUY" ? "badge-running" : "badge-stopped"}`}>
              {position.side}
            </span>
            <span className="positions-type">{position.type.replace(/_/g, " ")}</span>
          </div>
          <div className="positions-metrics">
            <span>Qty {position.size.toFixed(1)}</span>
            <span>Entry {formatPrice(position.entry_price)}</span>
            <span>Now {formatPrice(position.current_price)}</span>
            <span className={position.unrealized_pnl >= 0 ? "positive" : "negative"}>
              UPNL ${position.unrealized_pnl.toFixed(2)}
            </span>
            <span>{formatOpenedAt(position.opened_at)}</span>
          </div>
        </article>
      ))}
    </div>
  );
}
