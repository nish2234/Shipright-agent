import type { ReactNode } from "react";

export type KpiTone = "good" | "bad" | "warn" | "neutral";

interface Props {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: KpiTone;
  big?: boolean;
  help?: string;
}

export function KpiTile({ label, value, sub, tone = "neutral", big = false, help }: Props) {
  return (
    <div className={`kpi kpi--${tone}${big ? " kpi--big" : ""}`} title={help}>
      <div className="kpi__value">{value}</div>
      <div className="kpi__label">{label}</div>
      {sub && <div className="kpi__sub">{sub}</div>}
    </div>
  );
}
