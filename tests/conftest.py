from __future__ import annotations

import os

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("CORS_ORIGINS", "http://localhost:8080")
os.environ.setdefault("APP_URL", "http://localhost:8080")

import pytest
from app.main import app
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def clear_service_account_caches():
    from app.core.service_account import _credentials_cache, _service_account_cache

    _credentials_cache.clear()
    _service_account_cache.clear()
    yield
    _credentials_cache.clear()
    _service_account_cache.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)