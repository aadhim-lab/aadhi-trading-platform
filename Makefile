# One entry point for every thread and for CI. `make help` lists the targets.
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV := uv
DART ?= dart

.PHONY: decisions help bootstrap contracts contracts-check lint format typecheck test test-py test-ts test-dart guards conformance acceptance evidence licences vulnerabilities tracker-sync check clean dev-up dev-down

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

bootstrap: ## Install every dependency and generate contract code (run this first)
	$(UV) sync --all-packages
	pnpm install --frozen-lockfile
	$(MAKE) contracts

contracts: ## Check the contract files and generate Python, TypeScript and Dart code
	$(UV) run python packages/contracts/scripts/generate.py

contracts-check: ## Check the contract files only (fast; no code generation)
	$(UV) run python packages/contracts/scripts/bundle.py
	REDOCLY_TELEMETRY=off pnpm exec redocly lint packages/contracts/dist/openapi.yaml --config packages/contracts/redocly.yaml

lint: ## Lint Python
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Format Python
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## Type-check Python and TypeScript
	$(UV) run mypy packages/sdk/python/src packages/contracts/python/src/aadhi_contracts/base.py services adapters tools/evidence/src
	pnpm -r --if-present run typecheck

test-py: ## Python tests (packages, services, adapters, guards)
	$(UV) run pytest

test-ts: ## TypeScript tests
	pnpm -r --if-present run test

test-dart: ## Dart tests and analysis of the generated mobile client
	cd packages/sdk/dart && $(DART) pub get && $(DART) analyze --fatal-infos && $(DART) test
	cd packages/contracts/dist/dart && $(DART) pub get && $(DART) analyze --no-fatal-warnings

test: test-py test-ts ## Python and TypeScript tests

guards: ## Repository guards only (no live trading, separation, structure, brand)
	$(UV) run pytest tests/guards -q

conformance: ## Show, per service, which contract operations are built
	$(UV) run python tools/conformance.py

acceptance: ## Acceptance tests only (tests/acceptance, one folder per group)
	$(UV) run pytest tests/acceptance -q

decisions: ## List the decision records
	@head -qn 1 docs/adr/[0-9]*.md

# The results of the web tests, and of the phone tests when they were run.
# The stack check runs in the pipeline only: here its script says what it would prove, and the
# pipeline refuses a tracker that its real run does not bear out.
CLIENT_RESULTS = --junit web=.evidence/web.xml --promised stack=platform/ci/stack-check.sh $(if $(shell command -v flutter),--flutter mobile=.evidence/mobile.json)

evidence: ## Run every Python, web and phone test and report what this build proves (written to .evidence/)
	$(UV) run pytest -q --evidence-out .evidence/pytest.json
	pnpm --filter @aadhi/web run test --reporter=default --reporter=junit --outputFile.junit=../../.evidence/web.xml
	@if command -v flutter >/dev/null; then cd apps/mobile && flutter test --machine > ../../.evidence/mobile.json; \
	else rm -f .evidence/mobile.json; echo "Flutter is not installed: the phone tests are left out of the evidence"; fi
	$(UV) run python -m aadhi_evidence report $(if $(shell command -v flutter),--strict) $(CLIENT_RESULTS)

vulnerabilities: ## Known vulnerabilities in the packages we use (needs OSV-Scanner)
	$(UV) run python tools/vulnerabilities.py

licences: ## Rebuild the licence register after a change of dependencies
	$(UV) run python tools/licences.py write && $(UV) run python tools/licences.py check

tracker-sync: evidence ## Set the status and evidence columns of docs/tracker from the tests
	@command -v flutter >/dev/null || { echo "Install Flutter first: without the phone tests the tracker would lose what they prove"; exit 1; }
	$(UV) run python -m aadhi_evidence sync $(CLIENT_RESULTS)

check: contracts-check lint typecheck test ## Everything CI runs except Dart

edge-routes: ## Generate the edge proxy's routing table from the contract (platform/edge/routes.caddy)
	$(UV) run python platform/edge/generate_routes.py > platform/edge/routes.caddy

dev-up: ## Start local PostgreSQL, Redis and Redpanda
	docker compose -f platform/compose/docker-compose.dev.yml up -d --wait

dev-down: ## Stop local infrastructure (keeps data)
	docker compose -f platform/compose/docker-compose.dev.yml down

clean: ## Remove generated code and caches
	rm -rf packages/contracts/dist packages/contracts/python/src/aadhi_contracts/_generated packages/contracts/ts/src/generated
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache .mypy_cache .ruff_cache
