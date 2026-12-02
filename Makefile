.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-unit test-integration check clean up down logs demo data eda replay-cisco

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

up: ## Build and start the local stack (Kafka, TimescaleDB, ingest, API, simulator)
	docker compose up -d --build

down: ## Stop the stack and delete its volumes
	docker compose down -v

logs: ## Follow service logs
	docker compose logs -f ingest api simulator

demo: ## Show live data through the API
	curl -s localhost:8000/health/ready && echo
	curl -s 'localhost:8000/api/v1/devices?limit=20' | python3 -m json.tool
	curl -s 'localhost:8000/api/v1/devices/leaf-02/metrics?metric=interface_crc_errors&limit=8' | python3 -m json.tool

data: ## Download and checksum-verify external datasets (into data/raw, never committed)
	uv run python -m infraguard.datasets.manifest data/manifests/cisco-ie-portflap.json

eda: data ## Regenerate the M2 dataset analysis report
	uv run python analysis/eda_cisco_portflap.py > docs/results/m2-cisco-portflap-eda.md

replay-cisco: data ## Replay the Cisco port-flap dataset into the running stack's Kafka
	INFRAGUARD_KAFKA_BOOTSTRAP_SERVERS=localhost:29092 uv run python -m infraguard.collectors \
		cisco-ie data/raw/cisco-ie-portflap/portflaptypes.csv.gz --kafka
