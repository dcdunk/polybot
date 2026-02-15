import type { TradeRecord } from "../types";

interface Props {
  trades: TradeRecord[];
  embedded?: boolean;
  limit?: number;
}

export function TradeTable({ trades, embedded = false, limit }: Props) {
  const displayedTrades = typeof limit === "number" ? trades.slice(0, limit) : trades;

  return (
    <div className={embedded ? "table-container embedded" : "table-container"}>
      {!embedded && <h3 className="section-title">Trade History</h3>}
      <div className="table-scroll">
        <table className="trade-table">
          <thead>
            <tr>
              <th>Time</th>
              <th>ID</th>
              <th>Type</th>
              <th>Mode</th>
              <th>Order</th>
              <th>Profit</th>
              <th>Cost</th>
              <th>Slippage</th>
              <th>Latency</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {displayedTrades.length === 0 ? (
              <tr>
                <td colSpan={10} className="table-empty">
                  No trades yet
                </td>
              </tr>
            ) : (
              displayedTrades.map((t, i) => (
                <tr key={`${t.opportunity_id}-${i}`} className={!t.success ? "row-failed" : ""}>
                  <td>{new Date(t.timestamp).toLocaleTimeString()}</td>
                  <td className="mono">{t.opportunity_id.slice(0, 8)}</td>
                  <td>{t.type.replace("_", " ")}</td>
                  <td className="mono">{(t.execution_mode ?? "paper").toUpperCase()}</td>
                  <td className="mono">{t.order_id ? t.order_id.slice(0, 8) : "--"}</td>
                  <td className={t.actual_profit >= 0 ? "positive" : "negative"}>
                    ${t.actual_profit.toFixed(2)}
                  </td>
                  <td>${t.actual_cost.toFixed(2)}</td>
                  <td>${t.slippage.toFixed(3)}</td>
                  <td>{t.latency_ms.toFixed(1)}ms</td>
                  <td>
                    <span className={`badge-sm ${t.success ? "badge-success" : "badge-fail"}`}>
                      {t.success ? "OK" : "FAIL"}
                    </span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
