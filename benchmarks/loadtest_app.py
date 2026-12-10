"""uvicorn factory for the load test: the real API app, built from environment settings."""

from fastapi import FastAPI

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.settings import get_settings


def app() -> FastAPI:
    return create_app(get_settings(), make_pool)
