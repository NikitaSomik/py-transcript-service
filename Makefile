.DEFAULT_GOAL := help
.PHONY: help sync fmt check-fmt lint typecheck audit test verify-fast verify

PIP_AUDIT := uvx --from pip-audit==2.10.1 pip-audit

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
	uv export --locked --format requirements-txt --no-emit-project --no-hashes | $(PIP_AUDIT) --strict -r /dev/stdin

test:           ## Run the tests
	uv run --locked pytest

verify-fast:    ## Quick checks over what this branch changed
	bin/verify-fast

verify:         ## Everything CI runs
verify: check-fmt lint typecheck audit test

## —— Help ————————————————————————————————————————
help:           ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
