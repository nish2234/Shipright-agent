"""Check that the Supabase database in .env is ready for ShipRight.

Usage:
    .venv/bin/python scripts/check_db.py      # or: make db-check

Needs network access to Supabase.
The password is never printed. Exit code 0 means every check passed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ("biz", "carrier", "agent", "kb")
MIN_PG_MAJOR = 15  # Supabase projects run Postgres 15 or 17
EMBED_DIM = 768  # gemini-embedding-001 (output_dimensionality=768)
TRANSACTION_POOLER_PORT = 6543

# Error text -> fix, for the failures people actually hit.
DNS_HINT = "DNS failed: check your internet connection and the host in DATABASE_URL."
HINTS = {
    "could not translate host name": DNS_HINT,
    "failed to resolve host": DNS_HINT,
    "nodename nor servname": DNS_HINT,
    "timeout expired": "No response: project paused (Dashboard → Restore), or a firewall blocks the port.",
    "password authentication failed": "Wrong password, or it isn't URL-encoded (@ → %40, # → %23, / → %2F).",
    "tenant or user not found": "Username must be postgres.<project-ref> for the pooler.",
    "network is unreachable": "That's the IPv6-only direct host. Use the session pooler URL instead.",
    "does not exist": "Run the setup SQL in docs/DATABASE.md (Supabase SQL Editor).",
}

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    results.append((ok, label))
    print(f"  {'✅' if ok else '❌'} {label}{f'  — {detail}' if detail else ''}")
    return ok


def load_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser so the script needs no extra packages."""
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def to_libpq(url: str) -> str:
    """SQLAlchemy URL (postgresql+psycopg://) -> libpq URL (postgresql://)."""
    scheme, sep, rest = url.partition("://")
    return f"{scheme.split('+')[0]}{sep}{rest}"


def explain(exc: Exception, secret: str | None) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    if secret:
        text = text.replace(secret, "***")
    hint = next((fix for needle, fix in HINTS.items() if needle in text.lower()), None)
    return f"{text}\n       → {hint}" if hint else text


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--var", default="DATABASE_URL", help="env variable holding the URL")
    args = parser.parse_args()

    env = {**load_env_file(ROOT / ".env"), **os.environ}
    url = env.get(args.var, "")

    print(f"\n1. Config ({args.var})")
    if not check(bool(url), f"{args.var} is set", "" if url else "add the Supabase URL to .env"):
        return summary()

    parts = urlsplit(to_libpq(url))
    password = unquote(parts.password) if parts.password else None
    port = parts.port or 5432
    query = parse_qs(parts.query)

    driver_ok = url.startswith("postgresql+psycopg://")
    check(driver_ok, "postgresql+psycopg:// driver", "" if driver_ok else f"got {url.split('://')[0]}://")
    ssl_ok = query.get("sslmode", [""])[0] in ("require", "verify-ca", "verify-full")
    check(ssl_ok, "sslmode=require", "" if ssl_ok else "append ?sslmode=require")
    pooler_ok = port != TRANSACTION_POOLER_PORT
    check(
        pooler_ok,
        "session pooler (port 5432)",
        "" if pooler_ok else "6543 is the transaction pooler; it breaks prepared statements. Use 5432",
    )
    check(bool(password), "password present", "" if password else "missing from URL")
    print(
        f"     host={parts.hostname} port={port} db={parts.path.lstrip('/')} "
        f"user={(parts.username or '').split('.')[0]}.<ref> password=***"
    )

    print("\n2. Connection")
    try:
        conn = psycopg.connect(to_libpq(url), connect_timeout=10, autocommit=True)
    except Exception as exc:  # noqa: BLE001 - report any connection failure
        check(False, "connect", explain(exc, password))
        return summary()

    with conn, conn.cursor() as cur:
        check(True, "connect")
        check(bool(conn.pgconn.ssl_in_use), "TLS in use")

        cur.execute("select current_setting('server_version_num')::int, current_setting('server_version')")
        num, version = cur.fetchone()
        check(num // 10000 >= MIN_PG_MAJOR, f"Postgres >= {MIN_PG_MAJOR}", version)

        cur.execute("select current_user, current_database(), current_setting('search_path')")
        user, db, search_path = cur.fetchone()
        print(f"     connected as {user} to {db}; search_path={search_path}")

        print("\n3. pgvector")
        cur.execute(
            "select e.extversion, n.nspname from pg_extension e "
            "join pg_namespace n on n.oid = e.extnamespace where e.extname = 'vector'"
        )
        row = cur.fetchone()
        if check(
            row is not None,
            "vector extension enabled",
            f"{row[0]} in schema {row[1]}" if row else "Dashboard → Database → Extensions → vector",
        ):
            try:
                cur.execute("select '[1,2,3]'::vector <=> '[1,2,4]'::vector")
                check(True, "cosine distance works", f"{cur.fetchone()[0]:.4f}")
            except Exception as exc:  # noqa: BLE001
                check(False, "cosine distance works", explain(exc, password))

        print("\n4. Schemas")
        for schema in SCHEMAS:
            cur.execute(
                "select pg_get_userbyid(nspowner), has_schema_privilege(current_user, nspname, 'CREATE') "
                "from pg_namespace where nspname = %s",
                (schema,),
            )
            row = cur.fetchone()
            if row is None:
                check(False, f"schema {schema}", "missing — run the setup SQL in docs/DATABASE.md")
            else:
                owner, can_create = row
                check(
                    can_create, f"schema {schema}", f"owner={owner}, create={'yes' if can_create else 'NO'}"
                )

        print("\n5. Features the app needs (inside a rolled-back transaction)")
        conn.autocommit = False
        try:
            cur.execute(f"create table kb._shipright_check (id int, v vector({EMBED_DIM}), body text)")
            cur.execute("create index on kb._shipright_check using hnsw (v vector_cosine_ops)")
            check(True, f"vector({EMBED_DIM}) column + HNSW index")
            cur.execute(
                "select to_tsvector('english', 'Refunds for damaged items') "
                "@@ websearch_to_tsquery('english', 'damaged refund')"
            )
            check(cur.fetchone()[0] is True, "full-text search (english stemming)")
            cur.execute("select gen_random_uuid() is not null, now() at time zone 'utc' is not null")
            check(all(cur.fetchone()), "gen_random_uuid() + timestamps")
        except Exception as exc:  # noqa: BLE001
            check(False, "feature check", explain(exc, password))
        finally:
            conn.rollback()

    return summary()


def summary() -> int:
    failed = [label for ok, label in results if not ok]
    print()
    if failed:
        print(f"❌ {len(failed)} check(s) failed: {', '.join(failed)}")
        print("   See docs/DATABASE.md for fixes.")
        return 1
    print(f"✅ All {len(results)} checks passed — database is ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
