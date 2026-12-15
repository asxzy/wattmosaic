# WattMosaic developer entry points.
#
#   make help                 list every target
#   make env venv             first-time setup (.env + dev dependencies)
#   make dev                  local dev stack: engine + HA-ingress stand-in
#   make reload               dev stack with source auto-reload
#   make prod                 production-style stack (base compose only)
#   make check                everything CI runs, locally
#
# Compose target families share one shape: <stack>, <stack>-up, -down, -build,
# -restart, -logs, -ps, -shell, -config. The three stacks differ only in which
# overlay files are passed:
#
#   dev    = docker-compose.yml + docker-compose.dev.yml        (panel :8790)
#   reload = dev + docker-compose.reload.yml                    (auto-reload)
#   prod   = docker-compose.yml                                 (gateway :8787)
#
# Variables you will commonly override on the command line:
#   PYTHON=.venv/bin/python   interpreter for the tool targets
#   SEED=42 MINUTES=120 OUT=data/sim  arguments to `make simulate`
#   BASE_URL=http://...       target for `make smoke` / `make workflow`
#   HOST=user@ha.local        target for `make install-addon`
#   DB=/path/to/copy.db       input for the replay/migration tools

.DEFAULT_GOAL := help
SHELL := /bin/bash

# --- tool / path configuration ------------------------------------------------
PYTHON      ?= .venv/bin/python
PIP         ?= $(PYTHON) -m pip
COMPOSE     ?= docker compose
ENV_FILE    ?= .env

# Compose file sets (order matters: later overlays override earlier ones).
COMPOSE_PROD_FILES   := -f docker-compose.yml
COMPOSE_DEV_FILES    := -f docker-compose.yml -f docker-compose.dev.yml
COMPOSE_RELOAD_FILES := -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.reload.yml

# Services and URLs (kept in sync with the compose files).
ENGINE_SERVICE := engine
PROXY_SERVICE  := ingress-proxy
PROD_URL       ?= http://127.0.0.1:8787
DEV_URL        ?= http://127.0.0.1:8790

# Simulator / replay defaults. Override any of these on the command line.
SEED     ?= 42
MINUTES  ?= 60
INTERVAL ?= 10
OUT      ?= data/sim
FORMAT   ?= jsonl
DB       ?= data/wattmosaic.db
BASE_URL ?= $(PROD_URL)
HOST     ?=

.PHONY: help env venv install status version clean clean-dist

## @ Help & setup
help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} \
	  /^## @/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5); next} \
	  /^[a-zA-Z0-9_-]+:.*?## / {printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2}' \
	  $(MAKEFILE_LIST)
	@printf '\nQuick start: make env venv dev  ->  open %s (panel, no token needed)\n' '$(DEV_URL)'

env: ## Create .env from .env.example if missing (NEVER edit committed secrets)
	@if [[ -f "$(ENV_FILE)" ]]; then echo "$(ENV_FILE) already exists"; \
	else cp .env.example "$(ENV_FILE)" && echo "created $(ENV_FILE) -- fill in HA_URL/HA_TOKEN/WM_API_TOKEN"; fi

venv: ## Create .venv and install the engine plus dev dependencies
	@if [[ ! -x "$(PYTHON)" ]]; then python3 -m venv .venv; fi
	$(PIP) install -e ".[dev]"

install: env venv ## First-time setup: .env + virtualenv + dev dependencies

status: ## Show git status, compose status and the committed version
	@git status --short
	@$(COMPOSE) $(COMPOSE_DEV_FILES) ps || true
	@$(MAKE) --no-print-directory version

version: ## Print the version fields that must agree (see check-release)
	@$(PYTHON) tools/dev/bump_version.py --next 2>/dev/null | sed 's/^/next dev version: /' || true
	@grep -m1 '^version' pyproject.toml
	@grep -m1 '"version"' custom_components/wattmosaic/manifest.json
	@grep -m1 '^version' addon/config.yaml

clean: ## Remove Python/build caches (keeps .venv and data intact)
	find . -path ./.venv -prune -o -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
	find . -path ./.venv -prune -o -name '*.py[co]' -delete 2>/dev/null || true
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov
	rm -rf addon/__pycache__ scripts/__pycache__

clean-dist: ## Remove staged App build output (dist/addon)
	rm -rf dist/addon

# --- Docker compose: local development ---------------------------------------

## @ Dev compose (local)
dev: dev-up ## Alias for dev-up

dev-up: env ## Start dev stack detached, rebuilding the image (panel at http://127.0.0.1:8790)
	$(COMPOSE) $(COMPOSE_DEV_FILES) up -d --build

dev-down: ## Stop and remove the dev stack (keeps the data volume)
	$(COMPOSE) $(COMPOSE_DEV_FILES) down

dev-build: ## Rebuild the engine image for the dev stack
	$(COMPOSE) $(COMPOSE_DEV_FILES) build

dev-restart: ## Restart dev services
	$(COMPOSE) $(COMPOSE_DEV_FILES) restart

dev-stop: ## Stop dev services without removing containers
	$(COMPOSE) $(COMPOSE_DEV_FILES) stop

dev-logs: ## Tail engine + ingress-proxy logs
	$(COMPOSE) $(COMPOSE_DEV_FILES) logs -f $(ENGINE_SERVICE) $(PROXY_SERVICE)

dev-ps: ## Show dev stack container status
	$(COMPOSE) $(COMPOSE_DEV_FILES) ps

dev-shell: ## Open a shell inside the dev engine container
	$(COMPOSE) $(COMPOSE_DEV_FILES) exec $(ENGINE_SERVICE) bash

dev-config: env ## Render the merged dev compose configuration
	$(COMPOSE) $(COMPOSE_DEV_FILES) config

dev-smoke: ## Run the post-deploy smoke test against the dev ingress proxy
	bash scripts/smoke_test.sh "$(DEV_URL)"

dev-health: ## Fetch health/status via the dev ingress proxy
	@curl -fsS "$(DEV_URL)/api/v1/health"; echo
	@curl -fsS "$(DEV_URL)/api/v1/status"; echo

## @ Reload compose (local, auto-reload)
reload: reload-up ## Alias for reload-up

reload-up: env ## Start dev stack with source auto-reload + live panel mounts
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) up -d --build

reload-down: ## Stop and remove the reload stack
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) down

reload-build: ## Rebuild the reload stack image (needed after dependency/Dockerfile changes)
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) build

reload-restart: ## Restart the engine inside the reload stack
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) restart $(ENGINE_SERVICE)

reload-logs: ## Tail the reload engine (watch for component=reload lines)
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) logs -f $(ENGINE_SERVICE)

reload-ps: ## Show reload stack container status
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) ps

reload-shell: ## Open a shell inside the reload engine container
	$(COMPOSE) $(COMPOSE_RELOAD_FILES) exec $(ENGINE_SERVICE) bash

## @ Production compose (base only)
prod: prod-up ## Alias for prod-up

prod-up: env ## Start the production-style stack detached, rebuilding the image
	$(COMPOSE) $(COMPOSE_PROD_FILES) up -d --build

prod-down: ## Stop and remove the production stack (keeps the data volume)
	$(COMPOSE) $(COMPOSE_PROD_FILES) down

prod-build: ## Rebuild the production engine image
	$(COMPOSE) $(COMPOSE_PROD_FILES) build --pull

prod-restart: ## Restart production services
	$(COMPOSE) $(COMPOSE_PROD_FILES) restart

prod-stop: ## Stop production services without removing containers
	$(COMPOSE) $(COMPOSE_PROD_FILES) stop

prod-logs: ## Tail production engine logs
	$(COMPOSE) $(COMPOSE_PROD_FILES) logs -f $(ENGINE_SERVICE)

prod-ps: ## Show production stack container status
	$(COMPOSE) $(COMPOSE_PROD_FILES) ps

prod-shell: ## Open a shell inside the production engine container
	$(COMPOSE) $(COMPOSE_PROD_FILES) exec $(ENGINE_SERVICE) bash

prod-config: env ## Render the merged production compose configuration
	$(COMPOSE) $(COMPOSE_PROD_FILES) config

prod-smoke: ## Run the post-deploy smoke test against the production gateway
	bash scripts/smoke_test.sh "$(PROD_URL)"

prod-volume-rm: ## DANGER: delete the persistent wattmosaic-data volume
	$(COMPOSE) $(COMPOSE_PROD_FILES) down -v

## @ Generic compose pass-through
compose-config: env ## Validate base compose config (uses .env.example when .env is absent)
	$(COMPOSE) $(COMPOSE_PROD_FILES) config -q

compose-pull: ## Pull the newest images for the production stack
	$(COMPOSE) $(COMPOSE_PROD_FILES) pull

# --- Tests & linters ----------------------------------------------------------

## @ Tests & quality gates
test: ## Run the full test suite
	$(PYTHON) -m pytest

test-unit: ## Run fast unit tests
	$(PYTHON) -m pytest tests/unit

test-integration: ## Run cross-module integration tests
	$(PYTHON) -m pytest tests/integration

test-simulation: ## Run seeded ground-truth simulation tests
	$(PYTHON) -m pytest tests/simulation

test-e2e: ## Run end-to-end lifecycle/recovery tests
	$(PYTHON) -m pytest tests/end_to_end

test-acceptance: ## Run the HB §21 acceptance tests (AT-01..AT-20)
	$(PYTHON) -m pytest tests/acceptance

test-cov: ## Run the full suite with a terminal coverage report
	$(PYTHON) -m pytest --cov=engine/wattmosaic_engine --cov-report=term-missing

lint: ## Ruff-check engine, tools and tests
	$(PYTHON) -m ruff check engine tools tests

lint-fix: ## Autofix safe Ruff findings
	$(PYTHON) -m ruff check --fix engine tools tests

format: ## Format Python sources with Ruff
	$(PYTHON) -m ruff format engine tools tests

typecheck: ## Mypy the engine package (advisory in CI)
	$(PYTHON) -m mypy engine/wattmosaic_engine

schemas: ## Regenerate data/schemas from contracts (never hand-edit them)
	$(PYTHON) tools/dev/export_schemas.py

schemas-check: ## Fail if generated schemas differ from the committed ones
	$(PYTHON) tools/dev/export_schemas.py
	git diff --exit-code data/schemas

docs-gen: ## Regenerate the published validation docs from the synthetic household
	$(PYTHON) tools/dev/render_validation_docs.py

docs-check: ## Fail if published validation docs are stale
	$(PYTHON) tools/dev/render_validation_docs.py --check

panel-check: ## Static-check the ingress panel (assets, modules, CSP, vocabulary)
	$(PYTHON) tools/dev/check_panel.py

manifest-check: ## Validate the add-on config.yaml contract
	$(PYTHON) -m tools.dev.check_manifests

cadence-check: ## Static gate against a hard-coded 2 s sampling cadence
	$(PYTHON) tools/dev/check_cadence.py

secrets-check: ## Scan for committed secrets and tracked live-install data
	$(PYTHON) tools/dev/check_secrets.py

hacs-check: ## Validate HACS / Marketplace publication
	$(PYTHON) tools/dev/check_hacs.py

release-check: ## Verify all five version fields agree and are documented
	$(PYTHON) tools/dev/check_release.py

release-tag: ## Check a release candidate tag, e.g. make release-tag TAG=v0.4.0
	$(PYTHON) tools/dev/check_release.py --tag "$(TAG)"

release-main: ## Assert main may carry the current (prerelease) version
	$(PYTHON) tools/dev/check_release.py --channel main

release-stable: ## Assert stable may carry the current (plain) version
	$(PYTHON) tools/dev/check_release.py --channel stable

release-notes: ## Print RELEASE_NOTES.md body for VERSION, e.g. make release-notes VERSION=0.3.0-dev.5
	$(PYTHON) tools/dev/check_release.py --notes-for "$(VERSION)"

validate: ## Fast deployment validation, no image build (CI lint stage)
	bash scripts/validate_addon.sh --no-build

validate-full: ## Full deployment validation including a real Docker image build
	bash scripts/validate_addon.sh

negverify: ## Negative verification: prove each nesting guard's test fails without it
	$(PYTHON) tools/dev/negverify_nesting.py

verify: ## Full verification harness (writes data/verification.json + docs report)
	$(PYTHON) tools/dev/verify.py

verify-only: ## Run selected verify gates, e.g. make verify-only GATES="lint unit_tests"
	$(PYTHON) tools/dev/verify.py --only $(GATES)

check: lint typecheck test schemas-check docs-check panel-check manifest-check cadence-check secrets-check hacs-check release-check validate ## Run all local/CI-equivalent gates

ci: ## Mirror CI more closely (incl. exact schemas diff), without the image build
	$(PYTHON) -m ruff check engine tools tests
	$(PYTHON) -m mypy engine/wattmosaic_engine || true
	$(MAKE) --no-print-directory schemas-check
	$(MAKE) --no-print-directory docs-check
	bash scripts/validate_addon.sh --no-build
	$(PYTHON) -m pytest -q

# --- Dev tools & offline analysis --------------------------------------------

## @ Dev tools (offline)
simulate: ## Generate a synthetic household (SEED/MINUTES/INTERVAL/OUT/FORMAT)
	@mkdir -p "$(OUT)"
	$(PYTHON) -m tools.simulator.cli --seed "$(SEED)" --minutes "$(MINUTES)" \
	  --interval "$(INTERVAL)" --format "$(FORMAT)" --out "$(OUT)" --summary

simulate-strata: ## List available simulator strata
	$(PYTHON) -m tools.simulator.cli --list-strata

simulate-topology: ## Print the simulated topology and exit
	$(PYTHON) -m tools.simulator.cli --print-topology

perf: ## Quick (~60 s) synthetic-load benchmark of the real runtime
	$(PYTHON) tools/dev/perf_runtime.py --quick

perf-full: ## Full synthetic-load benchmark of the real runtime
	$(PYTHON) tools/dev/perf_runtime.py

migrate-rehearse: ## Rehearse migration + backup/rollback on a synthetic DB copy
	$(PYTHON) tools/dev/rehearse_migration.py --synthesize

migrate-rehearse-db: ## Rehearse migration on DB (a copy is made; source is read-only)
	$(PYTHON) tools/dev/rehearse_migration.py --db "$(DB)"

replay-pipeline: ## Diagnose where DB stops in the v3 pipeline (uses a copy)
	$(PYTHON) tools/dev/replay_pipeline.py --db "$(DB)"

replay-gt: ## Replay HA history through the runtime and score topology (HISTORY + GT required)
	$(PYTHON) tools/dev/replay_ground_truth.py --history "$(HISTORY)" --gt "$(GT)"

reference-house: ## Regenerate the synthetic reference household fixtures
	$(PYTHON) tools/dev/make_reference_house.py

icons: ## Regenerate addon/icon.png and addon/logo.png from source geometry
	$(PYTHON) scripts/generate_icons.py

history-pull: ## Pull HA history (READERS required, e.g. make history-pull READERS=readers.json)
	$(PYTHON) tools/dev/ha_history_pull.py --readers "$(READERS)"

ha-inventory: ## Read-only inventory of WattMosaic installs on the live HA
	$(PYTHON) tools/dev/ha_inventory.py

db-version: ## Print the schema version of DB
	PYTHONPATH=engine $(PYTHON) -c \
	  "import sqlite3; from wattmosaic_engine.storage import LATEST_VERSION; \
	   p='$(DB)'; v=sqlite3.connect('file:'+p+'?mode=ro', uri=True).execute('PRAGMA user_version').fetchone()[0]; \
	   print('schema', v, 'latest', LATEST_VERSION)"

db-backup: ## Timestamped local backup of DB into data/backups/
	@mkdir -p data/backups
	cp "$(DB)" "data/backups/$$(basename "$(DB)" .db)-$$(date +%Y%m%d-%H%M%S).db"

# --- Packaging, deployment & smoke -------------------------------------------

## @ Deploy (prod utilities)
package-addon: ## Stage a self-contained HA App build context into dist/addon/
	bash scripts/package_addon.sh

package-check: ## Stage into a temp dir and verify the layout only
	bash scripts/package_addon.sh --check

install-addon: ## Stage and rsync the App to HOST (e.g. make install-addon HOST=user@ha.local)
	@test -n "$(HOST)" || { echo "HOST is required, e.g. make install-addon HOST=user@ha.local" >&2; exit 2; }
	bash scripts/package_addon.sh --install "$(HOST)"

smoke: ## Post-deploy smoke test against BASE_URL (default $(PROD_URL))
	bash scripts/smoke_test.sh "$(BASE_URL)"

workflow: ## Full build -> migrate -> smoke -> observe against BASE_URL
	bash scripts/run_workflow.sh "$(BASE_URL)"

workflow-remote: ## Workflow for a remote DB (skip local migrate/build stages)
	WM_SKIP_MIGRATE=1 WM_SKIP_BUILD=1 bash scripts/run_workflow.sh "$(BASE_URL)"

compose-backup-db: ## Copy the database out of the production container
	mkdir -p data/backups
	$(COMPOSE) $(COMPOSE_PROD_FILES) cp $(ENGINE_SERVICE):/data/wattmosaic.db \
	  "data/backups/wattmosaic-$$(date +%Y%m%d-%H%M%S).db"
