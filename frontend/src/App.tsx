import { useWebSocket } from "./hooks/useWebSocket";
import { StatusBar } from "./components/StatusBar";
import { PnLChart } from "./components/PnLChart";
import { StrategyControls } from "./components/StrategyControls";
import { TradeTable } from "./components/TradeTable";
import { Shell } from "./components/dashboard/Shell";
import { Grid } from "./components/dashboard/Grid";
import { Panel } from "./components/dashboard/Panel";
import { PositionsPanel } from "./components/PositionsPanel";
import { AccountCorePanel } from "./components/AccountCorePanel";
import { ExecutionSnapshotPanel } from "./components/ExecutionSnapshotPanel";
import { RiskLimitsPanel } from "./components/RiskLimitsPanel";

const WS_URL =
  import.meta.env.MODE === "development"
    ? `ws://${window.location.hostname}:8080/ws`
    : `ws://${window.location.host}/ws`;

function App() {
  const { metrics, trades, status, connected, positions } = useWebSocket(WS_URL);

  return (
    <Shell topBar={<StatusBar status={status} connected={connected} />}>
      <Grid>
        <Panel title="Account + Core Stats" className="area-account">
          <AccountCorePanel metrics={metrics} status={status} />
        </Panel>

        <Panel title="Positions" rightLabel={`${positions.length}`} className="area-positions">
          <PositionsPanel positions={positions} />
        </Panel>

        <Panel title="Runtime Controls" className="area-controls">
          <StrategyControls embedded />
        </Panel>

        <Panel title="Portfolio Performance" className="area-performance">
          <PnLChart trades={trades} embedded />
        </Panel>

        <Panel title="Execution Snapshot" className="area-execution">
          <ExecutionSnapshotPanel metrics={metrics} />
        </Panel>

        <Panel title="Activity Feed" rightLabel="Live" className="area-activity">
          <TradeTable trades={trades} embedded limit={12} />
        </Panel>

        <Panel title="Risk and Limits" className="area-risk">
          <RiskLimitsPanel metrics={metrics} status={status} />
        </Panel>
      </Grid>
    </Shell>
  );
}

export default App;
