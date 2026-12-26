"""Show what's in the database: migration version, tables per schema, row counts.

Usage:
    .venv/bin/python scripts/db_status.py      # or: make db-status

Needs Supabase. Prints no secrets.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from check_db import explain, load_env_file, to_libpq  # same folder

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ("biz", "carrier", "agent", "kb")


def main() -> int:
    env = {**load_env_file(ROOT / ".env"), **os.environ}
    url = env.get("DATABASE_URL", "")
    if not url:
        print("❌ DATABASE_URL is not set")
        return 1
    try:
        conn = psycopg.connect(to_libpq(url), connect_timeout=10, autocommit=True)
    except Exception as exc:  # noqa: BLE001
        print(f"❌ connect — {explain(exc, None)}")
        return 1

    with conn, conn.cursor() as cur:
        cur.execute("select to_regclass('public.alembic_version') is not null")
        if cur.fetchone()[0]:
            cur.execute("select version_num from public.alembic_version")
            row = cur.fetchone()
            print(f"migration version: {row[0] if row else '(none)'}   (expected: 0003)")
        else:
            print("migration version: ❌ no alembic_version table — run `make migrate`")

        total_tables = 0
        for schema in SCHEMAS:
            cur.execute(
                "select table_name from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE' order by table_name",
                (schema,),
            )
            tables = [r[0] for r in cur.fetchall()]
            print(f"\n{schema}: {len(tables)} table(s)")
            for t in tables:
                cur.execute(f'select count(*) from "{schema}"."{t}"')
                print(f"  {t:<18} {cur.fetchone()[0]:>6} rows")
            total_tables += len(tables)

    print(
        "\nSupabase dashboard: Table Editor → schema dropdown (top-left, defaults to 'public') → "
        "choose 'biz' or 'carrier'."
    )
    if total_tables == 0:
        print("❌ no tables found — run `make migrate`, then `make seed`")
        return 1
    print(f"✅ {total_tables} tables found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
