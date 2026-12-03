from __future__ import annotations

import pytest
from app.core.firebase_auth import AuthUser
from app.core.security import current_user
from app.main import app
from fastapi.testclient import TestClient

from tests.test_returns_users import FakeDB, _async_value


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    users = {
        "products": {"id": "products", "role": "vendeur", "status": "active", "modules": ["produits"]},
        "promos": {"id": "promos", "role": "vendeur", "status": "active", "modules": ["promos"]},
        "payment": {"id": "payment", "role": "vendeur", "status": "active", "modules": ["paiement"]},
        "blog": {"id": "blog", "role": "vendeur", "status": "active", "modules": ["blog"]},
    }
    monkeypatch.setattr("app.api.v1.endpoints.catalog.get_firestore", lambda which="core": _async_value(db))
    monkeypatch.setattr("app.api.v1.endpoints.catalog.get_user_doc", lambda uid: _async_value(users.get(uid)))

    def auth_as(uid: str):
        app.dependency_overrides[current_user] = lambda: AuthUser(uid=uid)

    yield TestClient(app), db, auth_as
    app.dependency_overrides.clear()


def _headers():
    return {"Authorization": "Bearer x"}


def test_create_product_writes_public_and_cost_docs(api):
    client, db, auth_as = api
    auth_as("products")
    res = client.post(
        "/api/catalog/products",
        json={"name": "Poulet", "price": 5000, "category": "Volailles", "cost": 3200, "active": True},
        headers=_headers(),
    )
    assert res.status_code == 200, res.text
    product_id = res.json()["id"]
    assert db.docs[f"products/{product_id}"]["price"] == 5000
    assert db.docs[f"productCosts/{product_id}"]["cost"] == 3200


def test_wrong_module_cannot_create_product(api):
    client, db, auth_as = api
    auth_as("blog")
    res = client.post(
        "/api/catalog/products",
        json={"name": "Poulet", "price": 5000},
        headers=_headers(),
    )
    assert res.status_code == 403
    assert not any(path.startswith("products/") for path in db.docs)


def test_product_preserves_untouched_stock(api):
    client, db, auth_as = api
    db.docs["products/p1"] = {
        "id": "p1",
        "sizes": [{"id": "s1", "label": "1 kg", "price": 5000, "stock": 12}],
    }
    db.docs["productCosts/p1"] = {"cost": 3000, "sizes": {"s1": 2800}}
    auth_as("products")
    res = client.patch(
        "/api/catalog/products/p1",
        json={
            "sizes": [{"id": "s1", "label": "1 kg", "price": 5500, "stock": 0}],
            "preserveStockIds": ["s1"],
            "costSizes": {"s1": 2900},
        },
        headers=_headers(),
    )
    assert res.status_code == 200, res.text
    assert db.docs["products/p1"]["sizes"][0]["stock"] == 12
    assert db.docs["products/p1"]["sizes"][0]["price"] == 5500
    assert db.docs["productCosts/p1"]["sizes"]["s1"] == 2900


def test_settings_sections_are_module_gated(api):
    client, db, auth_as = api
    auth_as("blog")
    res = client.patch(
        "/api/catalog/settings",
        json={"section": "referral", "values": {"pointsPerReferral": 50, "pointValue": 10, "filleulDiscountPercent": 10}},
        headers=_headers(),
    )
    assert res.status_code == 403

    auth_as("payment")
    res = client.patch(
        "/api/catalog/settings",
        json={
            "section": "payment",
            "values": {
                "prepEnabled": True,
                "minOrder": 5000,
                "deliverySlots": ["08:00-10:00"],
                "slotLeadMinutes": 60,
                "slotDays": 6,
                "slotMinDays": 1,
            },
        },
        headers=_headers(),
    )
    assert res.status_code == 200, res.text
    assert db.docs["settings/app"]["minOrder"] == 5000


def test_promo_duplicate_rejected(api):
    client, db, auth_as = api
    db.docs["promoCodes/YAM10"] = {"id": "YAM10"}
    auth_as("promos")
    res = client.post(
        "/api/catalog/promos",
        json={"code": "YAM10", "type": "percent", "value": 10, "applyToProducts": True},
        headers=_headers(),
    )
    assert res.status_code == 409
