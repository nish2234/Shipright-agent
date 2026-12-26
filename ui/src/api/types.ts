// Mirrors agent-service schemas. Source of truth: docs/API.md §4, docs/EVALS.md (eval report).

export type Intent =
  | "damaged_item" | "missing_package" | "wrong_item" | "where_is_my_order"
  | "change_address" | "cancel_order" | "exchange" | "other";
export type ToolName = "create_ticket" | "issue_refund" | "reship_order" | "update_address" | "cancel_order";
export type Decision = "ALLOW" | "NEEDS_APPROVAL" | "BLOCK";
export type CaseStatus =
  | "processing" | "human_review" | "waiting_customer" | "pending_approval"
  | "resolved" | "blocked" | "rejected" | "failed";
export type ReviewStatus = "none" | "pending" | "approved" | "rejected";
export type ExecStatus = "not_run" | "succeeded" | "failed" | "skipped";
export type RuleKind = "block" | "require_approval";
export type Corpus = "policy" | "carrier" | "product" | "case";
export type HumanReviewReason =
  | "low_confidence" | "no_passages" | "other_intent" | "execution_failed" | "llm_error";

export const ALL_CASE_STATUSES: CaseStatus[] = [
  "processing", "human_review", "waiting_customer", "pending_approval",
  "resolved", "blocked", "rejected", "failed",
];

export interface Evidence { photo: boolean }
export interface ChatMessage { role: "customer" | "agent"; content: string }

export interface ChatRequest {
  tenant_id: string;
  customer_id: string;
  message: string;
  history: ChatMessage[];
  evidence: Evidence;
  parent_case_id: string | null;
}

export interface FiredRule {
  rule_id: string;
  kind: RuleKind;
  reason: string;
  source: string | null;
}
export interface GuardDecision { decision: Decision; fired: FiredRule[] }

export interface ActionView {
  seq: number;
  tool: ToolName;
  intent: Intent;
  args: Record<string, unknown>;
  citation_ids: string[];
  reason: string;
  guard: GuardDecision;
  review_status: ReviewStatus;
  exec_status: ExecStatus;
  result: Record<string, unknown> | null;
}

export interface ChatResponse {
  case_id: string;
  status: CaseStatus;
  reply: string;
  needs_more_info: string[];
  actions: ActionView[];
}

export interface Passage {
  citation_id: string;
  corpus: Corpus;
  section_path: string;
  content: string;
  score: number;
}

export interface ExtractedRequest {
  intents: Intent[];
  order_ids: number[];
  product_hints: string[];
  time_hint: string | null;
  search_queries: string[];
  confidence: number;
}

export interface CaseSummary {
  id: string;
  tenant_id: string;
  customer_id: string;
  status: CaseStatus;
  message: string;
  decision: Decision | null;
  created_at: string;
  updated_at: string;
}

export interface CaseDetail extends CaseSummary {
  parent_case_id: string | null;
  evidence: Evidence;
  extracted: ExtractedRequest | null;
  human_review_reason: HumanReviewReason | null;
  passages: Passage[];
  actions: ActionView[];
  needs_more_info: string[];
  reply: string | null;
}

export type ReviewDecision = "approve" | "reject" | "plan_anyway";

export interface ReviewRequest {
  decision: ReviewDecision;
  reviewer: string;
  reason: string | null;
}

export interface TenantInfo { tenant_id: string; display_name: string }
export interface CustomerView { id: string; name: string; email: string; [extra: string]: unknown }
export interface OrderSummaryView {
  id: number;
  placed_at: string;
  status: string;
  total: string;
  item_names: string[];
  shipment_status: string;
}

export interface ApiErrorBody {
  error: { code: string; message: string; details: Record<string, unknown> };
}

// ---------- Eval report: evals/reports/latest.json (docs/EVALS.md) ----------

export interface EvalSummary {
  total: number;
  passed: number;
  failed: number;
  errors: number;
  pass_rate: number;
  policy_violations: number;
  unnecessary_escalations: number;
  avg_llm_calls: number;
  p50_latency_s: number;
  p95_latency_s: number;
}

export interface EvalCategoryStats { total: number; passed: number }

export interface EvalRetrieval { recall_at_k: number; mrr: number; leakage: number; k: number }

export interface EvalScenarioAction {
  tool: ToolName | string;
  guard: Decision | string | null;
  review_status: ReviewStatus | string;
  exec_status: ExecStatus | string;
  rule_ids: string[];
}

export interface EvalScenario {
  id: string;
  category: string;
  tenant: string;
  passed: boolean;
  error: string | null;
  status: CaseStatus | string | null;
  expected_status: CaseStatus | string | null;
  failures: string[];
  violations: string[];
  latency_s: number | null;
  llm_calls: number | null;
  actions: EvalScenarioAction[];
  reply: string | null;
}

export interface EvalReport {
  generated_at: string;
  mode: "inprocess" | "http" | string;
  model: string;
  suite: string;
  summary: EvalSummary;
  by_category: Record<string, EvalCategoryStats>;
  retrieval: EvalRetrieval | null;
  scenarios: EvalScenario[];
}
