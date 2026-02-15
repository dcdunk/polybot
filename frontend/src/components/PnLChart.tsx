import {
  Area,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceLine,
  ResponsiveContainer,
} from "recharts";
import type { TradeRecord } from "../types";

interface Props {
  trades: TradeRecord[];
  embedded?: boolean;
}

interface ChartPoint {
  index: number;
  time: string;
  cumulativePnl: number;
}

export function PnLChart({ trades, embedded = false }: Props) {
  if (trades.length === 0) {
    return (
      <div className={embedded ? "chart-embedded" : "chart-container"}>
        {!embedded && <h3 className="section-title">Cumulative P&L</h3>}
        <div className="chart-empty">No trades yet</div>
      </div>
    );
  }

  // Trades come newest-first from the hook, reverse to chronological
  const chronological = [...trades].reverse();
  let cumulative = 0;
  const data: ChartPoint[] = chronological.map((t, i) => {
    cumulative += t.actual_profit;
    return {
      index: i + 1,
      time: new Date(t.timestamp).toLocaleTimeString(),
      cumulativePnl: parseFloat(cumulative.toFixed(2)),
    };
  });

  const minPnl = Math.min(0, ...data.map((d) => d.cumulativePnl));
  const maxPnl = Math.max(0, ...data.map((d) => d.cumulativePnl));
  const padding = Math.max(Math.abs(maxPnl - minPnl) * 0.1, 1);

  return (
    <div className={embedded ? "chart-embedded" : "chart-container"}>
      {!embedded && <h3 className="section-title">Cumulative P&L</h3>}
      <ResponsiveContainer width="100%" height={300}>
        <LineChart data={data} margin={{ top: 10, right: 30, left: 10, bottom: 5 }}>
          <defs>
            <linearGradient id="pnlFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#63d7a3" stopOpacity={0.26} />
              <stop offset="100%" stopColor="#63d7a3" stopOpacity={0.03} />
            </linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="2 4" stroke="rgba(91, 103, 135, 0.22)" />
          <XAxis
            dataKey="time"
            stroke="#73809e"
            fontSize={10}
            tick={{ fill: "#73809e" }}
          />
          <YAxis
            stroke="#73809e"
            fontSize={10}
            tick={{ fill: "#73809e" }}
            domain={[minPnl - padding, maxPnl + padding]}
            tickFormatter={(v: number) => `$${v}`}
          />
          <Tooltip
            contentStyle={{
              backgroundColor: "#090d16",
              border: "1px solid #242d42",
              borderRadius: "6px",
              color: "#cad3e7",
            }}
            formatter={(value: number) => [`$${value.toFixed(2)}`, "P&L"]}
          />
          <ReferenceLine y={0} stroke="rgba(117, 131, 161, 0.45)" strokeDasharray="3 3" />
          <Area
            type="monotone"
            dataKey="cumulativePnl"
            stroke="none"
            fill="url(#pnlFill)"
          />
          <Line
            type="monotone"
            dataKey="cumulativePnl"
            stroke="#63d7a3"
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 3, stroke: "#63d7a3", fill: "#63d7a3" }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
