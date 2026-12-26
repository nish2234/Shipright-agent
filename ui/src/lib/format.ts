import type { ActionView, HumanReviewReason, ToolName } from "../api/types";

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

/** Money arrives as decimal strings ("180.00"); tolerate numbers too. */
export function formatMoney(v: unknown): string {
  const n = typeof v === "number" ? v : typeof v === "string" ? Number(v) : NaN;
  return Number.isFinite(n) ? usd.format(n) : String(v ?? "");
}

function toDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatDate(iso: string | null | undefined): string {
  const d = toDate(iso);
  return d ? d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "—";
}

export function formatDateTime(iso: string | null | undefined): string {
  const d = toDate(iso);
  return d
    ? d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
    : "—";
}

export function formatRelative(iso: string | null | undefined, now = Date.now()): string {
  const d = toDate(iso);
  if (!d) return "—";
  const s = Math.round((now - d.getTime()) / 1000);
  if (s < 0) return formatDateTime(iso);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  if (s < 86400 * 7) return `${Math.round(s / 86400)}d ago`;
  return formatDate(iso);
}

export function formatPct(n: number | null | undefined, digits = 0): string {
  return typeof n === "number" && Number.isFinite(n) ? `${(n * 100).toFixed(digits)}%` : "—";
}

export function formatSeconds(n: number | null | undefined): string {
  return typeof n === "number" && Number.isFinite(n) ? `${n.toFixed(1)} s` : "—";
}

export function formatNumber(n: number | null | undefined, digits = 1): string {
  return typeof n === "number" && Number.isFinite(n) ? n.toFixed(digits) : "—";
}

export function truncate(s: string | null | undefined, max: number): string {
  if (!s) return "";
  return s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s;
}

/** "pending_approval" → "Pending approval" */
export function humanize(s: string | null | undefined): string {
  if (!s) return "";
  const t = s.replace(/_/g, " ");
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** "Acme Outdoor — Returns… > Damaged Items" → "Damaged Items". Carrier and product paths keep their document name. */
export function sectionTitle(p: { corpus: string; section_path: string }): string {
  const parts = p.section_path.split(" > ");
  return p.corpus === "policy" && parts.length > 1 ? parts.slice(1).join(" > ") : p.section_path;
}

/** Policy text is markdown shown as plain text: drop the bold markers. */
export const plainText = (s: string): string => s.replace(/\*\*/g, "");

export const TOOL_LABELS: Record<ToolName, string> = {
  create_ticket: "Create ticket",
  issue_refund: "Issue refund",
  reship_order: "Reship order",
  update_address: "Update address",
  cancel_order: "Cancel order",
};

export function toolLabel(tool: string): string {
  return (TOOL_LABELS as Record<string, string>)[tool] ?? humanize(tool);
}

function str(v: unknown): string | null {
  return v === null || v === undefined || v === "" ? null : String(v);
}

function list(v: unknown): string | null {
  return Array.isArray(v) && v.length ? v.map(String).join(", ") : null;
}

/** One-line human summary of an action's frozen args, e.g. "Refund $180.00 · order 1101". */
export function argsSummary(action: Pick<ActionView, "tool" | "args">): string {
  const a = action.args ?? {};
  const order = str(a.order_id);
  const parts: string[] = [];
  switch (action.tool) {
    case "issue_refund":
      parts.push(`Refund ${formatMoney(a.amount)}`);
      if (list(a.skus)) parts.push(list(a.skus)!);
      break;
    case "reship_order":
      parts.push(`Reship ${list(a.skus) ?? "items"}`);
      break;
    case "cancel_order":
      parts.push("Cancel order");
      break;
    case "update_address": {
      const addr = (a.new_address ?? {}) as Record<string, unknown>;
      const where = [str(addr.city), str(addr.state)].filter(Boolean).join(", ");
      parts.push(`New address${where ? ` → ${where}` : ""}`);
      break;
    }
    case "create_ticket":
      parts.push(`Ticket: ${humanize(str(a.category) ?? "support")}`);
      if (str(a.priority)) parts.push(`${a.priority} priority`);
      break;
    default:
      parts.push(toolLabel(action.tool));
  }
  if (order) parts.push(`order ${order}`);
  const reason = str(a.reason);
  if (reason && action.tool !== "cancel_order") parts.push(`reason: ${reason}`);
  return parts.join(" · ");
}

/** Business id created by an executed action (T-1009, R-301, RS-77, order id) or an error string. */
export function resultRef(result: Record<string, unknown> | null): { id: string | null; error: string | null } {
  if (!result) return { id: null, error: null };
  const id = str(result.id) ?? str(result.ticket_id) ?? str(result.refund_id) ?? str(result.reship_id);
  const errVal = result.error;
  let error: string | null = null;
  if (typeof errVal === "string") error = errVal;
  else if (errVal && typeof errVal === "object") {
    const e = errVal as Record<string, unknown>;
    error = str(e.message) ?? str(e.code) ?? JSON.stringify(e);
  } else if (str(result.message) && !id) error = str(result.message);
  return { id, error };
}

export const HUMAN_REVIEW_REASONS: Record<HumanReviewReason, string> = {
  low_confidence: "Low confidence: the model was not sure what the customer is asking for.",
  no_passages: "No policy passages were retrieved, so there is nothing to ground a decision on.",
  other_intent: "The request falls outside the supported intents.",
  execution_failed: "An approved action failed when executed against business-api.",
  llm_error: "A model stage failed after retries, so the agent failed safe.",
};

export function humanReviewReasonText(r: string | null | undefined): string | null {
  if (!r) return null;
  return (HUMAN_REVIEW_REASONS as Record<string, string>)[r] ?? humanize(r);
}
