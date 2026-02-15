import { useCallback, useEffect, useMemo, useState } from "react";
import { getApiBase } from "../config/runtime";
import type { StrategyControl, UpdateStrategyResponse } from "../types";

const STRATEGIES_URL = `${getApiBase()}/api/strategies`;

interface ApiErrorDetail {
  message?: string;
  open_positions?: number;
  requires_force_close?: boolean;
}

interface ForceCloseModalState {
  strategyId: string;
  strategyName: string;
  openPositions: number;
}

function isDeferredStrategy(strategy: StrategyControl): boolean {
  return strategy.settlement_type === "deferred";
}

export function StrategyControls({ embedded = false }: { embedded?: boolean }) {
  const [strategies, setStrategies] = useState<StrategyControl[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [controlsError, setControlsError] = useState<string>("");
  const [pendingIds, setPendingIds] = useState<Set<string>>(new Set());
  const [rowMessages, setRowMessages] = useState<Record<string, string>>({});
  const [forceCloseModal, setForceCloseModal] =
    useState<ForceCloseModalState | null>(null);

  const grouped = useMemo(() => {
    const instant = strategies.filter((s) => s.settlement_type === "instant");
    const deferred = strategies.filter((s) => s.settlement_type === "deferred");
    return { instant, deferred };
  }, [strategies]);

  const setPending = useCallback((strategyId: string, value: boolean) => {
    setPendingIds((prev) => {
      const next = new Set(prev);
      if (value) {
        next.add(strategyId);
      } else {
        next.delete(strategyId);
      }
      return next;
    });
  }, []);

  const setMessage = useCallback((strategyId: string, message: string) => {
    setRowMessages((prev) => ({ ...prev, [strategyId]: message }));
  }, []);

  const loadStrategies = useCallback(async () => {
    setLoading(true);
    setControlsError("");
    try {
      const response = await fetch(STRATEGIES_URL);
      if (!response.ok) {
        throw new Error(`Failed to load strategies (${response.status})`);
      }
      const payload = (await response.json()) as StrategyControl[];
      setStrategies(payload);
    } catch (error) {
      setControlsError(error instanceof Error ? error.message : "Failed to load strategies");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStrategies();
  }, [loadStrategies]);

  const callToggleApi = useCallback(
    async (
      strategyId: string,
      enabled: boolean,
      forceCloseOpenPositions: boolean
    ): Promise<UpdateStrategyResponse> => {
      const response = await fetch(`${STRATEGIES_URL}/${strategyId}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          enabled,
          force_close_open_positions: forceCloseOpenPositions,
        }),
      });

      const payload = await response.json().catch(() => ({}));

      if (!response.ok) {
        const detail = (payload?.detail ?? payload) as ApiErrorDetail;
        const message = detail.message || `Request failed (${response.status})`;
        const error = new Error(message) as Error & {
          status?: number;
          detail?: ApiErrorDetail;
        };
        error.status = response.status;
        error.detail = detail;
        throw error;
      }

      return payload as UpdateStrategyResponse;
    },
    []
  );

  const applyStrategyUpdate = useCallback(
    (updated: StrategyControl) => {
      setStrategies((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    },
    []
  );

  const handleToggle = useCallback(
    async (strategy: StrategyControl, nextEnabled: boolean) => {
      if (!strategy.available && nextEnabled) {
        setMessage(strategy.id, strategy.unavailable_reason || "Strategy unavailable");
        return;
      }

      const previousEnabled = strategy.enabled;
      setPending(strategy.id, true);
      setControlsError("");

      setStrategies((prev) =>
        prev.map((s) => (s.id === strategy.id ? { ...s, enabled: nextEnabled } : s))
      );

      try {
        const result = await callToggleApi(strategy.id, nextEnabled, false);
        applyStrategyUpdate(result.strategy);
        setMessage(strategy.id, result.message);
      } catch (error) {
        setStrategies((prev) =>
          prev.map((row) =>
            row.id === strategy.id ? { ...row, enabled: previousEnabled } : row
          )
        );

        const err = error as Error & { status?: number; detail?: ApiErrorDetail };
        const detail = err.detail;

        if (
          err.status === 409 &&
          detail?.requires_force_close &&
          !nextEnabled
        ) {
          setForceCloseModal({
            strategyId: strategy.id,
            strategyName: strategy.name,
            openPositions: detail.open_positions || strategy.open_positions,
          });
          setMessage(strategy.id, detail.message || "Open positions must be closed first");
        } else {
          setMessage(strategy.id, err.message || "Failed to update strategy");
        }
      } finally {
        setPending(strategy.id, false);
      }
    },
    [
      applyStrategyUpdate,
      callToggleApi,
      setMessage,
      setPending,
    ]
  );

  const forceCloseAndDisable = useCallback(async () => {
    if (!forceCloseModal) {
      return;
    }

    const strategyId = forceCloseModal.strategyId;
    setPending(strategyId, true);
    try {
      const result = await callToggleApi(strategyId, false, true);
      applyStrategyUpdate(result.strategy);
      setMessage(strategyId, result.message);
      setForceCloseModal(null);
    } catch (error) {
      const err = error as Error;
      setMessage(strategyId, err.message || "Failed to force close positions");
    } finally {
      setPending(strategyId, false);
    }
  }, [applyStrategyUpdate, callToggleApi, forceCloseModal, setMessage, setPending]);

  const cancelForceClose = useCallback(() => {
    if (forceCloseModal) {
      setMessage(forceCloseModal.strategyId, "Disable canceled");
    }
    setForceCloseModal(null);
  }, [forceCloseModal, setMessage]);

  return (
    <>
      <section className={`strategy-controls-container ${embedded ? "embedded" : ""}`}>
        {!embedded && (
          <div className="strategy-controls-header">
            <h3 className="section-title">Strategy Controls</h3>
          </div>
        )}

        {controlsError && <div className="strategy-global-error">{controlsError}</div>}

        {loading ? (
          <div className="strategy-loading">Loading strategies...</div>
        ) : (
          <>
            <StrategyGroup
              title="Instant Settlement"
              strategies={grouped.instant}
              onToggle={handleToggle}
              pendingIds={pendingIds}
              rowMessages={rowMessages}
            />
            <StrategyGroup
              title="Deferred Settlement"
              strategies={grouped.deferred}
              onToggle={handleToggle}
              pendingIds={pendingIds}
              rowMessages={rowMessages}
            />
          </>
        )}
      </section>

      {forceCloseModal && (
        <div className="strategy-modal-backdrop">
          <div className="strategy-modal">
            <h4>Open Positions Detected</h4>
            <p>
              {forceCloseModal.strategyName} has {forceCloseModal.openPositions} open
              position(s). Choose one action.
            </p>
            <div className="strategy-modal-actions">
              <button
                className="strategy-btn strategy-btn-danger"
                onClick={forceCloseAndDisable}
                disabled={pendingIds.has(forceCloseModal.strategyId)}
              >
                Force Close And Disable
              </button>
              <button
                className="strategy-btn"
                onClick={cancelForceClose}
                disabled={pendingIds.has(forceCloseModal.strategyId)}
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

interface StrategyGroupProps {
  title: string;
  strategies: StrategyControl[];
  onToggle: (strategy: StrategyControl, nextEnabled: boolean) => void;
  pendingIds: Set<string>;
  rowMessages: Record<string, string>;
}

function StrategyGroup({
  title,
  strategies,
  onToggle,
  pendingIds,
  rowMessages,
}: StrategyGroupProps) {
  return (
    <div className="strategy-group">
      <h4 className="strategy-group-title">{title}</h4>
      {strategies.map((strategy) => {
        const pending = pendingIds.has(strategy.id);
        const disabled = pending || !strategy.available;
        const statusLabel = !strategy.available
          ? "Unavailable"
          : strategy.enabled
            ? "Enabled"
            : "Disabled";

        return (
          <div key={strategy.id} className="strategy-row">
            <div className="strategy-row-main">
              <div className="strategy-row-title">{strategy.name}</div>
              <div className="strategy-row-description">{strategy.description}</div>
              <div className="strategy-row-meta">
                <span className="badge strategy-meta-badge">{strategy.settlement_type}</span>
                <span
                  className={`badge ${
                    statusLabel === "Enabled"
                      ? "badge-running"
                      : statusLabel === "Disabled"
                        ? "badge-stopped"
                        : "badge-live"
                  }`}
                >
                  {statusLabel}
                </span>
                {isDeferredStrategy(strategy) && (
                  <span className="strategy-open-positions">
                    Open positions: {strategy.open_positions}
                  </span>
                )}
              </div>
              {!strategy.available && strategy.unavailable_reason && (
                <div className="strategy-inline-note">{strategy.unavailable_reason}</div>
              )}
              {rowMessages[strategy.id] && (
                <div className="strategy-inline-message">{rowMessages[strategy.id]}</div>
              )}
            </div>

            <label className="strategy-switch">
              <input
                type="checkbox"
                checked={strategy.enabled}
                disabled={disabled}
                onChange={(event) => onToggle(strategy, event.target.checked)}
              />
              <span className="strategy-switch-slider" />
            </label>
          </div>
        );
      })}
    </div>
  );
}
