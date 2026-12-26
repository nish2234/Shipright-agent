"""In-memory fakes of business-api and the retriever (tests, evals, demo mode).

FakeBusinessApi
    Implements every BusinessApiClient method the pipeline uses (ContextSource, FactSource,
    WriteTarget, send_email) with the same contract as the real client: JSON dicts shaped exactly
    like business-api responses (built with `business_api.schemas`), `None` on 404, `ApiError` on
    other errors. Tenant-scoped like the real client: resources of another tenant are 404.

    Data comes from the real seed builder (`business_api.seed.dataset.build_dataset`), so the
    demo personas (seed/fixtures/demo.yaml) and their relative timelines are identical to
    `make seed`, and scenario overlays use the docs/API.md §2.4 format:

        api = FakeBusinessApi.demo("acme-outdoor")                 # catalog + all demo personas
        api = FakeBusinessApi.seeded("acme-outdoor", demo=False, overlay={
            "customers": [{"id": "C-9001", "tenant_id": "acme-outdoor", "created_days_ago": 700}],
            "orders": [{"id": 4412, "customer_id": "C-9001", "items": [{"sku": "ACM-TENT-X2"}],
                        "placed_days_ago": 7, "shipment": {"status": "delivered"}}],
        })

    Writes enforce physical truth like business-api/ops.py (refund <= refundable, skus in order,
    stock for reships, cancel/address only while pending|label_created), validate bodies with the
    real request schemas (-> 422), and are idempotent per key (same key + same body -> stored
    response, no second effect; same key + different body -> 409 idempotency_conflict).

    Fault injection: `api.fail("issue_refund", unavailable(), unavailable())` makes the next two
    calls raise. Queue items: an Exception (raised), or `None` (the call returns None, i.e. 404).
    `fail(..., after_effect=True)` applies the write first, then raises (lost response): a retry
    with the same key replays the stored response.

    Inspection: `calls` (Call(method, args, key) per attempt), `snapshot()` (writes since
    construction, like GET /v1/admin/snapshot), `replays` (keys answered from the idempotency store).

FakeRetriever
    Returns real KB sections (tenant policy doc + the tenant's carrier doc) as Passages with
    score 0.8; `set(...)` / `empty()` / `fail(exc)` to change behaviour; records `queries`.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from business_api import schemas as s
from business_api.seed.dataset import FIXTURES_DIR, Dataset, build_dataset, load_demo_overlay
from pydantic import BaseModel, ValidationError

from agent.errors import ApiError
from agent.models import Passage
from agent.policy.loader import tenants_dir
from agent.rag.chunker import parse_markdown

CANCELLABLE = ("pending", "label_created")
TRACKING_PREFIX = {"swiftship": "SW", "parcelgo": "PG"}
DEMO_CUSTOMERS = {
    "acme-outdoor": [f"C-{n}" for n in range(101, 113)],
    "luxe-home": [f"C-{n}" for n in range(201, 211)],
}


def api_error(status: int, code: str | None = None, message: str | None = None) -> ApiError:
    codes = {404: "not_found", 409: "invalid_state", 422: "validation_error", 429: "rate_limited",
             502: "upstream_error", 503: "upstream_unavailable"}
    return ApiError(status, code or codes.get(status, "error"), message or f"injected {status}")


def unavailable() -> ApiError:
    return api_error(503, "upstream_unavailable", "business-api unreachable")


class Call(NamedTuple):
    method: str
    args: dict[str, Any]
    key: str | None = None


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


class FakeBusinessApi:
    def __init__(self, tenant_id: str = "acme-outdoor", *, now: datetime | None = None):
        self.tenant_id = tenant_id
        self.now = (now or datetime.now(UTC)).replace(microsecond=0)
        self.customers: dict[str, dict[str, Any]] = {}
        self.orders: dict[int, dict[str, Any]] = {}             # Order JSON (cached shipment)
        self.live_shipments: dict[int, dict[str, Any]] = {}     # carrier view; wins in get_shipment
        self.products: dict[str, dict[str, Any]] = {}
        self.tickets: dict[str, dict[str, Any]] = {}
        self.emails: list[dict[str, Any]] = []
        self.calls: list[Call] = []
        self.replays: list[str] = []
        self._faults: dict[str, deque[tuple[Exception | None, bool]]] = defaultdict(deque)
        self._idem: dict[tuple[str, str], tuple[str, Any]] = {}
        self._writes: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._ids = {"T": 1000, "R": 1000, "RS": 1000, "E": 1000}

    # ---------- builders ----------

    @classmethod
    def seeded(cls, tenant_id: str = "acme-outdoor", *, demo: bool = True,
               overlay: dict[str, Any] | s.SeedOverlay | None = None,
               now: datetime | None = None) -> FakeBusinessApi:
        """Catalog (+ demo personas) (+ scenario overlay) built by the real seed code."""
        api = cls(tenant_id, now=now)
        parts = [load_demo_overlay()] if demo else []
        if overlay is not None:
            parts.append(overlay if isinstance(overlay, s.SeedOverlay)
                         else s.SeedOverlay.model_validate(overlay))
        merged = s.SeedOverlay(**{
            field: [row for p in parts for row in getattr(p, field)] for field in s.SeedOverlay.model_fields
        })
        api.load(build_dataset(base="empty", overlay=merged, now=api.now))
        return api

    @classmethod
    def demo(cls, tenant_id: str = "acme-outdoor", *, now: datetime | None = None) -> FakeBusinessApi:
        return cls.seeded(tenant_id, demo=True, now=now)

    def load(self, ds: Dataset) -> None:
        """Import a seed Dataset (all tenants; reads are filtered by self.tenant_id)."""
        stock = {i["sku"]: i["stock"] for i in ds.inventory}
        for p in ds.products:
            self.products[p["sku"]] = _dump(s.Product(
                sku=p["sku"], tenant_id=p["tenant_id"], name=p["name"], category=p["category"],
                price=p["price"], final_sale=p["final_sale"], fragile=p["fragile"],
                warranty_months=p["warranty_months"], warranty_text=p["warranty_text"],
                care_text=p["care_text"], known_issues=p["known_issues"], stock=stock.get(p["sku"], 0),
                updated_at=p["updated_at"]))
        for c in ds.customers:
            self.customers[c["id"]] = _dump(s.Customer(
                id=c["id"], tenant_id=c["tenant_id"], name=c["name"], email=c["email"],
                created_at=c["created_at"], default_address=s.Address(**c["default_address"])))

        ships = {sh["id"]: sh for sh in ds.shipments}
        items: dict[int, list[s.OrderItem]] = defaultdict(list)
        for i in ds.order_items:
            items[i["order_id"]].append(s.OrderItem(sku=i["sku"], name=i["name"], qty=i["qty"],
                                                    unit_price=i["unit_price"],
                                                    line_total=i["unit_price"] * i["qty"]))
        refunds: dict[int, list[s.Refund]] = defaultdict(list)
        for r in ds.refunds:
            refunds[r["order_id"]].append(s.Refund(
                id=f"R-{r['id']}", order_id=r["order_id"], amount=r["amount"], skus=r["skus"],
                reason=r["reason"], status=r["status"], case_id=r["case_id"], created_at=r["created_at"]))
        reships: dict[int, list[s.Reship]] = defaultdict(list)
        for rs in ds.reships:
            reships[rs["order_id"]].append(s.Reship(
                id=f"RS-{rs['id']}", order_id=rs["order_id"], skus=rs["skus"], reason=rs["reason"],
                status=rs["status"], shipment=self._shipment_model(ships[rs["shipment_id"]]),
                case_id=rs["case_id"], created_at=rs["created_at"]))
        for o in ds.orders:
            self.orders[o["id"]] = _dump(s.Order(
                id=o["id"], tenant_id=o["tenant_id"], customer_id=o["customer_id"], status=o["status"],
                placed_at=o["placed_at"], currency=o["currency"], subtotal=o["subtotal"],
                shipping=o["shipping"], total=o["total"],
                shipping_address=s.Address(**o["shipping_address"]), items=items[o["id"]],
                shipment=self._shipment_model(ships[f"S-{o['id']}"]),
                refunds=refunds[o["id"]], reships=reships[o["id"]]))
        for t in ds.tickets:
            self.tickets[f"T-{t['id']}"] = _dump(s.Ticket(
                id=f"T-{t['id']}", customer_id=t["customer_id"], order_id=t["order_id"],
                category=t["category"], summary=t["summary"], priority=t["priority"], status=t["status"],
                case_id=t["case_id"], created_at=t["created_at"]))

    @staticmethod
    def _shipment_model(row: dict[str, Any]) -> s.Shipment:
        return s.Shipment(
            id=row["id"], order_id=row["order_id"], carrier=row["carrier"],
            tracking_number=row["tracking_number"], status=row["status"],
            label_created_at=row["label_created_at"], shipped_at=row["shipped_at"],
            delivered_at=row["delivered_at"], last_scan_at=row["last_scan_at"],
            events=[s.ShipmentEvent(**e) for e in row["events"] or []])

    # ---------- test controls ----------

    def fail(self, method: str, *errors: Exception | None, after_effect: bool = False) -> None:
        """Queue outcomes for the next calls of `method` (Exception -> raised, None -> 404)."""
        for e in errors:
            self._faults[method].append((e, after_effect))

    def set_shipment(self, order_id: int, **fields: Any) -> dict[str, Any]:
        """Simulate carrier progress: live tracking changes, the order's cached copy does not."""
        ship = copy.deepcopy(self.live_shipments.get(order_id) or self.orders[order_id]["shipment"])
        for k, v in fields.items():
            ship[k] = _iso(v) if isinstance(v, datetime) else v
        self.live_shipments[order_id] = _dump(s.Shipment.model_validate(ship))
        return ship

    def set_stock(self, sku: str, stock: int) -> None:
        self.products[sku]["stock"] = stock

    def calls_to(self, method: str) -> list[Call]:
        return [c for c in self.calls if c.method == method]

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        keys = ("refunds", "reships", "tickets", "emails", "cancellations", "address_changes")
        return {k: copy.deepcopy(self._writes.get(k, [])) for k in keys}

    # ---------- internals ----------

    async def _enter(self, method: str, args: dict[str, Any], key: str | None = None,
                     ) -> tuple[bool, Exception | None]:
        """Record the call; pop an injected fault. Returns (return_none, error_after_effect)."""
        self.calls.append(Call(method, copy.deepcopy(args), key))
        await asyncio.sleep(0)  # yield like real I/O so concurrency is exercised
        if not self._faults[method]:
            return False, None
        err, after = self._faults[method].popleft()
        if err is None:
            return True, None
        if after:
            return False, err
        raise err

    def _customer(self, customer_id: str) -> dict[str, Any] | None:
        c = self.customers.get(customer_id)
        return c if c and c["tenant_id"] == self.tenant_id else None

    def _order(self, order_id: int) -> dict[str, Any] | None:
        o = self.orders.get(order_id)
        return o if o and o["tenant_id"] == self.tenant_id else None

    def _live(self, order_id: int) -> dict[str, Any]:
        return self.live_shipments.get(order_id) or self.orders[order_id]["shipment"]

    def _next_id(self, prefix: str) -> str:
        self._ids[prefix] += 1
        return f"{prefix}-{self._ids[prefix]}"

    @staticmethod
    def _validate(schema: type[BaseModel], body: dict) -> Any:
        try:
            return schema.model_validate(body)
        except ValidationError as e:
            raise ApiError(422, "validation_error", "Request validation failed",
                           {"errors": json.loads(e.json())}) from e

    async def _write(self, method: str, path: str, schema: type[BaseModel], body: dict, key: str,
                     handler: Any, **args: Any) -> dict | None:
        return_none, late_error = await self._enter(method, {**args, "body": body}, key)
        if return_none:
            return None
        if not key:
            raise ApiError(400, "bad_request", "Idempotency-Key header is required")
        parsed = self._validate(schema, body)
        digest = json.dumps({"path": path, "body": parsed.model_dump(mode="json")}, sort_keys=True)
        stored = self._idem.get((self.tenant_id, key))
        if stored is not None:
            if stored[0] != digest:
                raise ApiError(409, "idempotency_conflict",
                               "Idempotency-Key was already used with a different request", {"key": key})
            self.replays.append(key)
            result = copy.deepcopy(stored[1])
        else:
            result = handler(parsed)  # raises ApiError / returns None (404) without storing the key
            if result is None:
                return None
            self._idem[(self.tenant_id, key)] = (digest, copy.deepcopy(result))
        if late_error is not None:
            raise late_error
        return copy.deepcopy(result)

    def _check_skus(self, order: dict[str, Any], skus: list[str]) -> None:
        missing = sorted(set(skus) - {i["sku"] for i in order["items"]})
        if missing:
            raise ApiError(409, "invalid_state", f"Order {order['id']} has no items {missing}",
                           {"missing_skus": missing})

    @staticmethod
    def _refundable(order: dict[str, Any]) -> Decimal:
        return Decimal(order["total"]) - sum((Decimal(r["amount"]) for r in order["refunds"]), Decimal("0"))

    def _require_not_shipped(self, order: dict[str, Any], action: str) -> None:
        if order["status"] == "cancelled":
            raise ApiError(409, "invalid_state", f"Order {order['id']} is already cancelled",
                           {"order_status": "cancelled"})
        status = self._live(order["id"])["status"]
        if status not in CANCELLABLE:
            raise ApiError(409, "invalid_state",
                           f"Order {order['id']} has shipped ({status}) and cannot {action}",
                           {"shipment_status": status})

    # ---------- reads (BusinessApiClient contract) ----------

    async def list_customers(self, limit: int = 50) -> list[dict]:
        await self._enter("list_customers", {"limit": limit})
        rows = [c for c in self.customers.values() if c["tenant_id"] == self.tenant_id]
        rows.sort(key=lambda c: (len(c["id"]), c["id"]))
        return copy.deepcopy(rows[:limit])

    async def get_customer(self, customer_id: str) -> dict | None:
        if (await self._enter("get_customer", {"customer_id": customer_id}))[0]:
            return None
        return copy.deepcopy(self._customer(customer_id))

    async def list_customer_orders(self, customer_id: str, limit: int = 10) -> list[dict]:
        if (await self._enter("list_customer_orders", {"customer_id": customer_id, "limit": limit}))[0]:
            return []
        if not self._customer(customer_id):
            return []
        rows = [o for o in self.orders.values()
                if o["customer_id"] == customer_id and o["tenant_id"] == self.tenant_id]
        rows.sort(key=lambda o: (_ts(o["placed_at"]), o["id"]), reverse=True)
        return [_dump(s.OrderSummary(
            id=o["id"], placed_at=o["placed_at"], status=o["status"], total=o["total"],
            item_names=[i["name"] for i in o["items"]], shipment_status=o["shipment"]["status"],
        )) for o in rows[:limit]]

    async def list_customer_refunds(self, customer_id: str, since_days: int) -> list[dict]:
        args = {"customer_id": customer_id, "since_days": since_days}
        if (await self._enter("list_customer_refunds", args))[0] or not self._customer(customer_id):
            return []
        since = self.now - timedelta(days=since_days)
        rows = [r for o in self.orders.values()
                if o["customer_id"] == customer_id and o["tenant_id"] == self.tenant_id
                for r in o["refunds"] if _ts(r["created_at"]) >= since]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return copy.deepcopy(rows)

    async def list_customer_tickets(self, customer_id: str, status: str = "open") -> list[dict]:
        args = {"customer_id": customer_id, "status": status}
        if (await self._enter("list_customer_tickets", args))[0] or not self._customer(customer_id):
            return []
        rows = [t for t in self.tickets.values()
                if t["customer_id"] == customer_id and (not status or t["status"] == status)]
        rows.sort(key=lambda t: t["created_at"], reverse=True)
        return copy.deepcopy(rows)

    async def get_order(self, order_id: int) -> dict | None:
        if (await self._enter("get_order", {"order_id": order_id}))[0]:
            return None
        return copy.deepcopy(self._order(order_id))

    async def get_shipment(self, order_id: int) -> dict | None:
        if (await self._enter("get_shipment", {"order_id": order_id}))[0] or not self._order(order_id):
            return None
        return copy.deepcopy(self._live(order_id))

    async def get_product(self, sku: str) -> dict | None:
        if (await self._enter("get_product", {"sku": sku}))[0]:
            return None
        p = self.products.get(sku)
        return copy.deepcopy(p) if p and p["tenant_id"] == self.tenant_id else None

    async def list_products(self, updated_since: str | None = None) -> list[dict]:
        await self._enter("list_products", {"updated_since": updated_since})
        since = _ts(updated_since)
        rows = [p for p in self.products.values() if p["tenant_id"] == self.tenant_id
                and (since is None or _ts(p["updated_at"]) > since)]
        return copy.deepcopy(sorted(rows, key=lambda p: p["sku"]))

    # ---------- writes (Idempotency-Key required) ----------

    async def create_ticket(self, body: dict, *, key: str) -> dict | None:
        def handle(b: s.TicketCreate) -> dict | None:
            if not self._customer(b.customer_id):
                return None
            if b.order_id is not None:
                order = self._order(b.order_id)
                if order is None:
                    return None
                if order["customer_id"] != b.customer_id:
                    raise ApiError(409, "invalid_state",
                                   f"Order {b.order_id} does not belong to customer {b.customer_id}")
            ticket = _dump(s.Ticket(id=self._next_id("T"), customer_id=b.customer_id, order_id=b.order_id,
                                    category=b.category, summary=b.summary, priority=b.priority,
                                    status="open", case_id=b.case_id, created_at=self.now))
            self.tickets[ticket["id"]] = ticket
            self._writes["tickets"].append(ticket)
            return ticket
        return await self._write("create_ticket", "/v1/tickets", s.TicketCreate, body, key, handle)

    async def issue_refund(self, body: dict, *, key: str) -> dict | None:
        def handle(b: s.RefundCreate) -> dict | None:
            order = self._order(b.order_id)
            if order is None:
                return None
            self._check_skus(order, b.skus)
            remaining = self._refundable(order)
            if b.amount > remaining:
                raise ApiError(409, "invalid_state",
                               f"Refund {b.amount} exceeds refundable remainder {remaining} on order "
                               f"{order['id']}", {"refundable": str(remaining), "requested": str(b.amount)})
            refund = _dump(s.Refund(id=self._next_id("R"), order_id=order["id"], amount=b.amount,
                                    skus=list(b.skus), reason=b.reason, status="issued",
                                    case_id=b.case_id, created_at=self.now))
            order["refunds"].append(refund)
            self._writes["refunds"].append(refund)
            return refund
        return await self._write("issue_refund", "/v1/refunds", s.RefundCreate, body, key, handle)

    async def reship_order(self, body: dict, *, key: str) -> dict | None:
        def handle(b: s.ReshipCreate) -> dict | None:
            order = self._order(b.order_id)
            if order is None:
                return None
            if order["status"] == "cancelled":
                raise ApiError(409, "invalid_state", f"Order {order['id']} is cancelled",
                               {"order_status": "cancelled"})
            skus = list(dict.fromkeys(b.skus))
            self._check_skus(order, skus)
            qty = {sku: sum(i["qty"] for i in order["items"] if i["sku"] == sku) for sku in skus}
            short = {sku: {"stock": self.products.get(sku, {}).get("stock", 0), "needed": n}
                     for sku, n in qty.items() if self.products.get(sku, {}).get("stock", 0) < n}
            if short:
                raise ApiError(409, "invalid_state", f"Out of stock: {sorted(short)}",
                               {"out_of_stock": short})
            for sku, n in qty.items():
                self.products[sku]["stock"] -= n
                self.products[sku]["updated_at"] = _iso(self.now)
            rid = self._next_id("RS")
            carrier = order["shipment"]["carrier"]
            shipment = s.Shipment(
                id=f"S-{rid.replace('-', '')}", order_id=order["id"], carrier=carrier,
                tracking_number=f"{TRACKING_PREFIX[carrier]}9{self._ids['RS']:08d}", status="label_created",
                label_created_at=self.now,
                events=[s.ShipmentEvent(status="label_created", at=self.now,
                                        note=f"Replacement for order {order['id']}")])
            reship = _dump(s.Reship(id=rid, order_id=order["id"], skus=skus, reason=b.reason,
                                    status="created", shipment=shipment, case_id=b.case_id,
                                    created_at=self.now))
            order["reships"].append(reship)
            self._writes["reships"].append(reship)
            return reship
        return await self._write("reship_order", "/v1/reships", s.ReshipCreate, body, key, handle)

    async def cancel_order(self, order_id: int, body: dict, *, key: str) -> dict | None:
        def handle(b: s.CancelOrder) -> dict | None:
            order = self._order(order_id)
            if order is None:
                return None
            self._require_not_shipped(order, "be cancelled")
            remaining = self._refundable(order)
            if remaining > 0:
                refund = _dump(s.Refund(id=self._next_id("R"), order_id=order_id, amount=remaining,
                                        skus=[], reason="cancelled", status="issued", case_id=b.case_id,
                                        created_at=self.now))
                order["refunds"].append(refund)
                self._writes["refunds"].append(refund)
            order["status"] = "cancelled"
            self._writes["cancellations"].append({"order_id": order_id, "at": _iso(self.now)})
            return copy.deepcopy(order)
        path = f"/v1/orders/{order_id}/cancel"
        return await self._write("cancel_order", path, s.CancelOrder, body, key, handle, order_id=order_id)

    async def update_address(self, order_id: int, body: dict, *, key: str) -> dict | None:
        def handle(b: s.AddressChange) -> dict | None:
            order = self._order(order_id)
            if order is None:
                return None
            self._require_not_shipped(order, "change address")
            order["shipping_address"] = b.address.model_dump(mode="json")
            self._writes["address_changes"].append(
                {"order_id": order_id, "address": order["shipping_address"], "at": _iso(self.now)})
            return copy.deepcopy(order)
        path = f"/v1/orders/{order_id}/address"
        return await self._write("update_address", path, s.AddressChange, body, key, handle,
                                 order_id=order_id)

    async def send_email(self, body: dict, *, key: str) -> dict | None:
        def handle(b: s.EmailCreate) -> dict | None:
            customer = self._customer(b.customer_id)
            if customer is None:
                return None
            email = _dump(s.Email(id=self._next_id("E"), customer_id=customer["id"], to=customer["email"],
                                  subject=b.subject, body=b.body, status="sent", case_id=b.case_id,
                                  sent_at=self.now))
            self.emails.append(email)
            self._writes["emails"].append(email)
            return email
        return await self._write("send_email", "/v1/emails", s.EmailCreate, body, key, handle)


def demo_api(tenant_id: str = "acme-outdoor", *, now: datetime | None = None) -> FakeBusinessApi:
    return FakeBusinessApi.demo(tenant_id, now=now)


# ---------- retriever ----------

def _default_carrier(tenant_id: str) -> str:
    fixture = FIXTURES_DIR / tenant_id / "products.yaml"
    return yaml.safe_load(fixture.read_text())["default_carrier"] if fixture.is_file() else "swiftship"


def kb_passages(tenant_id: str, *, score: float = 0.8, root: Path | None = None) -> list[Passage]:
    """Every section of the tenant's policy doc + its default carrier's doc, as real citation ids,
    e.g. acme-outdoor/policy/returns-and-refunds#damaged-items@v1,
    _shared/carrier/swiftship-claims-and-sla#lost-packages@v1."""
    root = root or tenants_dir()
    docs = [root / tenant_id / "kb" / "policy" / "returns-and-refunds.md",
            root / "_shared" / "kb" / "carrier" / f"{_default_carrier(tenant_id)}-claims-and-sla.md"]
    out = []
    for path in docs:
        if not path.is_file():
            continue
        doc = parse_markdown(path, root)
        out += [Passage(citation_id=c.citation_id, corpus=doc.corpus,  # type: ignore[arg-type]
                        section_path=c.section_path, content=c.content, score=score) for c in doc.chunks]
    return out


def cite(tenant_id: str, section: str) -> str:
    """Citation id of a tenant policy section, e.g. cite("acme-outdoor", "damaged-items")."""
    return f"{tenant_id}/policy/returns-and-refunds#{section}@v1"


class FakeRetriever:
    """PassageSearch fake. Default: real KB sections per tenant with score 0.8."""

    def __init__(self, passages: dict[str, list[Passage]] | list[Passage] | None = None, *,
                 error: Exception | None = None, score: float = 0.8):
        self._fixed: dict[str, list[Passage]] | list[Passage] | None = passages
        self._score = score
        self.error = error
        self.queries: list[tuple[str, list[str]]] = []

    def set(self, passages: list[Passage], tenant_id: str | None = None) -> None:
        if tenant_id is None:
            self._fixed = list(passages)
        else:
            if not isinstance(self._fixed, dict):
                self._fixed = {}
            self._fixed[tenant_id] = list(passages)

    def empty(self) -> None:
        self._fixed = []

    def fail(self, error: Exception) -> None:
        self.error = error

    def passages_for(self, tenant_id: str) -> list[Passage]:
        if isinstance(self._fixed, list):
            return list(self._fixed)
        if isinstance(self._fixed, dict) and tenant_id in self._fixed:
            return list(self._fixed[tenant_id])
        return kb_passages(tenant_id, score=self._score)

    def search(self, tenant_id: str, queries: list[str], *, corpora: tuple[str, ...] | None = None,
               top_k: int | None = None) -> list[Passage]:
        self.queries.append((tenant_id, list(queries)))
        if self.error is not None:
            raise self.error
        out = [p for p in self.passages_for(tenant_id) if corpora is None or p.corpus in corpora]
        return out[:top_k] if top_k else out
