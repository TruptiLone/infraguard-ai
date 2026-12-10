.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-unit test-integration check clean up down logs demo data eda replay-cisco up-streaming bench-spark dashboards check-monitoring train score data-optical optical bench-correlation up-workflows up-gnmi lab-gnmi certs chaos load-test test-agents

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install pinned dependencies (incl. Spark extra) and git hooks
	uv sync --frozen --all-extras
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

test-agents: ## M11 agent loop, guardrails and restore plans (scripted model, no API key)
	uv run pytest tests/unit/test_agents.py tests/unit/test_defense.py -v

test: test-unit ## Alias for unit tests

check: lint typecheck test-unit ## Everything CI runs on each push

clean: ## Remove caches
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist

certs: deploy/certs/ca.pem ## Create the local dev CA and Kafka broker certificate (git-ignored)

deploy/certs/ca.pem:
	uv run python -m infraguard.common.devcerts --out deploy/certs kafka localhost

up: certs ## Build and start the local stack (Kafka, TimescaleDB, ingest, health, API, simulator, Prometheus, Grafana)
	docker compose up -d --build

up-streaming: certs ## Start the stack plus the Spark feature job (needs ~2 GB more RAM)
	docker compose --profile streaming up -d --build

down: ## Stop the stack and delete its volumes
	docker compose --profile streaming down -v

logs: ## Follow service logs
	docker compose logs -f ingest health api simulator

API_KEY ?= ig_local_dev-only-key
demo: ## Show live data through the API (Grafana: http://localhost:3000)
	curl -s localhost:8000/health/ready && echo
	curl -s -H 'X-API-Key: $(API_KEY)' localhost:8000/api/v1/health | python3 -m json.tool
	curl -s -H 'X-API-Key: $(API_KEY)' 'localhost:8000/api/v1/devices?limit=20' | python3 -m json.tool
	curl -s -H 'X-API-Key: $(API_KEY)' \
		'localhost:8000/api/v1/devices/leaf-02/metrics?metric=interface_crc_errors&limit=8' \
		| python3 -m json.tool

data: ## Download and checksum-verify external datasets (into data/raw, never committed)
	uv run python -m infraguard.datasets.manifest data/manifests/cisco-ie-portflap.json

eda: data ## Regenerate the M2 dataset analysis report
	uv run python analysis/eda_cisco_portflap.py > docs/results/m2-cisco-portflap-eda.md

replay-cisco: data ## Replay the Cisco port-flap dataset into the running stack's Kafka (.env from .env.example)
	uv run python -m infraguard.collectors \
		cisco-ie data/raw/cisco-ie-portflap/portflaptypes.csv.gz --kafka

bench-spark: data ## Run the Spark feature job on Cisco data (stack must be up) and write the M3 results
	uv run python benchmarks/spark_cisco_features.py > docs/results/m3-spark-features-cisco.md
	uv run python benchmarks/spark_cisco_features.py --file-order \
		> docs/results/m3-spark-features-cisco-file-order.md

dashboards: ## Regenerate Grafana dashboard JSON from monitoring/grafana/build_dashboards.py
	uv run python monitoring/grafana/build_dashboards.py

check-monitoring: ## Validate Prometheus config and alert rules with promtool (Docker)
	docker run --rm -v $(CURDIR)/monitoring/prometheus:/etc/prometheus:ro --entrypoint promtool \
		prom/prometheus:v3.0.1 check config /etc/prometheus/prometheus.yml

data-optical: ## Download and checksum-verify the optical failure datasets (local use only, ADR-013)
	uv run python -m infraguard.datasets.manifest data/manifests/optical-failure.json

optical: data-optical ## Regenerate the M6 optical failure study
	uv run python analysis/optical_failure_study.py > docs/results/m6-optical-failure.md

train: data ## Train and compare M5 detectors on Cisco data (MLflow store: ./mlflow.db)
	uv run python -m infraguard.ml.train > docs/results/m5-detection-cisco.md

PARQUET_DIR ?= data/processed/raw-parquet
score: ## Score a raw-telemetry Parquet archive with the champion model (stack must be up)
	INFRAGUARD_DATABASE_URL=postgresql://infraguard@localhost:5432/infraguard \
	INFRAGUARD_DATABASE_PASSWORD=$(or $(INFRAGUARD_DATABASE_PASSWORD),local-dev-only) \
		uv run python -m infraguard.ml.score --parquet $(PARQUET_DIR) \
		--tracking-uri sqlite:///$(CURDIR)/mlflow.db

bench-correlation: ## Measure incident correlation on scripted fault scenarios (M7)
	uv run python benchmarks/correlation_scenarios.py > docs/results/m7-correlation.md

up-workflows: certs ## Start the stack plus Temporal and the incident workflow worker (M7)
	INFRAGUARD_TEMPORAL_ADDRESS=temporal:7233 docker compose --profile workflows up --build -d

up-gnmi: certs ## Start the stack with gNMI lab devices, the collector and config security (M8)
	docker compose --profile gnmi up --build -d --scale simulator=0

lab-gnmi: ## Measure the collector against local lab devices -> docs/results/m8-gnmi-collector.md
	uv run python benchmarks/gnmi_collector.py local --devices 20 --interfaces 32 --seconds 60

chaos: ## Failure experiments: broker kill, database outage, consumer kills, Spark kill (~15 min)
	uv run python benchmarks/chaos.py

load-test: ## Load test: 2,000 events/s for 30 minutes plus API queries (MINUTES=, RATE= to change)
	uv run python benchmarks/load_test.py --rate $(or $(RATE),2000) --minutes $(or $(MINUTES),30)
