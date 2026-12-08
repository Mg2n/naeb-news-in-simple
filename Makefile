# News In Simple. Run `make help` for the list of targets.

SHELL := /bin/bash
.DEFAULT_GOAL := help

AGENT := cd agent && uv run
WEEK ?=
SLUG ?=
TEST ?=
ID ?=
STORY ?=
# Sector pack in agent/sectors/<id>/. Empty: SECTOR from .env, else agent/sectors/default.txt.
SECTOR ?=
SECTOR_ARG := $(if $(SECTOR),--sector $(SECTOR))

.PHONY: help setup doctor test lint fetch rank sources draft write photos photos-check build preview kit review launcher \
	schedule unschedule backup backup-check kit-check new-sector sector-check site-dev site-deploy

help: ## Show this help (add SECTOR=<id> to any pipeline command)
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-13s %s\n", $$1, $$2}'

setup: ## Install agent (uv) and site (npm) dependencies, create data/ and .env
	cd agent && uv sync
	cd site && npm install
	mkdir -p data/backups
	@test -f .env || { cp .env.example .env && echo "Created .env from .env.example: fill it in."; }
	$(AGENT) python -m newsinsimple.db $(SECTOR_ARG)

doctor: ## Check the active sector, Python, uv, Node, Ollama, the model and env vars
	@command -v uv >/dev/null || { echo "FAIL  uv                           not found (brew install uv)"; exit 1; }
	@$(AGENT) python -m newsinsimple.doctor $(SECTOR_ARG)

test: ## Lint and test the agent, type-check the site
	$(AGENT) ruff check .
	$(AGENT) ruff format --check .
	$(AGENT) pytest -q
	cd site && npm test
	cd site && npx astro check

lint: ## Auto-fix and format agent code
	$(AGENT) ruff check --fix .
	$(AGENT) ruff format .

# Pipeline steps. WEEK is the issue's Sunday send date; leave it out for this week.
WEEK_ARG := $(if $(WEEK),--week $(WEEK))

fetch: ## Fetch news from sources (WEEK=YYYY-MM-DD to rerun a past week)
	$(AGENT) python -m newsinsimple.fetch $(WEEK_ARG) $(SECTOR_ARG)

rank: ## Rank articles and pick the top 3 (WEEK=YYYY-MM-DD)
	$(AGENT) python -m newsinsimple.rank $(WEEK_ARG) $(SECTOR_ARG)

sources: ## Check every feed in the sector's sources.yaml (WRITE=1 marks dead feeds inactive)
	$(AGENT) python scripts/test_sources.py $(if $(WRITE),--write) $(SECTOR_ARG)

# Sector packs (agent/sectors/<id>/)
new-sector: ## Create agent/sectors/ID/ from the template: ID=<id>
	@test -n "$(ID)" || { echo "Usage: make new-sector ID=<id>   (e.g. finance, ai-tech)"; exit 1; }
	@$(AGENT) python -m newsinsimple.sector new $(ID)

sector-check: ## Validate a sector pack, test its feeds, dry-run fetch: ID=<id>
	@test -n "$(ID)$(SECTOR)" || { echo "Usage: make sector-check ID=<id>"; exit 1; }
	@$(AGENT) python -m newsinsimple.sector_check --sector $(or $(ID),$(SECTOR))

draft: ## Fetch, rank, write both editions, run the checks, then find story photos (WEEK=YYYY-MM-DD)
	$(AGENT) python -m newsinsimple.write --pipeline $(WEEK_ARG) $(SECTOR_ARG)
	@$(AGENT) python -m newsinsimple.photos $(if $(WEEK),--slug $(WEEK)) $(SECTOR_ARG) \
		|| echo "Photo step failed: the cards stay plain. Retry with: make photos"

write: ## Write both editions and run the checks from this week's picks (STORY=N: only that story)
	$(AGENT) python -m newsinsimple.write $(WEEK_ARG) $(SECTOR_ARG) $(if $(STORY),--story $(STORY))

SLUG_ARG := $(if $(SLUG),--slug $(SLUG))

photos: ## Find up to 3 licensed photos per story (Commons, then press sites) (SLUG=..., STORY=N)
	$(AGENT) python -m newsinsimple.photos $(SLUG_ARG) $(SECTOR_ARG) $(if $(STORY),--story $(STORY))

photos-check: ## Test which press sites in the sector's press_sites.yaml a script can read
	$(AGENT) python -m newsinsimple.photos --check-press $(SECTOR_ARG)

build: ## Render cards, meme and both emails for the latest draft (SLUG=YYYY-MM-DD for another)
	$(AGENT) python -m newsinsimple.build_email $(SLUG_ARG) $(SECTOR_ARG)

preview: ## Build, then open both emails in the browser (SLUG=YYYY-MM-DD)
	$(AGENT) python -m newsinsimple.build_email --open $(SLUG_ARG) $(SECTOR_ARG)

kit: ## Build the copy kit to paste into Brevo by hand: data/<sector>/kits/<slug>/ (SLUG=YYYY-MM-DD)
	$(AGENT) python -m newsinsimple.kit $(SLUG_ARG) $(SECTOR_ARG)

kit-check: ## Run the code-checked items of docs/generation-checklist.md on an exported kit (SLUG=...)
	@$(AGENT) python -m newsinsimple.kit_check $(SLUG_ARG) $(SECTOR_ARG) $(if $(OFFLINE),--offline)


review: ## Start the review app at http://127.0.0.1:8000 (edit, pick meme and photos, export the kit)
	$(AGENT) python -m newsinsimple.review_app $(SECTOR_ARG)

launcher: ## Create "News In Simple.app" on the Desktop: starts make review, opens the latest Ready to send page
	$(AGENT) python scripts/make_launcher.py

schedule: ## Run make draft every Thursday 21:00 Asia/Riyadh with a notification (DRY=1 to preview)
	$(AGENT) python scripts/install_schedule.py $(SECTOR_ARG) $(if $(DRY),--dry-run)

unschedule: ## Remove the Thursday make draft job
	$(AGENT) python scripts/install_schedule.py --uninstall $(SECTOR_ARG)

backup: ## Back up pipeline.db, drafts and kits to data/backups/<sector>-<date>/ (keeps the last 8)
	@$(AGENT) python -m newsinsimple.backup $(SECTOR_ARG)

backup-check: ## List the sector's backups with their sizes
	@$(AGENT) python -m newsinsimple.backup --list $(SECTOR_ARG)

# The website (site/) is parked: kept in the repo and tested, not deployed.
site-dev: ## (Parked) Build and run the website and API locally at http://127.0.0.1:8787
	@test -f site/.dev.vars || cp site/.dev.vars.example site/.dev.vars
	cd site && npm run db:migrate:local && npx astro build && npx wrangler dev --ip 127.0.0.1 --port 8787

site-deploy: ## (Parked) The website is not deployed for now
	@echo "The website is parked (see CLAUDE.md). To deploy it anyway: cd site && npm run deploy"; exit 1
