# NEXUS AI developer commands.  Run `make` or `make help` to list them.
#
# Conventions
#   * Backend commands run inside apps/api through uv, with the repository-root
#     .env injected via `uv run --env-file` (the app itself only reads env vars).
#   * Frontend commands run inside apps/web through npm.
#   * Docker commands are scoped to the `nexus` Compose project (see compose.yaml);
#     they never touch other containers or the host PostgreSQL.

SHELL := /bin/bash
.DEFAULT_GOAL := help

API_DIR := apps/api
WEB_DIR := apps/web
ENV_FILE := $(CURDIR)/.env
UV_RUN := cd $(API_DIR) && uv run --env-file $(ENV_FILE)
COMPOSE := docker compose

.PHONY: help
help: ## List available commands
	@awk 'BEGIN {FS = ":.*?## "} /^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5)} /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

##@ Setup
.PHONY: setup env install
setup: env install ## First-time setup: create .env and install all dependencies

env: ## Create .env from .env.example if it does not exist
	@test -f .env && echo ".env already exists (left unchanged)" || (cp .env.example .env && echo "Created .env from .env.example")

install: ## Install backend (uv, locked) and frontend (npm ci) dependencies
	cd $(API_DIR) && uv sync --locked
	cd $(WEB_DIR) && npm ci

.PHONY: check-env e2e admin security-mutants
check-env:
	@test -f $(ENV_FILE) || (echo "Missing .env. Run 'make env' first." && exit 1)

##@ Database (Docker Compose project: nexus)
.PHONY: db-up db-down db-status db-logs db-psql db-reset
db-up: check-env ## Start PostgreSQL + pgvector on 127.0.0.1:5434 and wait until healthy
	$(COMPOSE) up -d --wait postgres

db-down: ## Stop PostgreSQL (data is kept in the nexus_pgdata volume)
	$(COMPOSE) down

db-status: ## Show container status and health
	$(COMPOSE) ps

db-logs: ## Follow PostgreSQL logs
	$(COMPOSE) logs -f postgres

db-psql: ## Open psql inside the container
	$(COMPOSE) exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

db-reset: ## DESTRUCTIVE: delete the nexus_pgdata volume, then start fresh and migrate
	@read -p "Delete all local NEXUS database data? [y/N] " ans && [ "$$ans" = "y" ]
	$(COMPOSE) down --volumes
	$(MAKE) db-up migrate

##@ Migrations (Alembic)
.PHONY: migrate migrate-down migration migrate-status
migrate: check-env ## Apply all migrations (upgrade to head)
	$(UV_RUN) alembic upgrade head

migrate-down: check-env ## Revert the most recent migration
	$(UV_RUN) alembic downgrade -1

migrate-status: check-env ## Show current revision and history
	$(UV_RUN) alembic current --verbose
	$(UV_RUN) alembic history

migration: check-env ## Create a migration: make migration name="add documents table"
	@test -n "$(name)" || (echo 'Usage: make migration name="describe the change"' && exit 1)
	$(UV_RUN) alembic revision --autogenerate -m "$(name)"

##@ Embedding model
.PHONY: models
models: ## Download the pinned embedding model (~490 MB) into the Hugging Face cache
	cd $(API_DIR) && uv run python -m nexus_api.embeddings.download

##@ Run
.PHONY: api web
api: check-env ## Run the API with auto-reload on http://127.0.0.1:8000
	$(UV_RUN) uvicorn nexus_api.main:create_app --factory --reload --host 127.0.0.1 --port 8000 --no-access-log

web: ## Run the web app (dev server) on http://localhost:3000
	cd $(WEB_DIR) && npm run dev

##@ Quality
.PHONY: format lint typecheck test test-unit test-integration test-model test-llm check api-check web-check
format: ## Auto-format backend code (ruff)
	cd $(API_DIR) && uv run ruff format . && uv run ruff check --fix .

lint: ## Lint backend (ruff) and frontend (eslint)
	cd $(API_DIR) && uv run ruff check . && uv run ruff format --check .
	cd $(WEB_DIR) && npm run lint

typecheck: ## Type-check backend (mypy) and frontend (tsc)
	cd $(API_DIR) && uv run mypy
	cd $(WEB_DIR) && npm run typecheck

test-unit: ## Backend unit tests (no database, no model, no API key)
	cd $(API_DIR) && uv run pytest -m "not integration and not model and not llm"

test-integration: check-env ## Backend integration tests (requires `make db-up`; fails if DB is down)
	$(UV_RUN) pytest -m "integration and not model and not llm"

test-model: check-env ## Real embedding model tests (requires `make models` and `make db-up`)
	$(UV_RUN) pytest -m "model and not eval"

test-llm: check-env ## Live Anthropic API tests (needs ANTHROPIC_API_KEY in .env; costs a few cents)
	$(UV_RUN) pytest -m "llm and not eval"

test: check-env ## Backend unit + integration tests (requires `make db-up`; no model, no API)
	$(UV_RUN) pytest -m "not model and not llm"

api-check: ## Backend: lint, format check, mypy, unit tests
	cd $(API_DIR) && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -m "not integration and not model and not llm"

web-check: ## Frontend: lint, typecheck, production build
	cd $(WEB_DIR) && npm run check

e2e: check-env ## Browser end-to-end tests (Playwright + axe; scripted models, no API cost; needs `make db-up`)
	cd $(WEB_DIR) && npx playwright test

security-mutants: check-env ## Mutation testing of the security checks (test DB only; ~35 min); ARGS="M06 M15" selects
	$(UV_RUN) python scripts/security_mutants.py $(ARGS)

admin: check-env ## Account administration, e.g. make admin ARGS="set-password --email owner@localhost"
	$(UV_RUN) nexus-admin $(ARGS)

check: api-check web-check test-integration ## Everything CI runs (requires `make db-up`)

# --- Optional local Langfuse (M4, ADR 0028); tracing stays off unless TRACING_ENABLED=true ---
LF_COMPOSE := docker compose -f infra/langfuse/compose.yaml --env-file infra/langfuse/.env

.PHONY: observability-init observability-up observability-down observability-logs
observability-init: ## Generate infra/langfuse/.env (secrets + project API keys), once
	@sh infra/langfuse/init-env.sh

observability-up: ## Start local Langfuse (UI http://127.0.0.1:3100); needs observability-init
	@test -f infra/langfuse/.env || (echo "Run 'make observability-init' first." && exit 1)
	$(LF_COMPOSE) up -d --wait

observability-down: ## Stop local Langfuse (data kept in nexus-langfuse volumes)
	$(LF_COMPOSE) down

observability-logs: ## Follow Langfuse web/worker logs
	$(LF_COMPOSE) logs -f langfuse-web langfuse-worker

# --- Evaluation (M4, ADR 0029/0030) ---------------------------------------------------
EVAL_RESULTS := $(CURDIR)/eval/results
EVAL_STAMP := $(shell date -u +%Y%m%dT%H%M%SZ)

.PHONY: eval-manifest eval-retrieval eval-answers
eval-manifest: ## Re-pin eval/dataset/manifest.json after a deliberate dataset change
	cd $(API_DIR) && uv run python -c "from nexus_api.evaluation.dataset import Dataset, default_root; Dataset(default_root()).write_manifest()"

eval-retrieval: check-env ## Retrieval metrics (offline: real model + DB, no API); report in eval/results/
	cd $(API_DIR) && EVAL_REPORT=$(EVAL_RESULTS)/retrieval-$(EVAL_STAMP).json \
		uv run --env-file $(ENV_FILE) pytest -m "integration and model" tests/integration/test_eval_retrieval.py

# Paid: answers (RAG + agent) and the RAGAS judge, hard cap EVAL_BUDGET_USD (default $0.50).
# Options: EVAL_SUBSET=core|all, EVAL_LIMIT=n, EVAL_MODES=rag,agent, EVAL_JUDGE_MODES=rag,
# EVAL_REUSE=<previous report> (judge again without generating; cached scores are free).
eval-answers: check-env ## PAID answer evaluation with RAGAS (needs `uv sync --group eval`); report in eval/results/
	cd $(API_DIR) && uv sync --locked --group eval --quiet
	cd $(API_DIR) && EVAL_ANSWERS_CONFIRM=1 EVAL_REPORT=$(EVAL_RESULTS)/answers-$(EVAL_STAMP).json \
		uv run --group eval --env-file $(ENV_FILE) pytest -m eval tests/integration/test_eval_answers.py

##@ Deployment (M6: Docker Compose project nexus-prod, see docs/deployment.md)

NEXUS_VERSION ?= local
NEXUS_REVISION := $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
# Classic builder when the buildx plugin is missing (CI runners have BuildKit).
DOCKER_BUILD_ENV := $(shell docker buildx version >/dev/null 2>&1 || echo DOCKER_BUILDKIT=0)
# Two env files (ADR 0040): settings, and database credentials for interpolation only.
DEPLOY := cd deploy && NEXUS_VERSION=$(NEXUS_VERSION) docker compose --env-file .env --env-file .env.db -p nexus-prod

.PHONY: deploy-init deploy-build deploy-up deploy-down deploy-ps deploy-logs deploy-admin \
	deploy-backup deploy-restore deploy-drill deploy-acceptance

deploy-init: ## Create deploy/.env (settings) and deploy/.env.db (generated DB credentials)
	deploy/init-env.sh

deploy-build: ## Build the API, web, database and Caddy images (pinned bases, baked model)
	$(DOCKER_BUILD_ENV) docker build -f deploy/api.Dockerfile --build-arg VERSION=$(NEXUS_VERSION) \
		--build-arg REVISION=$(NEXUS_REVISION) -t nexus-api:$(NEXUS_VERSION) .
	$(DOCKER_BUILD_ENV) docker build -f deploy/web.Dockerfile --build-arg VERSION=$(NEXUS_VERSION) \
		--build-arg REVISION=$(NEXUS_REVISION) -t nexus-web:$(NEXUS_VERSION) .
	$(DOCKER_BUILD_ENV) docker build -f deploy/postgres.Dockerfile --build-arg VERSION=$(NEXUS_VERSION) \
		-t nexus-postgres:$(NEXUS_VERSION) deploy
	$(DOCKER_BUILD_ENV) docker build -f deploy/caddy.Dockerfile --build-arg VERSION=$(NEXUS_VERSION) \
		-t nexus-caddy:$(NEXUS_VERSION) deploy

deploy-up: ## Migrate and start the stack; waits until every service is healthy
	deploy/preflight.sh
	$(DEPLOY) up -d --wait --no-build

deploy-down: ## Stop the stack (data volumes are kept)
	$(DEPLOY) down

deploy-ps: ## Service status and health
	$(DEPLOY) ps

deploy-logs: ## Follow the logs of all services
	$(DEPLOY) logs -f --tail=100

deploy-admin: ## Account administration, e.g. make deploy-admin ARGS="create-user --email you@example.com"
	$(DEPLOY) exec api nexus-admin $(ARGS)

deploy-backup: ## Back up the database to deploy/backups/ (pg_dump, checksum, retention)
	deploy/backup.sh

deploy-restore: ## DESTRUCTIVE: restore FILE=deploy/backups/<file>.dump (asks for confirmation)
	@test -n "$(FILE)" || { echo "usage: make deploy-restore FILE=deploy/backups/<file>.dump"; exit 1; }
	deploy/restore.sh "$(abspath $(FILE))"

deploy-drill: ## Backup and restore drill in an isolated throwaway deployment (nexus-drill)
	deploy/drill.sh

deploy-acceptance: ## Deployed-stack acceptance in an isolated deployment (nexus-accept)
	deploy/acceptance.sh
