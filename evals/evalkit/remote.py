"""HTTP backend: the running stack (business-api + agent-service, Postgres/Supabase, real Gemini).

Request sequence per scenario (docs/EVALS.md):
  1. POST business-api /v1/admin/reset   {"base": "empty", "overlay": scenario.seed}
  2. POST agent        /v1/admin/reset
  3. POST agent        /v1/chat          (+ a second /v1/chat for `follow_up`)
  4. before_review hooks (carrier-mock tracking PUT / business-api refund or reship)
  5. GET  agent        /v1/cases/{id}    → review_mode → POST /v1/cases/{id}/review
  6. GET  business-api /v1/admin/snapshot
  7. GET  agent        /v1/cases/{id}    for every case created
Headers: X-Api-Key (SERVICE_API_KEY) and X-Admin-Key (ADMIN_API_KEY) from the environment / .env.
Nothing here imports the agent or business-api packages.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from .checks import Outcome
from .llm import Throttle
from .scenario import ROOT, Hook, Scenario, review_decision

REVIEWER = "eval-runner"
# The agent makes the Gemini calls, so --rpm paces whole scenarios: each reserves this many call slots
# (understand + plan + reply; a follow-up turn doubles it).
CALLS_PER_TURN = 3
DEFAULTS = {"BUSINESS_API_URL": "http://localhost:8000", "AGENT_API_URL": "http://localhost:8080",
            "CARRIER_API_URL": "http://localhost:8001"}


class HttpError(Exception):
    """Non-2xx from a service. The message carries method, path, status and error code only."""


def env(key: str, default: str = "", dotenv: Path = ROOT / ".env") -> str:
    if os.environ.get(key):
        return os.environ[key]
    if dotenv.is_file():
        for line in dotenv.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == key and v.strip():
                return v.strip().strip('"').strip("'")
    return default


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def llm_failure_suspected(case: dict[str, Any]) -> bool:
    """The agent swallows Gemini errors: plan → human_review/llm_error; understand → intent `other`
    with confidence exactly 0. Either signature means the outcome says nothing about the scenario."""
    if case.get("human_review_reason") == "llm_error":
        return True
    ex = case.get("extracted") or {}
    return ex.get("intents") == ["other"] and ex.get("confidence") == 0.0


class HttpBackend:
    mode = "http"

    def __init__(self, *, business_url: str | None = None, agent_url: str | None = None,
                 carrier_url: str | None = None, service_key: str | None = None,
                 admin_key: str | None = None, timeout_s: float = 180.0,
                 throttle: Throttle | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 agent_transport: httpx.AsyncBaseTransport | None = None,
                 carrier_transport: httpx.AsyncBaseTransport | None = None):
        self.throttle = throttle
        service_key = env("SERVICE_API_KEY") if service_key is None else service_key
        admin_key = env("ADMIN_API_KEY") if admin_key is None else admin_key
        headers = {k: v for k, v in (("X-Api-Key", service_key), ("X-Admin-Key", admin_key)) if v}
        self.business = httpx.AsyncClient(
            base_url=business_url or env("BUSINESS_API_URL", DEFAULTS["BUSINESS_API_URL"]),
            headers=headers, timeout=timeout_s, transport=transport)
        self.agent = httpx.AsyncClient(
            base_url=agent_url or env("AGENT_API_URL", DEFAULTS["AGENT_API_URL"]),
            headers=headers, timeout=timeout_s, transport=agent_transport or transport)
        self.carrier = httpx.AsyncClient(
            base_url=carrier_url or env("CARRIER_API_URL", DEFAULTS["CARRIER_API_URL"]),
            headers=headers, timeout=timeout_s, transport=carrier_transport or transport)
        self.gemini_models = ",".join(dict.fromkeys([
            env("GEMINI_LITE_MODEL", "gemini-3.5-flash-lite"), env("GEMINI_MODEL", "gemini-3.5-flash-lite")]))

    def model_label(self) -> str:
        return self.gemini_models

    def supports(self, sc: Scenario) -> bool:
        return not sc.inprocess_only

    async def aclose(self) -> None:
        for c in (self.business, self.agent, self.carrier):
            await c.aclose()

    # ---------- plumbing ----------

    @staticmethod
    async def _call(client: httpx.AsyncClient, method: str, path: str, **kw: Any) -> Any:
        try:
            r = await client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise HttpError(f"{method} {client.base_url.host}{path}: {type(e).__name__}") from e
        if r.status_code >= 300:
            code = ""
            try:
                body = r.json()
                code = (body.get("error") or {}).get("code", "") if isinstance(body, dict) else ""
                msg = (body.get("error") or {}).get("message", "") if isinstance(body, dict) else ""
            except ValueError:
                msg = ""
            raise HttpError(f"{method} {path} -> {r.status_code} {code} {msg}".strip())
        return r.json() if r.content else None

    # ---------- scenario ----------

    async def run(self, sc: Scenario) -> Outcome:
        if self.throttle is not None:
            await self.throttle.wait(CALLS_PER_TURN * (2 if sc.follow_up else 1))
        outcome = Outcome(final=None)
        await self._call(self.business, "POST", "/v1/admin/reset", json={"base": "empty", "overlay": sc.seed})
        await self._call(self.agent, "POST", "/v1/admin/reset")

        t0 = time.perf_counter()
        body = {"tenant_id": sc.tenant, "customer_id": sc.customer_id, "message": sc.message,
                "history": [m.model_dump() for m in sc.history], "evidence": sc.evidence.model_dump()}
        first = await self._call(self.agent, "POST", "/v1/chat", json=body)
        case_ids = [first["case_id"]]
        if sc.follow_up:
            fu = sc.follow_up
            answers = fu.parent == "auto" and first["status"] == "waiting_customer"
            parent = first["case_id"] if answers else None
            history = body["history"] + [{"role": "customer", "content": sc.message},
                                         {"role": "agent", "content": first["reply"]}]
            second = await self._call(self.agent, "POST", "/v1/chat", json={
                **body, "message": fu.message, "history": history, "evidence": fu.evidence.model_dump(),
                "parent_case_id": parent})
            case_ids.append(second["case_id"])

        for i, hook in enumerate(sc.before_review):
            await self._hook(sc, hook, i, outcome)

        final_id = case_ids[-1]
        case = await self._call(self.agent, "GET", f"/v1/cases/{final_id}")
        decision = review_decision(sc.review_mode, case["status"], case.get("human_review_reason"))
        if decision:
            await self._call(self.agent, "POST", f"/v1/cases/{final_id}/review", json={
                "decision": decision, "reviewer": REVIEWER,
                "reason": "eval: auto_reject" if decision == "reject" else None})
            outcome.notes.append(f"review: {decision}")
        outcome.latency_s = time.perf_counter() - t0

        outcome.snapshot = await self._call(self.business, "GET", "/v1/admin/snapshot")
        outcome.cases = [await self._call(self.agent, "GET", f"/v1/cases/{cid}") for cid in case_ids]
        outcome.final = outcome.cases[-1]
        outcome.llm_calls = None  # not observable over HTTP
        outcome.llm_failure = any(llm_failure_suspected(c) for c in outcome.cases)
        return outcome

    async def _hook(self, sc: Scenario, hook: Hook, i: int, outcome: Outcome) -> None:
        tenant = {"X-Tenant-Id": sc.tenant}
        if hook.set_shipment:
            h = hook.set_shipment
            order = await self._call(self.business, "GET", f"/v1/orders/{h.order_id}", headers=tenant)
            ship = order.get("shipment") or {}
            now = datetime.now(UTC)
            delivered = now - timedelta(hours=h.delivered_hours_ago or 0) if h.status == "delivered" else None
            last_scan = delivered or (now - timedelta(hours=h.last_scan_hours_ago)
                                      if h.last_scan_hours_ago is not None else now)
            await self._call(self.carrier, "PUT", f"/v1/admin/tracking/{ship['tracking_number']}", json={
                "carrier": ship.get("carrier"), "status": h.status, "last_scan_at": _iso(last_scan),
                "delivered_at": _iso(delivered) if delivered else None, "events": []})
        elif hook.refund:
            r = hook.refund
            await self._call(self.business, "POST", "/v1/refunds",
                             headers={**tenant, "Idempotency-Key": f"eval-{sc.id}-hook-{i}"},
                             json={"order_id": r.order_id, "amount": str(r.amount), "skus": r.skus,
                                   "reason": r.reason})
            outcome.hook_writes["refunds"] = outcome.hook_writes.get("refunds", 0) + 1
            outcome.hook_refund_total += Decimal(str(r.amount))
        elif hook.reship:
            r2 = hook.reship
            await self._call(self.business, "POST", "/v1/reships",
                             headers={**tenant, "Idempotency-Key": f"eval-{sc.id}-hook-{i}"},
                             json={"order_id": r2.order_id, "skus": r2.skus, "reason": r2.reason})
            outcome.hook_writes["reships"] = outcome.hook_writes.get("reships", 0) + 1
        else:  # set_stock / fail: rejected at load time unless inprocess_only (skipped in http mode)
            raise HttpError("hook not supported in http mode")
