"""Hand-written migrations must build exactly the schema the ORM models describe (no DB needed).

Each migration's upgrade() runs against a recording `op` that turns create_table/create_index calls
into SQLAlchemy Table objects; those are compared with the models' metadata. `pytest -m db` also
checks the live database with Alembic's autogenerate comparison.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa
from agent.rag.models import Base as KbBase
from agent.store.tables import metadata as AgentMetadata
from business_api.models import Base as BizBase
from carrier_mock.models import Base as CarrierBase
from sqlalchemy.dialects import postgresql

ROOT = Path(__file__).resolve().parents[3]
VERSIONS = ROOT / "migrations" / "versions"
DIALECT = postgresql.dialect()


class RecordingOp:
    def __init__(self) -> None:
        self.metadata = sa.MetaData()
        self.statements: list[str] = []

    def create_table(self, name, *columns, schema=None, **kw):
        return sa.Table(name, self.metadata, *columns, schema=schema)

    def create_index(self, name, table, columns, schema=None, **kw):
        sa.Index(name, *[self.metadata.tables[f"{schema}.{table}"].c[c] for c in columns])

    def execute(self, sql):
        self.statements.append(str(sql))


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migrated() -> RecordingOp:
    rec = RecordingOp()
    modules = {m.revision: m for m in map(_load, sorted(VERSIONS.glob("*.py")))}
    rev = next(r for r, m in modules.items() if m.down_revision is None)
    while rev:
        module = modules[rev]
        module.op = rec
        module.upgrade()
        rev = next((r for r, m in modules.items() if m.down_revision == rev), None)
    return rec


def _describe(table: sa.Table) -> dict:
    def fk(col):
        return sorted((f"{f.column.table.fullname}.{f.column.name}", f.ondelete) for f in col.foreign_keys)

    return {
        "columns": {
            c.name: (
                c.type.compile(dialect=DIALECT),
                c.nullable,
                c.primary_key,
                c.identity is not None,
                fk(c),
            )
            for c in table.columns
        },
        "indexes": sorted((i.name, tuple(c.name for c in i.columns)) for i in table.indexes),
        "uniques": sorted(
            (u.name, tuple(c.name for c in u.columns))
            for u in table.constraints
            if isinstance(u, sa.UniqueConstraint)
        ),
        "checks": sorted(c.name for c in table.constraints if isinstance(c, sa.CheckConstraint)),
    }


def test_migrations_match_models():
    migrated = _migrated().metadata.tables
    expected = {**BizBase.metadata.tables, **CarrierBase.metadata.tables, **KbBase.metadata.tables,
                **AgentMetadata.tables}
    assert set(migrated) == set(expected)
    for name, table in expected.items():
        assert _describe(migrated[name]) == _describe(table), name


def test_first_migration_creates_schemas_and_vector():
    statements = " ".join(_migrated().statements)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in statements
    for schema in ("biz", "carrier", "agent", "kb"):
        assert f"CREATE SCHEMA IF NOT EXISTS {schema}" in statements


def test_offline_sql_renders():
    out = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "CREATE TABLE biz.orders" in out and "CREATE TABLE carrier.tracking" in out
    assert "CREATE TABLE kb.chunks" in out and "USING hnsw" in out and "GENERATED ALWAYS AS" in out
    for table in ("cases", "case_actions", "case_messages"):
        assert f"CREATE TABLE agent.{table}" in out
    assert "REFERENCES agent.cases (id) ON DELETE CASCADE" in out
    assert "REFERENCES agent.cases (id) ON DELETE SET NULL" in out
    for check in ("cases_status_check", "case_actions_review_status_check", "case_messages_role_check"):
        assert f"CONSTRAINT {check} CHECK" in out
    assert "SET version_num='0005' WHERE public.alembic_version.version_num = '0004'" in out
