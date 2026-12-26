import type { Decision } from "../api/types";
import { Badge, type Tone } from "./Badge";
import { Icon, type IconName } from "./Icon";

const META: Record<Decision, { tone: Tone; label: string; icon: IconName; help: string }> = {
  ALLOW: { tone: "green", label: "Allowed", icon: "check", help: "Guard allowed this action; it executes automatically." },
  NEEDS_APPROVAL: { tone: "amber", label: "Needs approval", icon: "hold", help: "Guard requires a human reviewer before executing." },
  BLOCK: { tone: "red", label: "Blocked", icon: "block", help: "Guard blocked this action; it will never execute." },
};

/** Policy guard outcome. `null` (no actions) renders a neutral dash. */
export function DecisionBadge({ decision }: { decision: Decision | string | null | undefined }) {
  const m = decision ? META[decision as Decision] : undefined;
  if (!m) {
    return decision ? <Badge tone="gray">{decision}</Badge> : <span className="muted" aria-label="No decision">—</span>;
  }
  return (
    <Badge tone={m.tone} title={m.help}>
      <Icon name={m.icon} size={13} />
      {m.label}
    </Badge>
  );
}
