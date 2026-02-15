import { useCallback, useEffect, useRef, useState } from "react";
import type { DashboardState, ServerMessage } from "../types";

const INITIAL_STATE: DashboardState = {
  metrics: null,
  trades: [],
  status: null,
  positions: [],
  connected: false,
};

const MAX_RECONNECT_DELAY = 30_000;

export function useWebSocket(url: string): DashboardState {
  const [state, setState] = useState<DashboardState>(INITIAL_STATE);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectDelay = useRef(1000);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout>>();

  const connect = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) return;

    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onopen = () => {
      reconnectDelay.current = 1000;
      setState((prev) => ({ ...prev, connected: true }));
    };

    ws.onclose = () => {
      setState((prev) => ({ ...prev, connected: false }));
      // Reconnect with exponential backoff
      reconnectTimer.current = setTimeout(() => {
        reconnectDelay.current = Math.min(
          reconnectDelay.current * 2,
          MAX_RECONNECT_DELAY
        );
        connect();
      }, reconnectDelay.current);
    };

    ws.onerror = () => {
      ws.close();
    };

    ws.onmessage = (event) => {
      try {
        const msg: ServerMessage = JSON.parse(event.data);

        switch (msg.type) {
          case "initial_state":
            setState({
              metrics: msg.metrics,
              trades: msg.trades,
              status: msg.status,
              positions: msg.positions,
              connected: true,
            });
            break;

          case "metrics_update":
            setState((prev) => ({ ...prev, metrics: msg.metrics }));
            break;

          case "new_trade":
            setState((prev) => ({
              ...prev,
              trades: [msg.trade, ...prev.trades].slice(0, 500),
            }));
            break;

          case "status_update":
            setState((prev) => ({ ...prev, status: msg.status }));
            break;

          case "position_update":
            setState((prev) => ({ ...prev, positions: msg.positions }));
            break;

          case "position_closed":
            setState((prev) => ({
              ...prev,
              positions: prev.positions.filter((p) => p.id !== msg.position.id),
            }));
            break;
        }
      } catch {
        // Ignore malformed messages
      }
    };
  }, [url]);

  useEffect(() => {
    connect();
    return () => {
      clearTimeout(reconnectTimer.current);
      wsRef.current?.close();
    };
  }, [connect]);

  return state;
}
