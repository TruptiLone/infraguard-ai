.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-unit test-integration check clean

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install pinned dependencies and git hooks
	uv sync --frozen
	uv run pre-commit install

lint: ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-format code
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Static type check (strict on src/)
	uv run mypy

test-unit: ## Fast tests, no Docker
	uv run pytest -m "not integration" --cov --cov-report=term-missing

test-integration: ## Tests that start Kafka/TimescaleDB containers
	uv run pytest -m integration

test: test-unit ## Alias for unit tests

check: lint typecheck test-unit ## Everything CI runs on each push

clean: ## Remove caches
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist
