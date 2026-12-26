"""Alembic environment for all ShipRight schemas (biz, carrier, agent, kb).

The URL is read from DATABASE_URL via business-api settings (env var or .env). It is passed to
the engine directly, never through alembic.ini, so URL-encoded passwords ('%40') are safe.
"""

from __future__ import annotations

from agent.rag.models import Base as KbBase
from agent.store.tables import metadata as AgentMetadata
from alembic import context
from business_api.config import get_settings
from business_api.models import Base as BizBase
from carrier_mock.models import Base as CarrierBase
from sqlalchemy import create_engine, pool

OWNED_SCHEMAS = {"biz", "carrier", "agent", "kb"}
target_metadata = [BizBase.metadata, CarrierBase.metadata, KbBase.metadata, AgentMetadata]


def include_name(name, type_, parent_names):
    # Only ever look at our schemas; Supabase has auth/storage/realtime/... that we must not touch.
    if type_ == "schema":
        return name in OWNED_SCHEMAS
    return True


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=target_metadata,
        include_schemas=True,
        include_name=include_name,
        version_table_schema="public",
        compare_type=True,
        **kwargs,
    )


def run_offline() -> None:
    _configure(url="postgresql+psycopg://offline/offline", literal_binds=True, dialect_name="postgresql")
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    engine = create_engine(get_settings().database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
