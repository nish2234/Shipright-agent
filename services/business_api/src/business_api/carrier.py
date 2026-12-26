"""HTTP client for carrier-mock (docs/API.md §3). business-api is its only caller."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import httpx

from .config import get_settings


class CarrierError(Exception):
    """Carrier unreachable, timed out, or returned an error."""

    def __init__(self, message: str, *, unavailable: bool):
        super().__init__(message)
        self.unavailable = unavailable


class CarrierClient:
    def __init__(self, http: httpx.Client, admin_key: str = ""):
        self._http = http
        self._admin = {"X-Admin-Key": admin_key} if admin_key else {}

    def _call(self, method: str, path: str, *, admin: bool = False, allow_404: bool = False,
              **kwargs: Any) -> Any:
        try:
            r = self._http.request(method, path, headers=self._admin if admin else None, **kwargs)
        except httpx.TimeoutException as e:
            raise CarrierError(f"carrier timeout on {path}", unavailable=True) from e
        except httpx.TransportError as e:
            raise CarrierError(f"carrier unreachable on {path}", unavailable=True) from e
        if r.status_code == 404 and allow_404:
            return None
        if r.status_code >= 400:
            raise CarrierError(f"carrier returned {r.status_code} on {path}",
                               unavailable=r.status_code in (503, 504))
        return r.json()

    def get_tracking(self, tracking_number: str) -> dict[str, Any] | None:
        return self._call("GET", f"/v1/tracking/{tracking_number}", allow_404=True)

    def create_label(self, *, carrier: str, reference: str, to: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", "/v1/labels", json={"carrier": carrier, "reference": reference, "to": to})

    def reset(self) -> None:
        self._call("POST", "/v1/admin/reset", admin=True)

    def bulk_upsert(self, items: list[dict[str, Any]]) -> int:
        return self._call("POST", "/v1/admin/tracking/bulk", admin=True, json={"items": items})["count"]


@lru_cache
def _http() -> httpx.Client:
    s = get_settings()
    return httpx.Client(base_url=s.carrier_api_url, timeout=s.carrier_timeout_s)


def get_carrier() -> CarrierClient:
    """FastAPI dependency (tests override it with a client bound to the carrier-mock app)."""
    return CarrierClient(_http(), admin_key=get_settings().admin_api_key)
