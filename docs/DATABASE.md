# Database: Supabase setup and checks

ShipRight uses one **Supabase** Postgres (free tier) with **pgvector** and four schemas: `biz`, `carrier`, `agent`, `kb`.

> **Network:** anything that touches the DB (the check script, running the services, seeding, integration tests) needs a network that can reach Supabase. Unit tests (`make local-check`) don't touch the DB and run anywhere.

---

## 1. Connection string

Supabase Dashboard → **Connect** → **Session pooler** (IPv4, port **5432**).

| Use | Don't use | Why |
|---|---|---|
| Session pooler `…pooler.supabase.com:5432` | Direct `db.<ref>.supabase.co` | Direct is IPv6-only on the free tier |
| | Transaction pooler `:6543` | Breaks prepared statements (psycopg / SQLAlchemy) |

Put it in `.env` in this form:
```
DATABASE_URL=postgresql+psycopg://postgres.<project-ref>:<url-encoded-password>@<region>.pooler.supabase.com:5432/postgres?sslmode=require
```
- Use `+psycopg` (the driver), and keep `?sslmode=require`.
- URL-encode the password: `@` → `%40`, `#` → `%23`, `/` → `%2F`, `:` → `%3A`. Remove Supabase's `[ ]` placeholder brackets.

- [ ] `DATABASE_URL` in `.env` matches the form above (already done)

---

## 2. One-time setup SQL

Supabase Dashboard → **SQL Editor** → run:

```sql
create extension if not exists vector with schema extensions;

create schema if not exists biz;      -- business-api (system of record)
create schema if not exists carrier;  -- carrier-mock
create schema if not exists agent;    -- agent-service (cases, case_actions)
create schema if not exists kb;       -- RAG documents + chunks
```

- `vector` goes in Supabase's `extensions` schema, which is on the `postgres` role's `search_path`, so the type `vector` resolves without a prefix.
- These schemas aren't exposed through Supabase's Data API (only `public` is). The services talk to Postgres directly.
- The first Alembic migration also runs these (idempotent).

- [ ] SQL ran without errors

---

## 3. Run the check

From a network that can reach Supabase:
```bash
make db-check          # = .venv/bin/python scripts/check_db.py
```

Expected output (versions may differ):
```
1. Config (DATABASE_URL)
  ✅ DATABASE_URL is set
  ✅ postgresql+psycopg:// driver
  ✅ sslmode=require
  ✅ session pooler (port 5432)
  ✅ password present
     host=<region>.pooler.supabase.com port=5432 db=postgres user=postgres.<ref> password=***

2. Connection
  ✅ connect
  ✅ TLS in use
  ✅ Postgres >= 15  — 17.x
     connected as postgres to postgres; search_path="$user", public, extensions

3. pgvector
  ✅ vector extension enabled  — 0.8.x in schema extensions
  ✅ cosine distance works  — 0.0026

4. Schemas
  ✅ schema biz  — owner=postgres, create=yes
  ✅ schema carrier  — owner=postgres, create=yes
  ✅ schema agent  — owner=postgres, create=yes
  ✅ schema kb  — owner=postgres, create=yes

5. Features the app needs (inside a rolled-back transaction)
  ✅ vector(768) column + HNSW index
  ✅ full-text search (english stemming)
  ✅ gen_random_uuid() + timestamps

✅ All 17 checks passed — database is ready.
```

The script never prints the password or the project ref, and step 5 is rolled back, so it leaves nothing behind. The output is safe to paste.

- [ ] All checks pass. Share the output and step 2 of the build can start.

---

## 4. Migrate, seed, test (build step 2)

From a network that can reach Supabase, in this order:

```bash
make migrate        # alembic upgrade head: biz + carrier + kb tables (idempotent)
make run-carrier    # terminal 2: carrier-mock on :8001 (optional for seeding, needed for tracking)
make seed           # reset + seed: 2 tenants, ~120 customers, ~310 orders, demo personas
make test-db        # live tests: schema matches models, every endpoint, guard decisions per persona
```

- `make seed` and `make test-db` **replace all biz/carrier data**. That's intended: the dataset is reproducible.
- `make seed` without carrier-mock running prints `warning: carrier sync failed…`. business-api then serves cached shipments. Re-run `make seed` once carrier-mock is up.
- `make seed-dry` / `make migrate-sql` work anywhere, with no DB.

Expected `make test-db` result: `67 passed` in about 6–8 minutes (Supabase round-trips). Paste the output if anything fails.

- [ ] `make migrate` ran without errors
- [ ] `make seed` printed counts (no carrier warning if carrier-mock was running)
- [ ] `make test-db` passed

## 5. RAG knowledge base (build step 4)

Needs `GOOGLE_API_KEY` in `.env` (embeddings: `gemini-embedding-001`, 768-d), HuggingFace once for the reranker, and Supabase.

```bash
make models-download   # once: ms-marco-MiniLM-L-6-v2 reranker into .fastembed_cache/
make embed-check       # one Gemini embedding call: key + network OK?
make migrate           # applies 0004: kb.documents, kb.chunks (vector(768) + HNSW, tsvector + GIN)
make run-business      # terminal 2 (optional): product docs come from GET /v1/products
make ingest            # embed docs + products into kb.*; re-runs only embed what changed
make eval-retrieval    # Recall@5 / MRR / leakage, in memory (no DB)
make eval-retrieval-db # same, against kb.*
# or all at once:  make rag-offnet
```

- `make ingest` without business-api running prints `⚠️  <tenant>: products skipped …` and keeps any product docs already stored. Re-run once business-api is up.
- A second `make ingest` should report `inserted=0 replaced=0 … chunks_embedded=0`. Changing `EMBEDDING_MODEL` re-embeds everything.
- Gemini free-tier rate limits: 429s are retried with backoff (up to ~30 s). Ingest is ~61 chunks (41 policy/carrier sections + 20 product docs) in batched calls.
- `make test-db` now also runs `test_rag_db.py`. It uses throwaway tenant ids (`zz-rag-*`) and fake embeddings; it never touches the real KB or calls Gemini.
- If `models-download` fails on a half-downloaded cache, delete `.fastembed_cache/` yourself and retry.

Paste back: the `embed-check` line, the `ingest` summary line, and the last two lines of each eval (`Recall@5 … MRR … leakage`).

- [ ] `make models-download` and `make embed-check` printed ✅
- [ ] `make ingest` printed counts (second run: nothing re-embedded)
- [ ] `make eval-retrieval-db` passed (recall ≥ 0.8, MRR ≥ 0.6, leakage 0)

## 6. Case store (build step 5)

Needs Supabase only. `make migrate` applies 0005 (`agent` schema):

| Table | Holds |
|---|---|
| `agent.cases` | One row per customer message: status, evidence, extracted request, passages, decision, reply |
| `agent.case_actions` | Planned actions per case (`seq` 1..n): args, guard verdict, review + execution status, result |
| `agent.case_messages` | Case transcript (`customer` / `agent`) |

Actions and messages are deleted with their case (`ON DELETE CASCADE`); `POST /v1/admin/reset` deletes all cases.

```bash
make migrate     # applies 0005
make test-db     # now also runs the SqlCaseStore contract suite (test_case_store.py[sql])
```

- `make test-db` **deletes every row in `agent.cases`** (the case-store suite resets it before and after each test).

- [ ] `make migrate` reached 0005
- [ ] `make test-db` passed, including `test_case_store.py` and `test_live_schema_matches_models[agent]`

---

## Troubleshooting

The script prints a `→` hint under most failures.

| Failure | Fix |
|---|---|
| `could not translate host name` | DNS lookup failed. Check your internet connection and the host in `DATABASE_URL`; a VPN or firewall can also block it. |
| `timeout expired` | The project is **paused**, or a firewall blocks the port. Free projects pause after ~7 days idle: Dashboard → Restore. |
| `password authentication failed` | Wrong password or not URL-encoded. Reset it in Dashboard → Database → Settings if unsure. |
| `Tenant or user not found` | Pooler username must be `postgres.<project-ref>`, not `postgres`. |
| `Network is unreachable` | You're using the direct (IPv6) host. Use the session pooler URL. |
| `session pooler (port 5432)` ❌ | You copied the transaction pooler (6543). Change the port to 5432. |
| `vector extension enabled` ❌ | Run the first line of the setup SQL, or Dashboard → Database → Extensions → `vector`. |
| `cosine distance works` ❌ `type "vector" does not exist` | `vector` is in a schema that isn't on `search_path`. Run `alter extension vector set schema extensions;` |
| `schema … missing` | Run the setup SQL. |

## Reset (destructive)

SQL Editor:
```sql
drop schema if exists biz, carrier, agent, kb cascade;   -- then re-run the setup SQL
drop table if exists public.alembic_version;            -- so `make migrate` starts from scratch
```

## Free-tier limits

500 MB database, and the project pauses after ~7 days without activity. ShipRight's synthetic data and embeddings come to a few MB. Synthetic data only, no real customer data.
