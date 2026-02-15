import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Shell } from "./Shell";

describe("Shell", () => {
  it("renders topbar and body content without faux browser chrome", () => {
    const { container } = render(
      <Shell topBar={<div>Runtime Status</div>}>
        <div>Main Dashboard Content</div>
      </Shell>
    );

    expect(screen.getByText("Runtime Status")).toBeInTheDocument();
    expect(screen.getByText("Main Dashboard Content")).toBeInTheDocument();
    expect(container.querySelector(".shell-chrome")).toBeNull();
  });
});
