.DEFAULT_GOAL := help
COMPOSE := docker compose
UV := uv

.PHONY: help install up down build logs ps seed-docker ingest-docker reset test lint fmt validate-tenants \
        eval eval-smoke local-install local-check db-check db-status migrate migrate-sql seed seed-dry test-db offnet run-carrier run-business run-agent demo \
        ingest-dry models-check eval-retrieval models-download embed-check ingest eval-retrieval-db rag-offnet llm-check pipeline-smoke \
        eval-http eval-http-smoke \
        ui-install ui-dev ui-typecheck clean

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

install: ## Install Python workspace (all services + dev tools)
	$(UV) sync --all-packages

up: ## Start the stack (DB = Supabase DATABASE_URL in .env)
	$(COMPOSE) up -d --build

down: ## Stop the stack
	$(COMPOSE) down

build: ## Build images
	$(COMPOSE) build

logs: ## Tail logs
	$(COMPOSE) logs -f --tail=100

ps: ## Show running services
	$(COMPOSE) ps

seed-docker: ## Seed business data inside the running compose stack
	$(COMPOSE) exec business-api python -m business_api.seed.generate

ingest-docker: ## Build the RAG knowledge base inside compose (models from ./.fastembed_cache)
	$(COMPOSE) run --rm ingest

reset: ## Stop the stack and drop local volumes; DB reset: docs/DATABASE.md
	$(COMPOSE) down -v

test: ## Run unit tests
	$(UV) run pytest -q

lint: ## Lint Python
	$(UV) run ruff check .

fmt: ## Format Python
	$(UV) run ruff format . && $(UV) run ruff check --fix .

validate-tenants: ## Validate tenants/*/tenant.yaml (conditions, ids, sources)
	$(VENV)/python -m agent.policy.loader tenants

eval: ## Pipeline evals, all scenarios in-process (GOOGLE_API_KEY; ~320 Gemini calls at 12/min, ~30 min)
	$(VENV)/python evals/runner.py --all --rpm 12

eval-smoke: ## Pipeline evals, 12 smoke scenarios in-process (GOOGLE_API_KEY; ~30 Gemini calls)
	$(VENV)/python evals/runner.py --smoke

# ---------- Local (no Docker, no `uv run` sync) ----------
VENV := .venv/bin

local-install: ## Create .venv and pip install -r requirements.txt
	python3 -m venv .venv
	$(VENV)/pip install -r requirements.txt

local-check: ## Tests + tenant validation + lint using local venv
	$(VENV)/python -m pytest -q
	$(VENV)/python -m agent.policy.loader tenants
	$(VENV)/ruff check .

migrate-sql: ## Print migration SQL without connecting
	$(VENV)/alembic upgrade head --sql

seed-dry: ## Build the seed dataset and print counts (no DB)
	$(VENV)/python -m business_api.seed.generate --dry-run

ingest-dry: ## Parse + chunk the KB and print counts (no DB, no models)
	$(VENV)/python -m agent.rag.ingest --dry-run

models-check: ## Load the rerank model from .fastembed_cache (offline) and smoke-test it
	$(VENV)/python -m agent.rag.embed check-rerank

run-carrier: ## Run carrier-mock on :8001
	$(VENV)/uvicorn carrier_mock.main:app --port 8001 --reload

run-business: ## Run business-api on :8000
	$(VENV)/uvicorn business_api.main:app --port 8000 --reload

run-agent: ## Run agent-service on :8080
	$(VENV)/uvicorn agent.main:app --port 8080 --reload

demo: ## Run agent-service in DEMO mode: in-memory demo data, no DB/business-api (needs GOOGLE_API_KEY)
	DEMO_MODE=1 $(VENV)/uvicorn agent.main:app --port 8080 --reload --reload-dir services/agent/src --reload-dir tenants

ui-install: ## Install UI deps
	cd ui && npm install --legacy-peer-deps --verbose

ui-dev: ## Run UI dev server on :5173
	cd ui && npm run dev

ui-typecheck: ## Type-check UI
	cd ui && npm run typecheck

# ---------- Online: needs Supabase, Gemini or HuggingFace (see AGENTS.md) ----------
# Everything outside this section works offline. Output never contains secrets.

db-check: ## [online] Verify the Supabase DB in DATABASE_URL (see docs/DATABASE.md)
	$(VENV)/python scripts/check_db.py

db-status: ## [online] Migration version + tables and row counts per schema
	$(VENV)/python scripts/db_status.py

migrate: ## [online] Apply DB migrations (alembic upgrade head)
	$(VENV)/alembic upgrade head

seed: ## [online] Reset + seed biz data (base dataset + demo personas); syncs carrier-mock if running
	$(VENV)/python -m business_api.seed.generate

test-db: ## [online] Database tests against DATABASE_URL (RESETS biz/carrier data)
	RUN_DB_TESTS=1 $(VENV)/python -m pytest -q -m db

offnet: ## [online] db-check -> migrate -> test-db -> seed (start `make run-carrier` first for tracking)
	$(MAKE) db-check
	$(MAKE) migrate
	$(MAKE) test-db
	$(MAKE) seed

models-download: ## [online] Download the rerank model into .fastembed_cache (once, ~80 MB)
	$(VENV)/python -m agent.rag.embed download

embed-check: ## [online] One Gemini embedding call (needs GOOGLE_API_KEY in .env)
	$(VENV)/python -m agent.rag.embed check-embed

ingest: ## [online] Embed KB docs + products into kb.* via Gemini (start `make run-business` for products)
	$(VENV)/python -m agent.rag.ingest

eval-retrieval: ## [online] Retrieval eval in memory, Gemini embeddings (Recall@5, MRR, leakage)
	$(VENV)/python -m agent.rag.evaluate --backend memory --models real --min-recall 0.8 --min-mrr 0.6

eval-retrieval-db: ## [online] Retrieval eval against kb.* in the DB (run after ingest)
	$(VENV)/python -m agent.rag.evaluate --backend db --models real --min-recall 0.8 --min-mrr 0.6

llm-check: ## [online] understand -> plan -> reply once with real Gemini via ADK (needs GOOGLE_API_KEY; no DB)
	$(VENV)/python scripts/llm_check.py

pipeline-smoke: ## [online] Demo personas through the real pipeline (DB at head + seeded, business-api running, KB ingested, GOOGLE_API_KEY). Resets agent.cases
	$(VENV)/python scripts/pipeline_smoke.py

eval-http: ## [online] Pipeline evals over HTTP vs the running stack (Supabase, business-api, agent, carrier-mock; ~290 Gemini calls)
	$(VENV)/python evals/runner.py --mode http --all --rpm 12

eval-http-smoke: ## [online] Smoke evals over HTTP vs the running stack (Supabase + services; ~27 Gemini calls)
	$(VENV)/python evals/runner.py --mode http --smoke

rag-offnet: ## [online] models-download -> embed-check -> migrate -> ingest -> eval-retrieval(-db)
	$(MAKE) models-download
	$(MAKE) embed-check
	$(MAKE) migrate
	$(MAKE) ingest
	$(MAKE) eval-retrieval
	$(MAKE) eval-retrieval-db

clean: ## Remove caches
	find . -type d \( -name __pycache__ -o -name .pytest_cache -o -name .ruff_cache \) -prune -exec rm -rf {} +
