import type {
  ApiErrorBody, CaseDetail, CaseStatus, CaseSummary, ChatRequest, ChatResponse, CustomerView,
  EvalReport, OrderSummaryView, ReviewRequest, TenantInfo,
} from "./types";

export const API_BASE: string = import.meta.env.VITE_AGENT_API_URL ?? "http://localhost:8080";

/** Error envelope from agent-service (docs/API.md §1.1). status 0 = network failure. */
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string,
              public details: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
  }
}

function isEnvelope(body: unknown): body is ApiErrorBody {
  return typeof body === "object" && body !== null && "error" in body
    && typeof (body as ApiErrorBody).error === "object" && (body as ApiErrorBody).error !== null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(0, "network_error",
      `Cannot reach the agent API at ${API_BASE}. Is agent-service running (make run-agent)?`);
  }
  if (!res.ok) {
    const body: unknown = await res.json().catch(() => null);
    if (isEnvelope(body)) {
      throw new ApiError(res.status, body.error.code ?? "error",
        body.error.message ?? res.statusText, body.error.details ?? {});
    }
    // FastAPI default {"detail": ...} or a non-JSON proxy error
    const detail = (body as { detail?: unknown } | null)?.detail;
    const msg = typeof detail === "string" ? detail : res.statusText || `HTTP ${res.status}`;
    throw new ApiError(res.status, res.status === 422 ? "validation_error" : "error", msg);
  }
  return (await res.json()) as T;
}

const enc = encodeURIComponent;

export const api = {
  tenants: () => request<TenantInfo[]>("/v1/tenants"),
  customers: (tenantId: string) => request<CustomerView[]>(`/v1/tenants/${enc(tenantId)}/customers`),
  orders: (tenantId: string, customerId: string) =>
    request<OrderSummaryView[]>(`/v1/tenants/${enc(tenantId)}/customers/${enc(customerId)}/orders`),
  chat: (body: ChatRequest) =>
    request<ChatResponse>("/v1/chat", { method: "POST", body: JSON.stringify(body) }),
  cases: (params: { tenantId?: string; status?: CaseStatus[]; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (params.tenantId) q.set("tenant_id", params.tenantId);
    params.status?.forEach((s) => q.append("status", s));
    if (params.limit) q.set("limit", String(params.limit));
    return request<CaseSummary[]>(`/v1/cases?${q.toString()}`);
  },
  getCase: (caseId: string) => request<CaseDetail>(`/v1/cases/${enc(caseId)}`),
  review: (caseId: string, body: ReviewRequest) =>
    request<CaseDetail>(`/v1/cases/${enc(caseId)}/review`, { method: "POST", body: JSON.stringify(body) }),
  latestEval: () => request<EvalReport>("/v1/evals/latest"),
};

/** Human-friendly message for any thrown value. */
export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}
