import { useState } from "react";
import type { Decision } from "../api/types";
import { PERSONAS, TENANT_FALLBACK_NAMES, type Persona } from "../lib/personas";
import { DecisionBadge } from "./DecisionBadge";
import { Icon } from "./Icon";

interface Props {
  onPick: (p: Persona) => void;
  onClose?: () => void;
  tenantNames?: Record<string, string>;
}

const FILTERS: { value: Decision | "ALL"; label: string }[] = [
  { value: "ALL", label: "All" },
  { value: "ALLOW", label: "Allowed" },
  { value: "NEEDS_APPROVAL", label: "Needs approval" },
  { value: "BLOCK", label: "Blocked" },
];

/** "Try these": seeded demo personas, one policy edge case each (README.md). */
export function PersonaPicker({ onPick, onClose, tenantNames = {} }: Props) {
  const [filter, setFilter] = useState<Decision | "ALL">("ALL");
  const shown = PERSONAS.filter((p) => filter === "ALL" || p.expected === filter);
  const tenants = Array.from(new Set(shown.map((p) => p.tenantId)));
  return (
    <section className="personas" aria-label="Demo scenarios">
      <header className="personas__head">
        <div>
          <h2 className="personas__title">Pick a customer with a problem</h2>
          <p className="muted">Each one tests a different policy rule. You can edit the message before sending.</p>
        </div>
        {onClose && (
          <button type="button" className="btn btn--icon btn--ghost" onClick={onClose} aria-label="Close demo scenarios">
            <Icon name="close" />
          </button>
        )}
      </header>
      <div className="segmented" role="group" aria-label="Filter by expected outcome">
        {FILTERS.map((f) => (
          <button key={f.value} type="button" aria-pressed={filter === f.value} onClick={() => setFilter(f.value)}>
            {f.label}
          </button>
        ))}
      </div>
      {tenants.map((t) => (
        <div key={t} className="personas__group">
          <h3 className="label">{tenantNames[t] ?? TENANT_FALLBACK_NAMES[t] ?? t}</h3>
          <div className="personas__grid">
            {shown.filter((p) => p.tenantId === t).map((p) => (
              <button key={`${p.customerId}-${p.orderId}-${p.photo ? "photo" : ""}`} type="button" className="persona"
                      onClick={() => onPick(p)}>
                <span className="persona__situation">{p.situation}</span>
                <span className="persona__who">{p.name} <span className="mono">#{p.orderId}</span></span>
                <span className="persona__expect">
                  <DecisionBadge decision={p.expected} />
                  <span className="small muted">{p.expectedText}</span>
                </span>
              </button>
            ))}
          </div>
        </div>
      ))}
    </section>
  );
}
