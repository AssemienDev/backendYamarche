from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from urllib.parse import urlparse, urlunparse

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


def pg_test_database_url() -> str:
    """URL de la base de test : TEST_DATABASE_URL, sinon la base `/yamarche_test`
    du serveur configuré (Docker local : `docker compose up -d db`)."""
    from app.core.config import get_settings
    from app.core.db import normalize_async_url

    raw = os.environ.get("TEST_DATABASE_URL") or ""
    if not raw:
        settings = get_settings()
        raw = settings.direct_url or settings.database_url
    if not raw:
        raw = "postgresql://yamarche:yamarche@localhost:5433/yamarche_dev"
    parsed = urlparse(raw)
    return normalize_async_url(urlunparse(parsed._replace(path="/yamarche_test")))


@pytest.fixture
async def pg_engine():
    """Moteur Postgres de test (skip propre si la base est injoignable)."""
    from app.core.db import asyncpg_connect_args
    from app.models import Base
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    raw = pg_test_database_url()
    engine = create_async_engine(raw, connect_args=asyncpg_connect_args(raw))
    try:
        async with asyncio.timeout(5):
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                await conn.run_sync(Base.metadata.create_all)
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Postgres de test indisponible (docker compose up -d db) : {exc}")
    yield engine
    await engine.dispose()


@pytest.fixture
async def pg_factory(pg_engine):
    """Fabrique de sessions sur base tronquée : départ propre par test."""
    from app.models import Base
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    async with pg_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    return async_sessionmaker(pg_engine, expire_on_commit=False)


@pytest.fixture
async def pg_session(pg_factory) -> AsyncIterator:
    async with pg_factory() as session:
        yield session
        await session.rollback()
