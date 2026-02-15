import type { ReactNode } from "react";

interface PanelProps {
  title: string;
  rightLabel?: string;
  className?: string;
  children: ReactNode;
}

export function Panel({ title, rightLabel, className, children }: PanelProps) {
  return (
    <section className={`dashboard-panel ${className ?? ""}`.trim()}>
      <header className="dashboard-panel-header">
        <h3 className="dashboard-panel-title">{title}</h3>
        {rightLabel && <span className="dashboard-panel-right">{rightLabel}</span>}
      </header>
      <div className="dashboard-panel-content">{children}</div>
    </section>
  );
}
