import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategyControls } from "./StrategyControls";
import type { StrategyControl, UpdateStrategyResponse } from "../types";

function jsonResponse(payload: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    json: async () => payload,
  } as Response;
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeStrategy(overrides: Partial<StrategyControl>): StrategyControl {
  return {
    id: "momentum",
    name: "Momentum",
    description: "Trades short-horizon directional price continuation.",
    enabled: true,
    available: true,
    unavailable_reason: "",
    settlement_type: "deferred",
    open_positions: 2,
    ...overrides,
  };
}

function makeToggleResponse(strategy: StrategyControl, message: string): UpdateStrategyResponse {
  return {
    strategy,
    changed: true,
    open_positions_closed: 0,
    message,
  };
}

describe("StrategyControls", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("sends strategy PATCH when a toggle is changed", async () => {
    const fetchMock = vi.mocked(fetch);
    const initial = makeStrategy({ id: "momentum", enabled: true, open_positions: 0 });
    fetchMock.mockResolvedValueOnce(jsonResponse([initial]));
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        makeToggleResponse({ ...initial, enabled: false }, "Momentum disabled")
      )
    );

    const { container } = render(<StrategyControls embedded />);
    await screen.findByText("Momentum");

    const checkbox = container.querySelector('input[type="checkbox"]') as HTMLInputElement;
    const user = userEvent.setup();
    await user.click(checkbox);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/strategies/momentum");
    expect(init).toMatchObject({
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
    });
    expect(JSON.parse(String(init?.body))).toEqual({
      enabled: false,
      force_close_open_positions: false,
    });
    await waitFor(() => expect(checkbox.checked).toBe(false));
  });

  it("handles 409 force-close flow and sends force-close PATCH", async () => {
    const fetchMock = vi.mocked(fetch);
    const initial = makeStrategy({ id: "momentum", enabled: true, open_positions: 2 });
    fetchMock.mockResolvedValueOnce(jsonResponse([initial]));
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          detail: {
            message: "Open positions exist",
            requires_force_close: true,
            open_positions: 2,
          },
        },
        false,
        409
      )
    );
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        makeToggleResponse({ ...initial, enabled: false, open_positions: 0 }, "Momentum disabled")
      )
    );

    const { container } = render(<StrategyControls embedded />);
    await screen.findByText("Momentum");

    const checkbox = container.querySelector('input[type="checkbox"]') as HTMLInputElement;
    const user = userEvent.setup();
    await user.click(checkbox);

    await screen.findByText("Open Positions Detected");
    await user.click(screen.getByRole("button", { name: "Force Close And Disable" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    const [url, init] = fetchMock.mock.calls[2];
    expect(url).toBe("/api/strategies/momentum");
    expect(JSON.parse(String(init?.body))).toEqual({
      enabled: false,
      force_close_open_positions: true,
    });
  });

  it("rolls back only the failed toggle when concurrent requests diverge", async () => {
    const fetchMock = vi.mocked(fetch);
    const momentum = makeStrategy({ id: "momentum", enabled: true, open_positions: 0 });
    const imbalance = makeStrategy({
      id: "liquidity_imbalance",
      name: "LiquidityImbalance",
      description: "Trades based on buy/sell flow imbalance.",
      enabled: true,
      open_positions: 0,
    });
    const firstPatch = deferred<Response>();

    fetchMock.mockImplementation((input) => {
      if (input === "/api/strategies") {
        return Promise.resolve(jsonResponse([momentum, imbalance]));
      }
      if (input === "/api/strategies/momentum") {
        return firstPatch.promise;
      }
      if (input === "/api/strategies/liquidity_imbalance") {
        return Promise.resolve(
          jsonResponse(
            makeToggleResponse(
              { ...imbalance, enabled: false, open_positions: 0 },
              "LiquidityImbalance disabled"
            )
          )
        );
      }
      throw new Error(`Unexpected URL: ${String(input)}`);
    });

    const { container } = render(<StrategyControls embedded />);
    await screen.findByText("Momentum");
    await screen.findByText("LiquidityImbalance");

    const checkboxes = Array.from(
      container.querySelectorAll('input[type="checkbox"]')
    ) as HTMLInputElement[];
    const momentumToggle = checkboxes[0];
    const imbalanceToggle = checkboxes[1];

    const user = userEvent.setup();
    await user.click(momentumToggle);
    await user.click(imbalanceToggle);

    firstPatch.reject(new Error("Network failure"));

    await waitFor(() => {
      expect(momentumToggle.checked).toBe(true);
      expect(imbalanceToggle.checked).toBe(false);
    });
  });

  it("disables force-close modal actions while force-close is pending", async () => {
    const fetchMock = vi.mocked(fetch);
    const initial = makeStrategy({ id: "momentum", enabled: true, open_positions: 2 });
    const pendingForceClose = deferred<Response>();

    fetchMock.mockResolvedValueOnce(jsonResponse([initial]));
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          detail: {
            message: "Open positions exist",
            requires_force_close: true,
            open_positions: 2,
          },
        },
        false,
        409
      )
    );
    fetchMock.mockImplementationOnce(() => pendingForceClose.promise);

    const { container } = render(<StrategyControls embedded />);
    await screen.findByText("Momentum");

    const checkbox = container.querySelector('input[type="checkbox"]') as HTMLInputElement;
    const user = userEvent.setup();
    await user.click(checkbox);
    await screen.findByText("Open Positions Detected");

    const forceCloseButton = screen.getByRole("button", { name: "Force Close And Disable" });
    const cancelButton = screen.getByRole("button", { name: "Cancel" });
    await user.click(forceCloseButton);

    await waitFor(() => {
      expect(forceCloseButton).toBeDisabled();
      expect(cancelButton).toBeDisabled();
    });

    pendingForceClose.resolve(
      jsonResponse(
        makeToggleResponse({ ...initial, enabled: false, open_positions: 0 }, "Momentum disabled")
      )
    );
    await waitFor(() => {
      expect(screen.queryByText("Open Positions Detected")).not.toBeInTheDocument();
    });
  });
});
