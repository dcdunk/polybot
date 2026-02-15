import type { ReactNode } from "react";

interface ShellProps {
  topBar: ReactNode;
  children: ReactNode;
}

export function Shell({ topBar, children }: ShellProps) {
  return (
    <div className="dashboard-backdrop">
      <div className="dashboard-shell">
        <div className="shell-topbar">{topBar}</div>
        <div className="shell-body">{children}</div>
      </div>
    </div>
  );
}
