# AGENTS.md: working agreement for AI assistants on this repo

## Commands that need outside services
These `make` targets use Supabase, Gemini or HuggingFace. Everything else must work offline.

- Give each new target a `##` help line in the `Makefile` saying what it needs, and add it to the table below.
- Output must never print secrets (passwords, API keys, project refs). Scrub them.
- Each target is idempotent and prints a clear pass/fail summary.
- Gemini runs on the free tier: check the call counts below before running evals.

| Target | Needs | What it does |
|---|---|---|
| `make db-check` | Supabase | Connection, pgvector, schemas, features (scripts/check_db.py) |
| `make db-status` | Supabase | Migration version, tables + row counts per schema |
| `make migrate` | Supabase | `alembic upgrade head` |
| `make seed` | Supabase (+ carrier-mock running for tracking sync) | Reset + seed demo data |
| `make test-db` | Supabase | Live DB tests (`pytest -m db`); resets data |
| `make offnet` | Supabase | All of the above in order (db-check → migrate → test-db → seed) |
| `make models-download` | HuggingFace | Fetch the MiniLM cross-encoder (reranker) into `.fastembed_cache/` (once) |
| `make embed-check` | Gemini + `GOOGLE_API_KEY` | One embedding call to `gemini-embedding-001` |
| `make ingest` | Gemini + Supabase (+ business-api running for products) | Embed KB docs + products into `kb.*` (incremental) |
| `make eval-retrieval` | Gemini | Retrieval eval in memory (no DB) |
| `make eval-retrieval-db` | Gemini + Supabase | Retrieval eval against `kb.*` (Recall@5, MRR, leakage) |
| `make llm-check` | Gemini + `GOOGLE_API_KEY` | One understand → plan → reply run via ADK on demo persona C-101 / order 1101 (no DB; scripts/llm_check.py) |
| `make pipeline-smoke` | Gemini + Supabase + business-api running (`make seed` first) | Demo personas through the real pipeline A→F, then a reviewer approve of C-101 (re-check → execute); checks safety outcomes (status, guard decisions, nothing unsafe executed). Resets `agent.cases` |
| `make eval-http` | Gemini + Supabase + business-api, agent-service, carrier-mock running (`make migrate` first) | All pipeline eval scenarios over HTTP (`/v1/admin/reset` + overlay per scenario, chat, review, snapshot); skips `inprocess_only`; writes `evals/reports/latest.json`; exit 1 on pass rate < 0.9 or any policy violation. Resets biz data + `agent.cases`. ~290 Gemini calls at 12/min |
| `make eval-http-smoke` | same as `eval-http` | The 12-scenario smoke set over HTTP (~27 Gemini calls) |
| `make rag-offnet` | all of the above | models-download → embed-check → migrate → ingest → eval-retrieval → eval-retrieval-db |

Everything else (`make local-check`, `make seed-dry`, `make migrate-sql`, `make ingest-dry`) must keep working **without** network access. Once `.fastembed_cache/` is filled, `make models-check` (reranker) also runs offline. Unit tests use fake embedders and `ScriptedLLM` / a fake ADK model, and never call Gemini.

## Other conventions
- Install: `requirements.txt` + pip into `.venv` (no extra index URLs in repo config).
- Never print or commit `.env` values. `.env` is git-ignored.
- Ask before committing.
- Specs: docs/ARCHITECTURE.md, docs/RULES.md, docs/API.md, docs/DATABASE.md.
- Principle: the LLM proposes, code decides. Policy lives only in the guard (`tenants/*/tenant.yaml`); business-api enforces physical truth only.
