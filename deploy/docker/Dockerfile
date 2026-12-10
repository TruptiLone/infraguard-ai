# One image for every InfraGuard service; the compose `command` picks the entry point.
# Multi-stage: build deps with uv, ship a slim runtime that runs as a non-root user.

FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv==0.5.11
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra workflows --extra gnmi --extra agents --no-install-project
COPY src ./src
# The temporalio wheel also ships its Rust SDK's source tree (13 MB). Nothing imports it,
# and its workspace lock lists crates the compiled bridge does not contain (an S3 driver with
# a vulnerable JSON crate), so the image scan would report code we do not run.
RUN uv sync --frozen --no-dev --extra workflows --extra gnmi --extra agents \
    && rm -rf .venv/lib/python3.12/site-packages/temporalio/bridge/sdk-core

FROM python:3.12-slim AS runtime
# Pick up Debian security fixes released after the base image was built (the CI Trivy scan
# fails on fixable HIGH/CRITICAL findings; first catch: libzstd CVE-2026-124851).
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 infraguard
WORKDIR /app
COPY --from=build --chown=infraguard:infraguard /app /app
COPY --chown=infraguard:infraguard alembic.ini ./
COPY --chown=infraguard:infraguard migrations ./migrations
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER infraguard
EXPOSE 8000
CMD ["python", "-m", "infraguard.api"]
