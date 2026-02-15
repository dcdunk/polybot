import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StatusBar } from "./StatusBar";
import type { BotStatus } from "../types";

function jsonResponse(payload: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    json: async () => payload,
  } as Response;
}

const STATUS: BotStatus = {
  running: true,
  trading_enabled: true,
  execution_mode: "PAPER",
  kill_switch_engaged: false,
  kill_switch_reason: "",
  market_count: 10,
  uptime_seconds: 12,
};

describe("StatusBar", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("sends bot control PATCH and updates the button label after success", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        changed: true,
        trading_enabled: false,
        message: "Trading stopped",
      })
    );

    render(<StatusBar status={STATUS} connected />);

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Stop Trading" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/bot/control");
    expect(init).toMatchObject({
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
    });
    expect(JSON.parse(String(init?.body))).toEqual({ trading_enabled: false });

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Start Trading" })).toBeInTheDocument();
    });
  });
});
