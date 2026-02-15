import type { ReactNode } from "react";

interface ShellProps {
  topBar: ReactNode;
  children: ReactNode;
}

export function Shell({ topBar, children }: ShellProps) {
  return (
    <div className="dashboard-backdrop">
      <div className="dashboard-shell">
        <div className="shell-chrome">
          <div className="shell-dots">
            <span className="shell-dot shell-dot-red" />
            <span className="shell-dot shell-dot-yellow" />
            <span className="shell-dot shell-dot-green" />
          </div>
          <div className="shell-address">localhost</div>
          <div className="shell-actions">
            <span className="shell-action" />
            <span className="shell-action" />
          </div>
        </div>
        <div className="shell-topbar">{topBar}</div>
        <div className="shell-body">{children}</div>
      </div>
    </div>
  );
}
