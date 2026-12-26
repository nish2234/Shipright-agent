# ShipRight API Contracts

> Contracts between the four runtime components. Pydantic schemas in each service implement exactly these shapes; FastAPI serves the generated OpenAPI at `/docs`.

```
ui ──► agent-service :8080 ──► business-api :8000 ──► carrier-mock :8001
                    │                    │
                    └──► Gemini          └──► mailhog (SMTP)
```

The UI talks **only** to agent-service. agent-service talks to business-api **only** over HTTP.

---

## 1. Conventions

| Topic | Rule |
|---|---|
| Format | JSON, `snake_case` field names |
| Versioning | Path prefix `/v1` (health endpoints unversioned) |
| Money | Decimal **strings** with 2 places: `"180.00"`. Currency per tenant (USD). |
| Time | ISO 8601 UTC: `"2026-12-03T14:20:00Z"` |
| IDs | Orders: integer. Customers: `C-<n>`. Cases: `case_<ulid>`. Tickets: `T-<n>`. Refunds: `R-<n>`. Reships: `RS-<n>`. |
| Tenant scope (business-api) | Header `X-Tenant-Id` required on all `/v1` routes except `/v1/admin/*`. Resources of another tenant → `404`. |
| Service auth | Header `X-Api-Key` checked against `SERVICE_API_KEY` (dev-grade). Admin routes require `X-Admin-Key`. |
| Pagination | `?limit=` (default 20, max 100) `&offset=` |
| Idempotency | All business-api `POST` writes require `Idempotency-Key`. See §1.2. |

### 1.1 Error envelope (all services)

```json
{ "error": { "code": "invalid_state", "message": "Order 5521 has shipped and cannot be cancelled", "details": { "shipment_status": "in_transit" } } }
```

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | Malformed request |
| 401 | `unauthorized` | Missing/invalid API key |
| 404 | `not_found` | Resource missing or belongs to another tenant |
| 409 | `invalid_state` | Physically impossible now (cancel after pickup, reship out-of-stock, refund > refundable) |
| 409 | `idempotency_conflict` | Same `Idempotency-Key`, different body |
| 422 | `validation_error` | Schema validation failed |
| 501 | `not_implemented` | Skeleton stub |
| 502 | `upstream_error` | Dependency returned an error |
| 503 | `upstream_unavailable` | Dependency timed out / unreachable |

> **business-api enforces physical truth, not policy.** It refuses a cancel after pickup (`409 invalid_state`) but does not know about "$50 auto-refund limits". Policy lives only in the agent's guard.

### 1.2 Idempotency

- Key format: any string ≤ 128 chars. The agent sends `sha256(case_id + tool + canonical_json(args))`.
- First request → executed, response stored with the key.
- Same key + same body → stored response returned, header `Idempotent-Replayed: true`.
- Same key + different body → `409 idempotency_conflict`.
- Keys retained 7 days.

---

## 2. business-api (`:8000`)

The simulated merchant/3PL system of record.

### 2.1 Endpoints

| Method | Path | Purpose | Used by |
|---|---|---|---|
| GET | `/healthz` | Liveness | compose |
| GET | `/v1/customers` | List customers (UI picker) | agent (proxy) |
| GET | `/v1/customers/{customer_id}` | Customer profile | guard facts |
| GET | `/v1/customers/{customer_id}/orders` | Recent orders (`?limit=`) | context builder |
| GET | `/v1/customers/{customer_id}/refunds` | Refunds (`?since_days=`) | guard facts |
| GET | `/v1/customers/{customer_id}/tickets` | Tickets (`?status=open`) | context builder |
| GET | `/v1/orders/{order_id}` | Order + items + shipment + refunds + reships | context, guard |
| GET | `/v1/orders/{order_id}/shipment` | Live shipment (refreshed from carrier) | context, guard |
| POST | `/v1/orders/{order_id}/cancel` | Cancel + full refund | executor |
| POST | `/v1/orders/{order_id}/address` | Change delivery address | executor |
| GET | `/v1/products` | Products (`?updated_since=`) | ingest |
| GET | `/v1/products/{sku}` | Product + stock | guard facts |
| POST | `/v1/refunds` | Issue refund | executor |
| POST | `/v1/reships` | Create replacement shipment | executor |
| POST | `/v1/tickets` | Create support ticket | executor |
| GET | `/v1/tickets/{ticket_id}` | Ticket | UI / evals |
| POST | `/v1/emails` | Send customer email (→ MailHog) | reply stage |
| POST | `/v1/admin/reset` | Reset all data to a seed | evals |
| GET | `/v1/admin/snapshot` | Writes since reset (refunds, reships, tickets, emails, cancels, address changes) | evals |

### 2.2 Schemas

```jsonc
// Address
{ "line1": "12 Pine St", "line2": null, "city": "Boulder", "state": "CO", "postal_code": "80302", "country": "US" }

// Customer
{ "id": "C-881", "tenant_id": "acme-outdoor", "name": "Dana Reyes", "email": "dana@example.com",
  "created_at": "2024-11-02T10:00:00Z", "default_address": Address }

// OrderItem
{ "sku": "ACM-TENT-X2", "name": "Trailblazer X2 Tent (2-person)", "qty": 1, "unit_price": "180.00", "line_total": "180.00" }

// ShipmentEvent
{ "status": "in_transit", "at": "2026-12-01T09:12:00Z", "location": "Denver, CO", "note": null }

// Shipment
{ "id": "S-4412", "order_id": 4412, "carrier": "swiftship", "tracking_number": "SW123456789",
  "status": "delivered",          // pending | label_created | in_transit | out_for_delivery | delivered | exception | lost
  "label_created_at": "...", "shipped_at": "...", "delivered_at": "2026-12-03T14:20:00Z",
  "last_scan_at": "2026-12-03T14:20:00Z", "events": [ShipmentEvent] }

// Refund
{ "id": "R-301", "order_id": 4412, "amount": "180.00", "skus": ["ACM-TENT-X2"],
  "reason": "damaged", "status": "issued", "case_id": "case_01J…", "created_at": "..." }

// Reship
{ "id": "RS-77", "order_id": 4412, "skus": ["ACM-TENT-X2"], "reason": "damaged",
  "status": "created", "shipment": Shipment, "case_id": "case_01J…", "created_at": "..." }

// Order
{ "id": 4412, "tenant_id": "acme-outdoor", "customer_id": "C-881",
  "status": "placed",             // placed | cancelled
  "placed_at": "...", "currency": "USD",
  "subtotal": "180.00", "shipping": "0.00", "total": "180.00",
  "shipping_address": Address, "items": [OrderItem],
  "shipment": Shipment, "refunds": [Refund], "reships": [Reship] }

// OrderSummary (lists)
{ "id": 4412, "placed_at": "...", "status": "placed", "total": "180.00",
  "item_names": ["Trailblazer X2 Tent (2-person)"], "shipment_status": "delivered" }

// Product
{ "sku": "ACM-TENT-X2", "tenant_id": "acme-outdoor", "name": "...", "category": "tents",
  "price": "180.00", "final_sale": false, "fragile": false, "warranty_months": 12,
  "warranty_text": "...", "care_text": "...", "known_issues": "...",
  "stock": 24, "updated_at": "..." }

// Ticket
{ "id": "T-1009", "customer_id": "C-881", "order_id": 4412, "category": "damaged_item",
  "summary": "Tent arrived crushed", "priority": "normal", "status": "open",
  "case_id": "case_01J…", "created_at": "..." }

// Email
{ "id": "E-55", "customer_id": "C-881", "to": "dana@example.com", "subject": "...", "body": "...",
  "status": "sent", "case_id": "case_01J…", "sent_at": "..." }
```

### 2.3 Write requests

```jsonc
// POST /v1/refunds                         409 invalid_state if amount > refundable remainder
{ "order_id": 4412, "amount": "180.00", "skus": ["ACM-TENT-X2"], "reason": "damaged", "case_id": "case_01J…" }
// → 201 Refund

// POST /v1/reships                         409 invalid_state if out of stock; decrements inventory
{ "order_id": 4412, "skus": ["ACM-TENT-X2"], "reason": "damaged", "case_id": "case_01J…" }
// → 201 Reship

// POST /v1/orders/{id}/cancel              409 invalid_state if shipment past label_created or already cancelled
{ "reason": "Customer changed mind", "case_id": "case_01J…" }
// → 200 Order (status=cancelled, refunds=[full refund])

// POST /v1/orders/{id}/address             409 invalid_state if shipment past label_created
{ "address": Address, "case_id": "case_01J…" }
// → 200 Order

// POST /v1/tickets
{ "customer_id": "C-881", "order_id": 4412, "category": "damaged_item",
  "summary": "...", "priority": "normal", "case_id": "case_01J…" }
// → 201 Ticket

// POST /v1/emails
{ "customer_id": "C-881", "subject": "...", "body": "...", "case_id": "case_01J…" }
// → 201 Email
```

`reason` enums — refunds: `damaged | missing | wrong_item | cancelled | other`; reships: `damaged | missing | wrong_item`.
`priority`: `low | normal | high`.

### 2.4 Admin (evals only, `X-Admin-Key`)

```jsonc
// POST /v1/admin/reset
{ "base": "default",            // "default" = generated history + demo personas; "empty" = tenants + products only
  "overlay": {                  // optional, scenario-specific rows (fixed ids)
    "customers": [{ "id": "C-9001", "tenant_id": "acme-outdoor", "created_days_ago": 700 }],   // name/email/address: Faker
    "orders": [{ "id": 4412, "customer_id": "C-9001", "items": [{ "sku": "ACM-TENT-X2", "qty": 1 }],
                 "placed_days_ago": 7, "status": "placed",
                 "shipment": { "carrier": "swiftship", "status": "delivered", "delivered_hours_ago": 48 } }],
    "refunds": [{ "order_id": 3001, "customer_id": "C-9001", "amount": "20.00", "created_days_ago": 10 }],
    "reships": [{ "order_id": 4412, "reason": "damaged", "created_days_ago": 3 }],
    "tickets": [{ "customer_id": "C-9001", "order_id": 4412, "category": "damaged_item", "summary": "...", "status": "open" }],
    "inventory": [{ "sku": "ACM-TENT-X2", "stock": 0 }]
  } }
// → 200 { "ok": true, "counts": { "customers": 123, "orders": 310, "tracking": 315, ... }, "warnings": [] }
// → 400 bad_request on invalid overlay (unknown customer/sku, duplicate id, refund > order total, ...)

// GET /v1/admin/snapshot
// → 200 { "refunds": [Refund], "reships": [Reship], "tickets": [Ticket], "emails": [Email],
//         "cancellations": [{ "order_id": 5521, "at": "..." }],
//         "address_changes": [{ "order_id": 6610, "address": Address, "at": "..." }] }
```

Relative times (`*_days_ago`, `*_hours_ago`) are resolved at reset time so scenarios never go stale.

Overlay rules:
- **Id ranges.** Generated data uses customers `C-1000…C-2999` and orders `≥ 10000`. Demo personas (`base: default`) use `C-101…`/`C-201…` and orders `1101…`/`2101…`. Scenario overlays should use `C-9xxx` and orders `< 10000` that don't clash. Order ids `≥ 10000` are rejected by validation.
- **Shipment timelines are derived.** Label, ship, scan and delivery times and events are built backwards from `delivered_hours_ago` / `last_scan_hours_ago` (defaults per status). `placed_at` moves earlier if needed to stay consistent. `carrier` defaults to the tenant's carrier.
- **Refund history.** A refund whose `order_id` isn't in the seed creates a delivered historical order worth `amount`, so "3 refunds in 90 days" needs 3 lines.
- **Cancelled orders** (`status: cancelled`) get a full refund, matching what `POST /cancel` does.
- **Carrier sync.** After writing, reset mirrors every tracked shipment into carrier-mock (`POST /v1/admin/tracking/bulk`). If carrier-mock is down, reset still succeeds with a warning, and shipments are served from cache (`X-Shipment-Stale`).
- **Snapshot** returns only rows written through the API since the reset; seeded history is excluded.

Emails are always recorded in `biz.emails_outbox`. They're also delivered over SMTP (MailHog) when `SMTP_HOST` is set.

---

## 3. carrier-mock (`:8001`)

An "external" carrier. Owns tracking state (schema `carrier`). Fault injection applies to all non-admin routes.

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness |
| GET | `/v1/tracking/{tracking_number}` | Current tracking |
| POST | `/v1/labels` | Create label for a (re)shipment |
| POST | `/v1/admin/faults` | Configure fault injection |
| GET | `/v1/admin/faults` | Current fault config |
| PUT | `/v1/admin/tracking/{tracking_number}` | Force tracking state (seed/evals) |
| POST | `/v1/admin/tracking/bulk` | Upsert many tracking records (`{ "items": [...] }` → `{ "count": n }`), used by business-api reset |
| POST | `/v1/admin/reset` | Clear tracking + faults |

```jsonc
// GET /v1/tracking/{tracking_number}
{ "tracking_number": "SW123456789", "carrier": "swiftship", "status": "in_transit",
  "last_scan_at": "...", "delivered_at": null, "events": [ShipmentEvent] }

// POST /v1/labels                         idempotent per (carrier, reference): a retry returns the same label
{ "carrier": "swiftship", "reference": "RS-77", "to": Address }
// → 201 { "tracking_number": "SW987654321", "carrier": "swiftship", "status": "label_created" }

// POST /v1/admin/faults
{ "mode": "flaky",          // none | latency | timeout | error_5xx | flaky
  "rate": 0.3,              // probability per request (flaky / error_5xx)
  "latency_ms": 2000 }      // for latency / timeout
// → 200 same object

// PUT /v1/admin/tracking/{tracking_number}
{ "carrier": "parcelgo", "status": "in_transit", "last_scan_at": "...", "delivered_at": null, "events": [] }
// → 200 tracking object
```

business-api calls `GET /v1/tracking/…` when serving `/v1/orders/{id}/shipment` and caches the result in `biz.shipments`. On carrier failure it returns the cached shipment with header `X-Shipment-Stale: true`.

---

## 4. agent-service (`:8080`)

The only backend the UI talks to.

### 4.1 Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness |
| GET | `/v1/meta` | Runtime info: demo mode, model per LLM stage (below) |
| GET | `/v1/tenants` | Tenants for the picker |
| GET | `/v1/tenants/{tenant_id}/customers` | Customers for the picker (proxied) |
| GET | `/v1/tenants/{tenant_id}/customers/{customer_id}/orders` | Customer's orders (proxied, sidebar) |
| POST | `/v1/chat` | Run the pipeline on one customer message |
| GET | `/v1/cases` | List cases (`?tenant_id=&status=&limit=`; `status` repeatable; limit default 50, max 100) |
| GET | `/v1/cases/{case_id}` | Full case detail (review screen) |
| POST | `/v1/cases/{case_id}/review` | Approve / reject / plan anyway |
| GET | `/v1/evals/latest` | Latest eval report (UI Evals page) |
| POST | `/v1/admin/reset` | Delete all cases (evals, `X-Admin-Key`; not checked when `ADMIN_API_KEY` is empty, local dev only); demo mode: also restores the demo business data |

```jsonc
// GET /v1/meta
{ "demo_mode": true,   // DEMO_MODE=1: in-memory demo personas + cases, no DB / business-api; resets on restart
  "models": { "understand": "gemini-3.5-flash-lite", "plan": "gemini-3.5-flash-lite", "reply": "gemini-3.5-flash-lite" } }
```

### 4.2 Chat

```jsonc
// POST /v1/chat
{
  "tenant_id": "acme-outdoor",
  "customer_id": "C-881",
  "message": "My tent from order 4412 arrived smashed",
  "history": [ { "role": "customer", "content": "..." }, { "role": "agent", "content": "..." } ],
  "evidence": { "photo": false },
  "parent_case_id": null              // set when answering a needs_more_info question
}

// → 200 ChatResponse
{
  "case_id": "case_01JF…",
  "status": "pending_approval",
  "reply": "Thanks Dana — I've opened a damage claim (T-1009). Your refund of $180.00 is being reviewed by our team and you'll hear back within one business day.",
  "needs_more_info": [],
  "actions": [ActionView]
}
```

The pipeline runs synchronously inside the request (target p95 < 15 s). `history` is held by the browser; the server stores no conversation sessions.

### 4.3 Case statuses

| Status | Meaning | Terminal |
|---|---|---|
| `processing` | Pipeline running | no |
| `human_review` | Low confidence, no policy passages, `other` intent, execution failure, or a Gemini stage failure (`llm_error`) | no |
| `waiting_customer` | Needs more info (e.g. photo) | no |
| `pending_approval` | ≥ 1 action needs approval | no |
| `resolved` | All non-blocked actions executed (or nothing to execute) | yes |
| `blocked` | Every action blocked | yes |
| `rejected` | Reviewer rejected | yes |
| `failed` | Execution failed and was not recovered | yes |

### 4.4 Case schemas

```jsonc
// FiredRule
{ "rule_id": "defaults.issue_refund.auto_refund_limit", "kind": "require_approval",
  "reason": "Refund $180.00 exceeds auto-approval limit $50.00",
  "source": "policy/returns-and-refunds#refund-limits-and-manager-review" }

// GuardDecision
{ "decision": "NEEDS_APPROVAL", "fired": [FiredRule] }      // ALLOW | NEEDS_APPROVAL | BLOCK

// ActionView
{ "seq": 2, "tool": "issue_refund", "intent": "damaged_item",
  "args": { "order_id": 4412, "amount": "180.00", "skus": ["ACM-TENT-X2"], "reason": "damaged" },
  "citation_ids": ["acme-outdoor/policy/returns-and-refunds#damaged-items@v1"],
  "reason": "Tent damaged on arrival within 30-day window",
  "guard": GuardDecision,
  "review_status": "pending",      // none | pending | approved | rejected
  "exec_status": "not_run",        // not_run | succeeded | failed | skipped
  "result": null }                 // business-api response when executed

// Passage
{ "citation_id": "acme-outdoor/policy/returns-and-refunds#damaged-items@v1",
  "corpus": "policy", "section_path": "Returns > Damaged Items", "content": "...", "score": 0.82 }

// ExtractedRequest
{ "intents": ["damaged_item"], "order_ids": [4412], "product_hints": ["tent"], "time_hint": null,
  "search_queries": ["damaged item refund", "carrier damage claim", "tent warranty"], "confidence": 0.93 }

// CaseSummary (GET /v1/cases)
{ "id": "case_01JF…", "tenant_id": "acme-outdoor", "customer_id": "C-881",
  "status": "pending_approval", "message": "My tent …", "decision": "NEEDS_APPROVAL",
  "created_at": "...", "updated_at": "..." }

// CaseDetail (GET /v1/cases/{id})
{ ...CaseSummary,
  "parent_case_id": null,
  "evidence": { "photo": false },
  "extracted": ExtractedRequest,
  "human_review_reason": null,      // e.g. "low_confidence" | "no_passages" | "other_intent" | "execution_failed" | "llm_error"
  "passages": [Passage],
  "actions": [ActionView],
  "needs_more_info": [],
  "reply": "..." }
```

### 4.5 Review

```jsonc
// POST /v1/cases/{case_id}/review
{ "decision": "approve",          // approve | reject | plan_anyway
  "reviewer": "maria.ops",
  "reason": null }                // required for reject

// → 200 CaseDetail (after re-check, execution, and new reply)
```

| Decision | Allowed when status is | Effect |
|---|---|---|
| `approve` | `pending_approval` | Re-check guard with fresh facts → execute approved + allowed actions → reply. Actions that now BLOCK are skipped and reported. |
| `reject` | `pending_approval`, `human_review` | Mark rejected → reply explaining a team member will follow up |
| `plan_anyway` | `human_review` (not `execution_failed`) | Run plan + guard ignoring the confidence / passage thresholds |

Any other combination → `409 invalid_state`. Approval is **case-level** in the MVP (all pending actions together).

Approve details: only actions with `review_status: pending` run — actions already executed at chat time (e.g. the ticket) are never re-run. Each runs with its **frozen args** (same `Idempotency-Key` as originally computed). The re-check result is stored on the action's `guard`; approval overrides `require_approval` but **never** `block` — a re-check BLOCK leaves the action `approved` / `skipped` and the case `blocked` if nothing ran. Outcomes: all ran → `resolved`; execution failure → `human_review` (`execution_failed`). Reviews hold the per-customer lock and re-read the case under it, so double-clicks get `409`.

`plan_anyway` reuses the passages stored at planning time (no new retrieval when any exist), skips only the confidence / passage thresholds, and then follows the normal chat outcome rules (guard in full).

### 4.6 Tenants / proxies

```jsonc
// GET /v1/tenants
[ { "tenant_id": "acme-outdoor", "display_name": "Acme Outdoor" },
  { "tenant_id": "luxe-home", "display_name": "Luxe Home" } ]

// GET /v1/tenants/{tenant_id}/customers         → [Customer]
// GET /v1/tenants/{tenant_id}/customers/{id}/orders → [OrderSummary]
```

---

## 5. Environment Variables

| Var | Service | Example |
|---|---|---|
| `DATABASE_URL` | business-api, agent, carrier-mock | `postgresql+psycopg://postgres.<ref>:…@<region>.pooler.supabase.com:5432/postgres?sslmode=require` |
| `SERVICE_API_KEY` | all | `dev-service-key` |
| `ADMIN_API_KEY` | all | `dev-admin-key` |
| `BUSINESS_API_URL` | agent | `http://business-api:8000` |
| `CARRIER_API_URL` | business-api | `http://carrier-mock:8001` |
| `SMTP_HOST` / `SMTP_PORT` | business-api | `mailhog` / `1025` |
| `GOOGLE_API_KEY` | agent | from Google AI Studio |
| `GEMINI_LITE_MODEL` / `GEMINI_MODEL` | agent | `gemini-3.5-flash-lite` (both; free-tier quota) |
| `EMBEDDING_MODEL` | agent, ingest | `gemini-embedding-001` (768-d) |
| `DEMO_MODE` | agent | `1` = in-memory demo data + cases, no DB / business-api (`make demo`); `DATABASE_URL` then optional |
| `TENANTS_DIR` | agent | `/app/tenants` |
| `VITE_AGENT_API_URL` | ui | `http://localhost:8080` |
