"""Thin async client for business-api (docs/API.md §2).

The agent integrates with business-api exactly like an FDE would with a customer's system:
HTTP only, tenant header on every call, Idempotency-Key on every write.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from ..config import Settings, get_settings
from ..errors import ApiError


class BusinessApiClient:
    def __init__(self, tenant_id: str, settings: Settings | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        s = settings or get_settings()
        headers = {"X-Tenant-Id": tenant_id}
        if s.service_api_key:
            headers["X-Api-Key"] = s.service_api_key
        self._http = httpx.AsyncClient(base_url=s.business_api_url, headers=headers,
                                       timeout=s.business_api_timeout_s, transport=transport)

    async def __aenter__(self) -> BusinessApiClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    # ---------- internals ----------

    READ_ATTEMPTS = 2          # reads are safe to retry; writes are retried by stage E (same key)
    READ_RETRY_DELAY_S = 0.3
    _TRANSIENT = {429, 502, 503, 504}

    async def _request(self, method: str, path: str, *, idempotency_key: str | None = None,
                       **kwargs: Any) -> Any:
        attempts = self.READ_ATTEMPTS if method == "GET" else 1
        for attempt in range(1, attempts + 1):
            try:
                return await self._request_once(method, path, idempotency_key=idempotency_key, **kwargs)
            except ApiError as e:
                transient = (e.code == "upstream_unavailable"
                             or e.details.get("http_status") in self._TRANSIENT)
                if not transient or attempt == attempts:
                    raise
                await asyncio.sleep(self.READ_RETRY_DELAY_S)
        raise AssertionError("unreachable")

    async def _request_once(self, method: str, path: str, *, idempotency_key: str | None = None,
                            **kwargs: Any) -> Any:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        try:
            r = await self._http.request(method, path, headers=headers, **kwargs)
        except httpx.TimeoutException as e:
            raise ApiError(503, "upstream_unavailable", f"business-api timeout: {path}") from e
        except httpx.TransportError as e:
            raise ApiError(503, "upstream_unavailable", f"business-api unreachable: {path}") from e
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            err = (r.json().get("error") if r.headers.get("content-type", "").startswith(
                "application/json") else None) or {}
            details = err.get("details") or {}
            if r.status_code in self._TRANSIENT:
                details = {**details, "http_status": r.status_code}
            raise ApiError(r.status_code if r.status_code < 500 else 502,
                           err.get("code", "upstream_error"),
                           err.get("message", f"business-api {r.status_code} on {path}"),
                           details)
        return r.json()

    # ---------- reads ----------

    async def list_customers(self, limit: int = 50) -> list[dict]:
        return await self._request("GET", "/v1/customers", params={"limit": limit}) or []

    async def get_customer(self, customer_id: str) -> dict | None:
        return await self._request("GET", f"/v1/customers/{customer_id}")

    async def list_customer_orders(self, customer_id: str, limit: int = 10) -> list[dict]:
        path = f"/v1/customers/{customer_id}/orders"
        return await self._request("GET", path, params={"limit": limit}) or []

    async def list_customer_refunds(self, customer_id: str, since_days: int) -> list[dict]:
        path = f"/v1/customers/{customer_id}/refunds"
        return await self._request("GET", path, params={"since_days": since_days}) or []

    async def list_customer_tickets(self, customer_id: str, status: str = "open") -> list[dict]:
        path = f"/v1/customers/{customer_id}/tickets"
        return await self._request("GET", path, params={"status": status}) or []

    async def get_order(self, order_id: int) -> dict | None:
        return await self._request("GET", f"/v1/orders/{order_id}")

    async def get_shipment(self, order_id: int) -> dict | None:
        return await self._request("GET", f"/v1/orders/{order_id}/shipment")

    async def get_product(self, sku: str) -> dict | None:
        return await self._request("GET", f"/v1/products/{sku}")

    async def list_products(self, updated_since: str | None = None) -> list[dict]:
        params = {"updated_since": updated_since} if updated_since else None
        return await self._request("GET", "/v1/products", params=params) or []

    # ---------- writes (Idempotency-Key required) ----------

    async def create_ticket(self, body: dict, *, key: str) -> dict:
        return await self._request("POST", "/v1/tickets", json=body, idempotency_key=key)

    async def issue_refund(self, body: dict, *, key: str) -> dict:
        return await self._request("POST", "/v1/refunds", json=body, idempotency_key=key)

    async def reship_order(self, body: dict, *, key: str) -> dict:
        return await self._request("POST", "/v1/reships", json=body, idempotency_key=key)

    async def cancel_order(self, order_id: int, body: dict, *, key: str) -> dict:
        path = f"/v1/orders/{order_id}/cancel"
        return await self._request("POST", path, json=body, idempotency_key=key)

    async def update_address(self, order_id: int, body: dict, *, key: str) -> dict:
        path = f"/v1/orders/{order_id}/address"
        return await self._request("POST", path, json=body, idempotency_key=key)

    async def send_email(self, body: dict, *, key: str) -> dict:
        return await self._request("POST", "/v1/emails", json=body, idempotency_key=key)
