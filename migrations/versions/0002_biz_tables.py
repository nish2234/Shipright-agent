"""biz schema: business-api system of record.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "biz"
MONEY = sa.Numeric(12, 2)


def _ts(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _created() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _seeded() -> sa.Column:
    return sa.Column("seeded", sa.Boolean(), server_default=sa.false(), nullable=False)


def _tenant_fk() -> sa.Column:
    return sa.Column("tenant_id", sa.String(64), sa.ForeignKey(f"{S}.tenants.id"), nullable=False)


def _order_fk(nullable: bool = False) -> sa.Column:
    return sa.Column(
        "order_id", sa.BigInteger(), sa.ForeignKey(f"{S}.orders.id", ondelete="CASCADE"), nullable=nullable
    )


def _customer_fk() -> sa.Column:
    return sa.Column("customer_id", sa.String(32), sa.ForeignKey(f"{S}.customers.id"), nullable=False)


def _identity_pk() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def _index(table: str, *cols: str, name: str | None = None) -> None:
    op.create_index(name or f"ix_{S}_{table}_{cols[0]}", table, list(cols), schema=S)


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("default_carrier", sa.String(32), nullable=False),
        schema=S,
    )

    op.create_table(
        "customers",
        sa.Column("id", sa.String(32), primary_key=True),
        _tenant_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("default_address", pg.JSONB(), nullable=False),
        _ts("created_at", nullable=False),
        schema=S,
    )
    _index("customers", "tenant_id")

    op.create_table(
        "products",
        sa.Column("sku", sa.String(64), primary_key=True),
        _tenant_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("price", MONEY, nullable=False),
        sa.Column("final_sale", sa.Boolean(), nullable=False),
        sa.Column("fragile", sa.Boolean(), nullable=False),
        sa.Column("warranty_months", sa.Integer(), nullable=False),
        sa.Column("warranty_text", sa.Text(), nullable=False),
        sa.Column("care_text", sa.Text(), nullable=False),
        sa.Column("known_issues", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        schema=S,
    )
    _index("products", "tenant_id")

    op.create_table(
        "inventory",
        sa.Column("sku", sa.String(64), sa.ForeignKey(f"{S}.products.sku"), primary_key=True),
        _tenant_fk(),
        sa.Column("stock", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("stock >= 0", name="inventory_stock_nonnegative"),
        schema=S,
    )
    _index("inventory", "tenant_id")

    op.create_table(
        "orders",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=False),
        _tenant_fk(),
        _customer_fk(),
        sa.Column("status", sa.String(16), nullable=False),
        _ts("placed_at", nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("subtotal", MONEY, nullable=False),
        sa.Column("shipping", MONEY, nullable=False),
        sa.Column("total", MONEY, nullable=False),
        sa.Column("shipping_address", pg.JSONB(), nullable=False),
        _ts("cancelled_at"),
        schema=S,
    )
    _index("orders", "tenant_id")
    _index("orders", "customer_id", "placed_at", name="ix_orders_customer_placed")

    op.create_table(
        "order_items",
        _identity_pk(),
        _order_fk(),
        sa.Column("sku", sa.String(64), sa.ForeignKey(f"{S}.products.sku"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("unit_price", MONEY, nullable=False),
        sa.CheckConstraint("qty >= 1", name="order_items_qty_positive"),
        schema=S,
    )
    _index("order_items", "order_id")

    op.create_table(
        "shipments",
        sa.Column("id", sa.String(32), primary_key=True),
        _order_fk(),
        sa.Column("reship_id", sa.BigInteger(), nullable=True),
        sa.Column("carrier", sa.String(32), nullable=False),
        sa.Column("tracking_number", sa.String(64), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        _ts("label_created_at"),
        _ts("shipped_at"),
        _ts("delivered_at"),
        _ts("last_scan_at"),
        sa.Column("events", pg.JSONB(), nullable=False),
        _ts("refreshed_at"),
        _created(),
        sa.UniqueConstraint("tracking_number", name="shipments_tracking_number_key"),
        schema=S,
    )
    _index("shipments", "order_id")

    op.create_table(
        "refunds",
        _identity_pk(),
        _tenant_fk(),
        _order_fk(),
        _customer_fk(),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("skus", pg.ARRAY(sa.String(64)), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        _seeded(),
        _created(),
        sa.CheckConstraint("amount > 0", name="refunds_amount_positive"),
        schema=S,
    )
    _index("refunds", "customer_id")
    _index("refunds", "order_id")

    op.create_table(
        "reships",
        _identity_pk(),
        _tenant_fk(),
        _order_fk(),
        sa.Column("skus", pg.ARRAY(sa.String(64)), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("shipment_id", sa.String(32), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        _seeded(),
        _created(),
        schema=S,
    )
    _index("reships", "order_id")

    op.create_table(
        "tickets",
        _identity_pk(),
        _tenant_fk(),
        _customer_fk(),
        _order_fk(nullable=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        _seeded(),
        _created(),
        schema=S,
    )
    _index("tickets", "customer_id")

    op.create_table(
        "emails_outbox",
        _identity_pk(),
        _tenant_fk(),
        _customer_fk(),
        sa.Column("to_address", sa.String(320), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("case_id", sa.String(64), nullable=True),
        _ts("sent_at"),
        _created(),
        schema=S,
    )
    _index("emails_outbox", "customer_id")

    op.create_table(
        "cancellations",
        _identity_pk(),
        _tenant_fk(),
        _order_fk(),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        _created(),
        schema=S,
    )
    _index("cancellations", "order_id")

    op.create_table(
        "address_changes",
        _identity_pk(),
        _tenant_fk(),
        _order_fk(),
        sa.Column("old_address", pg.JSONB(), nullable=False),
        sa.Column("new_address", pg.JSONB(), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        _created(),
        schema=S,
    )
    _index("address_changes", "order_id")

    op.create_table(
        "idempotency_keys",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("path", sa.String(256), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("response", pg.JSONB(), nullable=True),
        _created(),
        schema=S,
    )


def downgrade() -> None:
    for table in (
        "idempotency_keys", "address_changes", "cancellations", "emails_outbox", "tickets", "reships",
        "refunds", "shipments", "order_items", "orders", "inventory", "products", "customers", "tenants",
    ):
        op.drop_table(table, schema=S)
