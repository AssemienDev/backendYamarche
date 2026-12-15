"""Moteur PostgreSQL async (Neon) et fabrique de sessions.

- `DATABASE_URL` : chaîne **poolée** PgBouncer (hôte `*-pooler.*.neon.tech`) pour l'app.
  asyncpg ne supporte pas les prepared statements derrière PgBouncer en mode
  transaction : `statement_cache_size=0` est forcé.
- `DIRECT_URL` : connexion directe, réservée aux migrations Alembic (hors pooler).

Le moteur est créé paresseusement : tant que `DATABASE_URL` n'est pas configurée,
l'application Firestore historique continue de fonctionner.
"""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.sql import text

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def normalize_async_url(raw: str) -> str:
    """Normalise une URL Neon/Postgres pour asyncpg.

    - `postgresql://` / `postgres://` → `postgresql+asyncpg://`
    - retire `channel_binding` et `sslmode` : asyncpg ne les accepte pas comme
      arguments de connexion (le TLS est passé via `connect_args`, cf. ci-dessous).
    """
    parsed = urlparse(raw)
    scheme = parsed.scheme or ""
    if scheme in ("postgresql", "postgres"):
        scheme = "postgresql+asyncpg"
    query = [(k, v) for k, v in parse_qsl(parsed.query) if k not in ("channel_binding", "sslmode")]
    return urlunparse(parsed._replace(scheme=scheme, query=urlencode(query)))


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "db"}


def asyncpg_connect_args(raw_url: str) -> dict[str, Any]:
    """Arguments asyncpg : cache désactivé (PgBouncer) + contexte SSL si distant."""
    args: dict[str, Any] = {"statement_cache_size": 0}
    host = urlparse(raw_url).hostname or ""
    if host and host not in _LOCAL_HOSTS:
        args["ssl"] = ssl.create_default_context()
    return args


def get_engine() -> AsyncEngine:
    global _engine, _session_factory
    if _engine is not None:
        return _engine
    settings = get_settings()
    raw_url = settings.database_url or settings.direct_url
    if not raw_url:
        raise RuntimeError("DATABASE_URL manquant : configurez Postgres/Neon dans .env")
    url = normalize_async_url(raw_url)
    _engine = create_async_engine(
        url,
        pool_size=5,
        max_overflow=5,
        pool_timeout=30,
        pool_recycle=1800,
        connect_args=asyncpg_connect_args(raw_url),
    )
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


def reset_engine() -> None:
    """Ferme le moteur courant (tests)."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_session() -> AsyncIterator[AsyncSession]:
    """Dépendance FastAPI : une session par requête."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def ping() -> bool:
    """`SELECT 1` avec délai court ; False si Postgres n'est pas configuré/injoignable."""
    settings = get_settings()
    if not settings.postgres_configured:
        return False
    try:
        async def _check() -> bool:
            engine = get_engine()
            async with engine.connect() as conn:
                result = await conn.execute(text("SELECT 1"))
                return result.scalar() == 1

        import asyncio

        return await asyncio.wait_for(_check(), timeout=3.0)
    except Exception:
        return False
