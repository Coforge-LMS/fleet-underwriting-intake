# Fleet Underwriting intake — developer entrypoints. `make help` lists targets.
SHELL := /bin/bash
.DEFAULT_GOAL := help

COMPOSE        ?= docker compose
UP_PROFILES    := --profile infra --profile observability --profile app
TOOLS          := $(COMPOSE) --profile infra --profile tools run --rm --build
UV             ?= uv

# Export .env to recipes.
-include .env
export

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

.env:
	cp .env.example .env
	@echo "Created .env from .env.example: review the secrets before sharing this environment."

# ── stack ─────────────────────────────────────────────────────────────────────────────────────
.PHONY: demo up down clean logs ps build
demo: ## First run on a new machine: start everything and fetch the ACORD blanks
	$(MAKE) -j1 up fetch-acord
	@echo "Ready: make inbox-drop SID=SUB-2026-0001, then look in MinIO artifacts/extraction/."

up: .env ## Build and start MinIO + the OTel collector + the API; wait until healthy
	$(COMPOSE) $(UP_PROFILES) up -d --build --wait --wait-timeout 300

down: ## Stop the stack (keeps volumes)
	$(COMPOSE) $(UP_PROFILES) --profile tools down --remove-orphans

clean: ## Stop the stack and delete all volumes
	$(COMPOSE) $(UP_PROFILES) --profile tools down --remove-orphans --volumes

logs: ## Follow logs (SERVICE=api to filter)
	$(COMPOSE) $(UP_PROFILES) logs -f --tail=200 $(SERVICE)

ps: ## Show container status and health
	$(COMPOSE) $(UP_PROFILES) ps --all

build: .env ## Build every image
	$(COMPOSE) $(UP_PROFILES) --profile tools build

# ── data (tools profile) ──────────────────────────────────────────────────────────────────────
.PHONY: fetch-acord acord-inventory extraction-eval inbox-drop
# The tools image runs as uid 10001; bind-mounted dirs must be writable by it.
fetch-acord: .env ## Download licensed ACORD blanks (sha256-checked) into .cache/acord
	@mkdir -p .cache/acord && chmod a+rwx .cache/acord
	$(TOOLS) fetch-acord

inbox-drop: .env ## Render a generated package into submissions-inbox (runs intake): make inbox-drop SID=SUB-2026-0001
	@test -n "$(SID)" || (echo "usage: make inbox-drop SID=SUB-2026-0001" && exit 1)
	$(TOOLS) inbox-drop fleetuw inbox drop $(SID)

acord-inventory: ## Regenerate contracts/acord/*_fields.json from the cached blanks (host)
	$(UV) run fleetuw acord inventory

extraction-eval: ## Score live Claude extraction on the licensed blanks, capped by MAX_EVAL_USD; writes docs/extraction-accuracy.md (host)
	$(UV) run fleetuw extraction eval --check

# ── tests ─────────────────────────────────────────────────────────────────────────────────────
.PHONY: test test-unit
test: test-unit ## All tests

test-unit: ## Python unit + contract tests with coverage gates (overall 80%, domain 90%)
	$(UV) run pytest --cov --cov-report=term-missing --cov-report=xml
	$(UV) run coverage report --include='*/fleetuw/domain/*' --fail-under=90 --skip-covered >/dev/null \
		&& echo "domain coverage >= 90%"

# ── quality ───────────────────────────────────────────────────────────────────────────────────
.PHONY: lint fmt install
install: ## Install Python dependencies
	$(UV) sync

lint: ## Ruff + mypy + import layering
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run mypy
	$(UV) run lint-imports

fmt: ## Auto-format Python code
	$(UV) run ruff check --fix .
	$(UV) run ruff format .
