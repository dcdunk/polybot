import { useEffect, useMemo, useState } from "react";
import type { BotControlResponse, BotStatus } from "../types";

const API_BASE =
  import.meta.env.MODE === "development"
    ? `http://${window.location.hostname}:8080`
    : "";

const BOT_CONTROL_URL = `${API_BASE}/api/bot/control`;

interface Props {
  status: BotStatus | null;
  connected: boolean;
}

function formatUptime(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  return `${h}h ${m}m ${s}s`;
}

export function StatusBar({ status, connected }: Props) {
  const [pending, setPending] = useState<boolean>(false);
  const [overrideTradingEnabled, setOverrideTradingEnabled] = useState<boolean | null>(null);
  const [controlMessage, setControlMessage] = useState<string>("");

  useEffect(() => {
    setOverrideTradingEnabled(null);
  }, [status?.trading_enabled]);

  const tradingEnabled = useMemo(() => {
    if (overrideTradingEnabled !== null) {
      return overrideTradingEnabled;
    }
    return status?.trading_enabled ?? true;
  }, [overrideTradingEnabled, status?.trading_enabled]);

  const toggleTrading = async () => {
    if (!status) {
      return;
    }

    const nextEnabled = !tradingEnabled;
    setPending(true);
    setControlMessage("");
    setOverrideTradingEnabled(nextEnabled);

    try {
      const response = await fetch(BOT_CONTROL_URL, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ trading_enabled: nextEnabled }),
      });
      const payload = (await response.json().catch(() => ({}))) as Partial<BotControlResponse>;
      if (!response.ok) {
        throw new Error(
          typeof payload.message === "string"
            ? payload.message
            : `Failed to update trading state (${response.status})`
        );
      }
      setOverrideTradingEnabled(payload.trading_enabled ?? nextEnabled);
      if (typeof payload.message === "string") {
        setControlMessage(payload.message);
      }
    } catch (error) {
      setOverrideTradingEnabled(status.trading_enabled);
      setControlMessage(
        error instanceof Error ? error.message : "Failed to update trading state"
      );
    } finally {
      setPending(false);
    }
  };

  return (
    <header className="status-bar">
      <div className="status-row status-bar-left">
        <span className={`connection-dot ${connected ? "connected" : "disconnected"}`} />
        <span className="status-label">{connected ? "Connected" : "Disconnected"}</span>
        {status && (
          <>
            <span className={`badge ${status.running ? "badge-running" : "badge-stopped"}`}>
              {status.running ? "Running" : "Stopped"}
            </span>
            <span className={`badge ${tradingEnabled ? "badge-running" : "badge-stopped"}`}>
              {tradingEnabled ? "Trading On" : "Trading Off"}
            </span>
            <span className={`badge ${status.execution_mode === "PAPER" ? "badge-paper" : "badge-live"}`}>
              {status.execution_mode}
            </span>
          </>
        )}
      </div>
      <div className="status-row status-bar-right">
        {status && (
          <>
            <span className="status-detail">
              Markets: {status.market_count}
            </span>
            <span className="status-detail">
              Uptime: {formatUptime(status.uptime_seconds)}
            </span>
          </>
        )}
        {status?.kill_switch_engaged && (
          <span className="badge badge-kill">
            KILL SWITCH: {status.kill_switch_reason}
          </span>
        )}
        {status && (
          <button
            className="strategy-btn"
            onClick={() => void toggleTrading()}
            disabled={pending || !connected}
          >
            {tradingEnabled ? "Stop Trading" : "Start Trading"}
          </button>
        )}
      </div>
      <div className="status-row status-bar-notes">
        {!tradingEnabled && (
          <div className="status-note">Trading stopped. Position management remains active.</div>
        )}
        {controlMessage && <div className="status-note">{controlMessage}</div>}
      </div>
    </header>
  );
}
