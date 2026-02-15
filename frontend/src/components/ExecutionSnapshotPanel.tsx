import type { MetricsSnapshot } from "../types";

interface ExecutionSnapshotPanelProps {
  metrics: MetricsSnapshot | null;
}

function fmtCurrency(value: number): string {
  return `$${value.toFixed(2)}`;
}

function fmtPct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

export function ExecutionSnapshotPanel({ metrics }: ExecutionSnapshotPanelProps) {
  const rows = [
    ["Detections/min", metrics ? metrics.detections_per_minute.toFixed(2) : "--"],
    ["Success Rate", metrics ? fmtPct(metrics.success_rate) : "--"],
    ["Avg Latency", metrics ? `${metrics.avg_latency_ms.toFixed(1)}ms` : "--"],
    ["Executed", metrics ? `${metrics.opportunities_executed}` : "--"],
    ["Rejected", metrics ? `${metrics.opportunities_rejected}` : "--"],
    ["Failed", metrics ? `${metrics.opportunities_failed}` : "--"],
    ["Total Cost", metrics ? fmtCurrency(metrics.total_cost) : "--"],
    ["Avg Profit/Trade", metrics ? fmtCurrency(metrics.avg_profit_per_trade) : "--"],
  ];

  return (
    <div className="kv-table">
      {rows.map(([label, value]) => (
        <div key={label} className="kv-row">
          <span className="kv-label">{label}</span>
          <span className="kv-value">{value}</span>
        </div>
      ))}
    </div>
  );
}
