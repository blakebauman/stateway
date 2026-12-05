# Development and CI commands. CI runs the same targets, so `make check` locally matches it.
# Run `make` or `make help` to list targets.

UV ?= uv
RUN := $(UV) run --locked
IMAGE ?= stateway-service:dev
OUT ?= build/example
ARGS ?=

.DEFAULT_GOAL := help
.PHONY: help sync fix format lint format-check typecheck test schemas release check \
	web-check audit provenance example image image-check local serve serve-stop token agent \
	approvals eval clean

help: ## List targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z-]*:.*## / {printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

sync: ## Install the locked workspace and dev tools
	$(UV) sync --locked

fix: ## Apply ruff fixes and formatting
	$(RUN) ruff check --fix
	$(RUN) ruff format

format: fix ## Alias for fix

lint: ## Lint with ruff
	$(RUN) ruff check

format-check: ## Check formatting without changing files
	$(RUN) ruff format --check

typecheck: ## Type-check with strict mypy
	$(RUN) mypy

test: ## Run tests; pass pytest arguments with ARGS="packages/policy/tests -k chain"
	$(RUN) pytest $(ARGS)

schemas: ## Regenerate JSON Schemas for the versioned formats
	$(RUN) python tools/generate_schemas.py

release: ## Build every package and verify an isolated install
	$(RUN) python tools/verify_release.py

audit: ## Check every locked dependency against known advisories (queries PyPI)
	@mkdir -p build
	$(UV) export --locked --all-packages --all-groups --no-emit-workspace \
		--format requirements.txt --quiet --output-file build/requirements-audit.txt
	$(RUN) pip-audit --disable-pip --require-hashes --progress-spinner off \
		-r build/requirements-audit.txt

provenance: ## Verify locked cedarpy wheels were built by their source repo (needs gh)
	$(RUN) python tools/verify_provenance.py

check: lint format-check typecheck test release ## Run every CI check in CI order

web-check: ## Lint, type-check, test and build the workbench in web/ (needs Node 24 and pnpm)
	cd web && pnpm install --frozen-lockfile && pnpm check && pnpm test && pnpm build

example: ## Run the offline example into OUT (default build/example)
	$(RUN) python -m examples.governed_docs $(OUT)

local: ## Provision build/local/ for local central mode (bundle, catalog, config, signing key)
	$(RUN) python -m tools.local_service

serve: local ## Run central mode locally in Docker on http://127.0.0.1:8080
	docker compose -f deploy/local/compose.yaml up --build --detach --wait
	@echo 'Mint a token: make token ARGS="--intent answer_question" (or --approver)'

token: ## Mint a local token: ARGS="--intent I [--user U]" or ARGS="--approver"
	@$(RUN) python -m tools.local_token $(ARGS)

agent: ## Run the example agent on the local stack: INTENT= MODEL= PROMPT= [AS_USER=]
	@if [ -z "$(INTENT)" ] || [ -z "$(MODEL)" ] || [ -z "$(PROMPT)" ]; then \
		echo 'Usage: make agent INTENT=answer_question MODEL=qwen3.6:27b PROMPT="..." [AS_USER=dana@example.com]'; \
		exit 2; \
	fi
	@STATEWAY_TOKEN="$$($(RUN) python -m tools.local_token --intent '$(INTENT)' \
		$(if $(AS_USER),--user '$(AS_USER)'))" \
		$(RUN) python -m examples.governed_docs.central --intent '$(INTENT)' \
		--model '$(MODEL)' "$(PROMPT)"

eval: ## Evaluate the example skills with a real model: MODEL= [SKILL=] [REPEAT=] [REPORT=]
	@if [ -z "$(MODEL)" ]; then echo 'Usage: make eval MODEL=qwen3.6:27b [SKILL=update-docs] [REPEAT=3] [REPORT=report.json]'; exit 2; fi
	$(RUN) python -m examples.governed_docs.evals --model '$(MODEL)' \
		$(if $(SKILL),--skill '$(SKILL)') $(if $(REPEAT),--repeat '$(REPEAT)') \
		$(if $(REPORT),--out '$(REPORT)')

approvals: ## Act as the local approver: ARGS="list" or ARGS="approve ID --reason ..."
	@STATEWAY_TOKEN="$$($(RUN) python -m tools.local_token --approver)" \
		$(RUN) stateway approvals $(ARGS)

serve-stop: ## Stop local central mode, keeping its decision log volume
	docker compose -f deploy/local/compose.yaml down

image: ## Build the service container image as IMAGE
	docker build --tag $(IMAGE) .

image-check: image ## Build the image and check it runs as the unprivileged user
	test "$$(docker image inspect $(IMAGE) --format '{{.Config.User}}')" = stateway

clean: ## Remove caches and build output (keeps .venv)
	rm -rf .mypy_cache .pytest_cache .ruff_cache .hypothesis build dist
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
