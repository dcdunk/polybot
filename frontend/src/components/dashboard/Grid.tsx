import type { ReactNode } from "react";

interface GridProps {
  children: ReactNode;
}

export function Grid({ children }: GridProps) {
  return <main className="dashboard-grid">{children}</main>;
}
