"""Tests d'intégration Postgres/Neon : repositories, transactions, pgvector.

Base de test : `yamarche_test` sur le Postgres local (`docker compose up -d db`),
ou `TEST_DATABASE_URL` si définie (branche Neon dédiée). Sans base joignable,
les tests sont sautés proprement.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from urllib.parse import urlparse, urlunparse

import pytest
from app.core.config import get_settings
from app.core.db import normalize_async_url
from app.models import Base
from app.repositories.catalog import ProductCostRepository, ProductRepository, SupplierRepository
from app.repositories.commerce import OrderRepository, ReturnRepository, SettingsRepository
from app.repositories.community import RecipeIndexRepository, RecipeRepository
from app.repositories.live import NotificationRepository
from app.repositories.users import UserRepository
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


def _test_database_url() -> str:
    raw = os.environ.get("TEST_DATABASE_URL") or ""
    if not raw:
        settings = get_settings()
        raw = settings.direct_url or settings.database_url
    if not raw:
        raw = "postgresql://yamarche:yamarche@localhost:5433/yamarche_dev"
    parsed = urlparse(raw)
    return normalize_async_url(urlunparse(parsed._replace(path="/yamarche_test")))


@pytest.fixture
async def db_engine():
    engine = create_async_engine(_test_database_url(), connect_args={"statement_cache_size": 0})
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
async def session(db_engine) -> AsyncIterator[AsyncSession]:
    tables = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    async with db_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as sess:
        yield sess
        await sess.rollback()


def test_normalize_async_url():
    url = normalize_async_url(
        "postgresql://u:p@ep-x-pooler.aws.neon.tech/db?sslmode=require&channel_binding=require"
    )
    assert url.startswith("postgresql+asyncpg://")
    assert "channel_binding" not in url
    assert "sslmode" not in url  # asyncpg refuse cet argument ; TLS via connect_args

    from app.core.db import asyncpg_connect_args

    remote = asyncpg_connect_args("postgresql://u:p@ep-x-pooler.aws.neon.tech/db?sslmode=require")
    assert remote["statement_cache_size"] == 0
    assert "ssl" in remote
    local = asyncpg_connect_args("postgresql://u:p@localhost:5433/db")
    assert "ssl" not in local


async def test_user_roundtrip_and_extra_preserved(session):
    repo = UserRepository(session)
    await repo.create_dict(
        {
            "id": "uid1",
            "email": "amina@example.com",
            "displayName": "Amina",
            "role": "client",
            "status": "active",
            "whitelisted": True,
            "points": 120,
            "pointsHistory": [{"type": "referral", "points": 50}],
            "modules": None,
            "champInconnuFirestore": "conservé",
        }
    )
    await session.commit()

    user = await repo.get_by_email("Amina@Example.com ")
    assert user is not None
    data = await repo.get_dict("uid1")
    assert data is not None
    assert data["points"] == 120
    assert data["pointsHistory"][0]["points"] == 50
    assert data["modules"] is None  # sémantique legacy : accès complet équipe
    assert data["champInconnuFirestore"] == "conservé"


async def test_catalog_product_and_cost(session):
    suppliers = SupplierRepository(session)
    await suppliers.create_dict({"id": "s1", "name": "Marché", "city": "Abidjan"})
    products = ProductRepository(session)
    await products.create_dict(
        {
            "id": "p1",
            "name": "Poulet fermier",
            "price": 5000,
            "category": "Volailles",
            "supplierId": "s1",
            "originCity": "Abidjan",
            "active": True,
            "status": "approved",
            "prepService": None,
            "sizes": [{"id": "sz1", "label": "1 kg", "price": 5000, "stock": 8}],
        }
    )
    costs = ProductCostRepository(session)
    await costs.upsert_cost("p1", {"cost": 3200, "sizes": {"sz1": 3100}})
    await session.commit()

    product = await products.get_dict("p1")
    assert product is not None
    assert product["price"] == 5000
    assert product["prepService"] is None
    assert product["sizes"][0]["stock"] == 8
    cost = await costs.get_dict("p1")
    assert cost is not None and cost["cost"] == 3200


async def test_settings_merge(session):
    settings = SettingsRepository(session)
    await settings.save_data({"minOrder": 5000, "referral": {"pointsPerReferral": 50}})
    merged = await settings.merge_data({"minOrder": 6000})
    assert merged["minOrder"] == 6000
    assert merged["referral"]["pointsPerReferral"] == 50
    await session.commit()


async def test_order_and_return_flow(session):
    orders = OrderRepository(session)
    await orders.create_dict(
        {
            "id": "order1",
            "userId": "uid1",
            "status": "delivered",
            "paymentStatus": "paid",
            "total": 10000,
            "deliveryFee": 1000,
            "items": [{"id": "p1", "name": "Poulet", "qty": 2, "price": 5000}],
            "statusHistory": [{"status": "delivered", "at": 1700000000000}],
        }
    )
    returns = ReturnRepository(session)
    await returns.create_dict(
        {
            "id": "order1",
            "orderId": "order1",
            "userId": "uid1",
            "status": "requested",
            "amount": 9000,
            "orderTotal": 10000,
            "pickupFee": 1000,
        }
    )
    await session.commit()

    assert await orders.get_dict("order1") is not None
    assert (await orders.list_for_user("uid1"))[0].id == "order1"
    assert (await returns.list_by_status("requested"))[0].id == "order1"

    await returns.update_dict("order1", {"status": "refunded", "refundNet": 8000})
    await session.commit()
    updated = await returns.get_dict("order1")
    assert updated is not None and updated["status"] == "refunded"
    assert updated["refundNet"] == 8000


async def test_transaction_rollback(session):
    repo = UserRepository(session)
    await repo.create_dict({"id": "ghost", "email": "ghost@example.com"})
    await session.rollback()
    assert await repo.get("ghost") is None


async def test_notification_mark_read_idempotent(session):
    repo = NotificationRepository(session)
    notif = await repo.create_notification(
        {"audience": "users", "recipientIds": ["uid1"], "type": "order", "title": "Commande", "desc": "…"}
    )
    await session.commit()
    await repo.mark_read(notif.id, "uid1")
    await repo.mark_read(notif.id, "uid1")
    await session.commit()
    data = await repo.get_dict(notif.id)
    assert data is not None
    assert data["readBy"] == ["uid1"]


async def test_recipe_vector_nearest(session):
    await UserRepository(session).create_dict({"id": "uid1", "email": "auteur@example.com", "role": "client"})
    recipes = RecipeRepository(session)
    indexes = RecipeIndexRepository(session)
    close = [0.05] * 512
    far = [0.95] * 512
    await recipes.create_dict({"id": "r-close", "title": "Proche", "status": "approved", "authorId": "uid1"})
    await recipes.create_dict({"id": "r-far", "title": "Loin", "status": "approved", "authorId": "uid1"})
    await indexes.create_dict({"id": "r-close", "recipeId": "r-close", "embedding": close, "model": "test"})
    await indexes.create_dict({"id": "r-far", "recipeId": "r-far", "embedding": far, "model": "test"})
    await session.commit()

    nearest = await indexes.nearest_recipes(close, limit=2)
    assert [item.recipe_id for item, _ in nearest] == ["r-close", "r-far"]
