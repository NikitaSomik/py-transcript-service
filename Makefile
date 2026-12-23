.DEFAULT_GOAL := help
SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.PHONY: help build up up-with-monolith down logs sync fmt check-fmt lint typecheck audit test verify-fast verify

TEST_DATABASE_URL ?= postgresql://transcript:secret@127.0.0.1:5434/transcript

## —— Docker ——————————————————————————————————————
build:          ## Rebuild the Transcript image
	docker compose build

up:             ## Start the API, the worker, PostgreSQL and RustFS, migrations applied
	docker compose up -d --wait

up-with-monolith: ## Start them on the monolith's network and its S3 storage; the monolith first
	docker compose -f compose.yaml -f compose.monolith.yaml up -d --wait

down:           ## Stop the containers
	docker compose down

logs:           ## Follow the containers' logs
	docker compose logs -f

## —— Setup ———————————————————————————————————————
sync:           ## Install the locked dependencies into .venv
	uv sync --locked

## —— Checks ——————————————————————————————————————
fmt:            ## Format the code and sort the imports
	uv run --locked ruff check --select I --fix .
	uv run --locked ruff format .

check-fmt:      ## Fail on code that ruff format would change
	uv run --locked ruff format --check .

lint:           ## Run ruff's linter
	uv run --locked ruff check .

typecheck:      ## Run mypy --strict
	uv run --locked mypy

audit:          ## Check the locked dependencies for known vulnerabilities
	uv export --locked --format requirements-txt --no-emit-project --output-file .audit-requirements.txt
	uv run --locked pip-audit --strict --disable-pip --require-hashes -r .audit-requirements.txt || { rm -f .audit-requirements.txt; exit 1; }
	rm -f .audit-requirements.txt

test:           ## Run the tests; needs the database of `make up`
	TEST_DATABASE_URL='$(TEST_DATABASE_URL)' uv run --locked pytest

verify-fast:    ## Quick checks over what this branch changed
	bin/verify-fast

verify:         ## Everything CI runs
verify: check-fmt lint typecheck audit test

## —— Help ————————————————————————————————————————
help:           ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
