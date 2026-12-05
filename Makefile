# News In Simple. Run `make help` for the list of targets.

SHELL := /bin/bash
.DEFAULT_GOAL := help

AGENT := cd agent && uv run
WEEK ?=
SLUG ?=
TEST ?=

.PHONY: help setup doctor test lint fetch rank draft build review send backup site-dev site-deploy

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

setup: ## Install agent (uv) and site (npm) dependencies, create data/ and .env
	cd agent && uv sync
	cd site && npm install
	mkdir -p data/output data/backups
	@test -f .env || { cp .env.example .env && echo "Created .env from .env.example: fill it in."; }
	$(AGENT) python -m newsinsimple.db

doctor: ## Check Python, uv, Node, Ollama, the model and env vars
	@command -v uv >/dev/null || { echo "FAIL  uv                           not found (brew install uv)"; exit 1; }
	@$(AGENT) python -m newsinsimple.doctor

test: ## Lint and test the agent, type-check the site
	$(AGENT) ruff check .
	$(AGENT) ruff format --check .
	$(AGENT) pytest -q
	cd site && npx astro check

lint: ## Auto-fix and format agent code
	$(AGENT) ruff check --fix .
	$(AGENT) ruff format .

# Pipeline steps: built in later phases. They fail loudly until then.
fetch: ## Fetch news from sources (WEEK=YYYY-MM-DD to rerun a past week)
	@echo "make fetch: not built yet (Phase 1)"; exit 1

rank: ## Rank articles and pick the top 3 (WEEK=YYYY-MM-DD)
	@echo "make rank: not built yet (Phase 1)"; exit 1

draft: ## Write the Arabic and English editions (WEEK=YYYY-MM-DD)
	@echo "make draft: not built yet (Phase 2)"; exit 1

build: ## Render cards and both emails for the latest draft
	@echo "make build: not built yet (Phase 3)"; exit 1

review: ## Start the review app at http://127.0.0.1:8000
	@echo "make review: not built yet (Phase 5)"; exit 1

send: ## Send an approved issue: SLUG=YYYY-MM-DD [TEST=1]
	@test -n "$(SLUG)" || { echo "Usage: make send SLUG=YYYY-MM-DD [TEST=1]"; exit 1; }
	@echo "make send: not built yet (Phase 5)"; exit 1

backup: ## Copy pipeline.db to data/backups/ (D1 subscriber export comes in Phase 6)
	@mkdir -p data/backups
	@test -f data/pipeline.db || { echo "No data/pipeline.db yet: run make setup"; exit 1; }
	sqlite3 data/pipeline.db ".backup data/backups/pipeline-$$(date +%Y%m%d-%H%M%S).db"
	@ls -1t data/backups | head -1

site-dev: ## Run the website locally
	cd site && npm run dev

site-deploy: ## Build and deploy the website to Cloudflare
	cd site && npm run deploy
