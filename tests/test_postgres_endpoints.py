"""Tests d'intégration des endpoints users/catalogue sur Postgres (repositories).

Mêmes assertions que les anciens tests FakeDB (Firestore), mais contre une vraie
base : `get_session` est surchargé vers la base de test, l'auth est simulée par
`current_user`, et les notifications sont neutralisées.
"""

from __future__ import annotations

import httpx
import pytest
from app.core.db import get_session
from app.core.firebase_auth import AuthUser
from app.core.security import current_user
from app.main import app
from app.repositories.catalog import (
    CourierRepository,
    ProductCostRepository,
    ProductRepository,
    PromoCodeRepository,
    SupplierRepository,
)
from app.repositories.commerce import DeliveryCodeRepository, OrderRepository, SettingsRepository
from app.repositories.community import RecipeRepository
from app.repositories.users import UserRepository


@pytest.fixture
async def api(pg_factory, monkeypatch):
    async def _noop(**kwargs):
        return "nid"

    async def _noop_push(*args, **kwargs):
        return {"sent": 0}

    monkeypatch.setattr("app.api.v1.endpoints.users.create_notification", _noop)
    monkeypatch.setattr("app.api.v1.endpoints.returns.create_notification", _noop)
    monkeypatch.setattr("app.api.v1.endpoints.orders.push_order_status_safe", _noop_push)
    monkeypatch.setattr("app.api.v1.endpoints.order_status.push_order_status_safe", _noop_push)
    monkeypatch.setattr("app.api.v1.endpoints.delivery.push_order_status_safe", _noop_push)
    monkeypatch.setattr("app.api.v1.endpoints.delivery.push_order_status", _noop_push)
    monkeypatch.setattr("app.services.jeko_settle.push_order_status_safe", _noop_push)

    async def _session_override():
        async with pg_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session_override

    def auth_as(uid: str) -> None:
        app.dependency_overrides[current_user] = lambda: AuthUser(uid=uid)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, auth_as, pg_factory
    app.dependency_overrides.clear()


async def _seed_user(factory, data: dict) -> None:
    async with factory() as session:
        await UserRepository(session).create_dict(data)
        await session.commit()


async def test_users_whitelist_and_owner_guard(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "staff", "role": "vendeur", "status": "active", "modules": ["clients"]})
    await _seed_user(factory, {"id": "owner", "role": "admin", "status": "active", "isOwner": True})
    await _seed_user(factory, {"id": "target", "role": "client", "status": "active"})

    auth_as("staff")
    res = await client.patch("/api/users/target", json={"action": "whitelist", "whitelisted": True})
    assert res.status_code == 200, res.text
    async with factory() as session:
        target = await UserRepository(session).get_dict("target")
    assert target is not None and target["whitelisted"] is True

    res = await client.patch("/api/users/target", json={"action": "role", "role": "vendeur"})
    assert res.status_code == 403

    auth_as("owner")
    res = await client.patch("/api/users/target", json={"action": "role", "role": "vendeur"})
    assert res.status_code == 200, res.text
    async with factory() as session:
        target = await UserRepository(session).get_dict("target")
    assert target is not None
    assert target["role"] == "vendeur"
    assert target["modules"] == []


async def test_referral_reward(api):
    client, auth_as, factory = api
    async with factory() as session:
        await CourierRepository(session).create_dict({"id": "c1", "name": "Livreur", "phone": "0700000000"})
        await session.commit()
    await _seed_user(factory, {"id": "courier", "role": "vendeur", "status": "active", "modules": ["mes_livraisons"], "courierId": "c1"})
    await _seed_user(factory, {"id": "referrer", "role": "client", "status": "active", "points": 0, "pointsHistory": []})
    await _seed_user(factory, {"id": "client", "role": "client", "status": "active", "referredBy": "referrer", "displayName": "Filleul"})
    async with factory() as session:
        await OrderRepository(session).create_dict(
            {"id": "done", "userId": "client", "status": "delivered", "paymentStatus": "paid"}
        )
        await session.commit()

    auth_as("courier")
    res = await client.post("/api/users/referral-reward", json={"orderId": "done"})
    assert res.status_code == 200, res.text
    assert res.json()["points"] == 50
    async with factory() as session:
        referrer = await UserRepository(session).get_dict("referrer")
        buyer = await UserRepository(session).get_dict("client")
    assert referrer is not None and referrer["points"] == 50
    assert buyer is not None and buyer["referralRewarded"] is True


async def test_create_product_writes_product_and_cost(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "products", "role": "vendeur", "status": "active", "modules": ["produits"]})
    async with factory() as session:
        await SupplierRepository(session).create_dict({"id": "s1", "name": "Marché", "city": "Abidjan"})
        await session.commit()

    auth_as("products")
    res = await client.post(
        "/api/catalog/products",
        json={"name": "Poulet", "price": 5000, "category": "Volailles", "supplierId": "s1", "cost": 3200, "active": True},
    )
    assert res.status_code == 200, res.text
    product_id = res.json()["id"]
    async with factory() as session:
        product = await ProductRepository(session).get_dict(product_id)
        cost = await ProductCostRepository(session).get_dict(product_id)
    assert product is not None and product["price"] == 5000
    assert cost is not None and cost["cost"] == 3200


async def test_wrong_module_cannot_create_product(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "blog", "role": "vendeur", "status": "active", "modules": ["blog"]})

    auth_as("blog")
    res = await client.post("/api/catalog/products", json={"name": "Poulet", "price": 5000})
    assert res.status_code == 403
    async with factory() as session:
        assert await ProductRepository(session).list_where(limit=10) == []


async def test_product_preserves_untouched_stock(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "products", "role": "vendeur", "status": "active", "modules": ["produits"]})
    async with factory() as session:
        await ProductRepository(session).create_dict(
            {"id": "p1", "name": "Poulet", "sizes": [{"id": "s1", "label": "1 kg", "price": 5000, "stock": 12}]}
        )
        await ProductCostRepository(session).upsert_cost("p1", {"cost": 3000, "sizes": {"s1": 2800}})
        await session.commit()

    auth_as("products")
    res = await client.patch(
        "/api/catalog/products/p1",
        json={
            "sizes": [{"id": "s1", "label": "1 kg", "price": 5500, "stock": 0}],
            "preserveStockIds": ["s1"],
            "costSizes": {"s1": 2900},
        },
    )
    assert res.status_code == 200, res.text
    async with factory() as session:
        product = await ProductRepository(session).get_dict("p1")
        cost = await ProductCostRepository(session).get_dict("p1")
    assert product is not None
    assert product["sizes"][0]["stock"] == 12
    assert product["sizes"][0]["price"] == 5500
    assert cost is not None and cost["sizes"]["s1"] == 2900


async def test_settings_sections_are_module_gated(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "blog", "role": "vendeur", "status": "active", "modules": ["blog"]})
    await _seed_user(factory, {"id": "payment", "role": "vendeur", "status": "active", "modules": ["paiement"]})

    auth_as("blog")
    res = await client.patch(
        "/api/catalog/settings",
        json={"section": "referral", "values": {"pointsPerReferral": 50, "pointValue": 10, "filleulDiscountPercent": 10}},
    )
    assert res.status_code == 403

    auth_as("payment")
    res = await client.patch(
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
    )
    assert res.status_code == 200, res.text
    async with factory() as session:
        data = await SettingsRepository(session).get_data("app")
    assert data["minOrder"] == 5000


async def test_promo_duplicate_rejected(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "promos", "role": "vendeur", "status": "active", "modules": ["promos"]})
    async with factory() as session:
        await PromoCodeRepository(session).create_dict({"id": "YAM10", "type": "percent", "value": 10}, "YAM10")
        await session.commit()

    auth_as("promos")
    res = await client.post(
        "/api/catalog/promos",
        json={"code": "YAM10", "type": "percent", "value": 10, "applyToProducts": True},
    )
    assert res.status_code == 409


async def test_returns_full_flow(api):
    from datetime import UTC, datetime, timedelta

    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client", "role": "client", "status": "active", "whitelisted": True})
    await _seed_user(factory, {"id": "staff", "role": "vendeur", "status": "active", "modules": ["retours", "commandes"]})
    async with factory() as session:
        await OrderRepository(session).create_dict(
            {
                "id": "order1",
                "userId": "client",
                "status": "delivered",
                "paymentStatus": "paid",
                "total": 10000,
                "discount": 0,
                "deliveryFee": 1000,
                "deliveredAt": datetime.now(UTC) - timedelta(hours=1),
                "items": [{"name": "Poulet", "qty": 2, "price": 5000}],
                "statusHistory": [{"status": "delivered", "at": int((datetime.now(UTC) - timedelta(hours=1)).timestamp() * 1000)}],
            }
        )
        await session.commit()

    auth_as("client")
    res = await client.post(
        "/api/returns",
        json={"orderId": "order1", "picked": [2], "reason": "Produit abîmé", "details": "abc"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == 10000
    async with factory() as session:
        from app.repositories.commerce import ReturnRepository

        ret = await ReturnRepository(session).get_dict("order1")
    assert ret is not None and ret["status"] == "requested" and ret["pickupFee"] == 1000

    auth_as("staff")
    res = await client.patch("/api/returns/order1", json={"action": "review", "approve": True, "amount": 10000})
    assert res.status_code == 200, res.text
    async with factory() as session:
        ret = await ReturnRepository(session).get_dict("order1")
    assert ret is not None and ret["status"] == "offered"

    auth_as("client")
    res = await client.patch("/api/returns/order1", json={"action": "respond", "accept": True})
    assert res.status_code == 200, res.text
    async with factory() as session:
        ret = await ReturnRepository(session).get_dict("order1")
    assert ret is not None and ret["status"] == "approved" and ret["pickupFeeCharged"] == 1000

    auth_as("staff")
    res = await client.patch("/api/returns/order1", json={"action": "received"})
    assert res.status_code == 200, res.text
    res = await client.patch(
        "/api/returns/order1", json={"action": "refund", "method": "orange", "ref": "R1"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == 9000
    async with factory() as session:
        ret = await ReturnRepository(session).get_dict("order1")
        order = await OrderRepository(session).get_dict("order1")
    assert ret is not None and ret["status"] == "refunded"
    assert order is not None and order["refundAmount"] == 9000 and order["paymentStatus"] == "refunded"


async def _seed_order_catalog(factory) -> None:
    from datetime import datetime

    from app.services.pricing.slots import build_slot_options

    settings = {
        "minOrder": 5000,
        "deliveryFee": 500,
        "paymentMethods": [{"id": "online", "fee": 200}],
        "deliverySlots": ["10:00-12:00"],
        "slotDays": 3,
        "slotLeadMinutes": 60,
        "slotMinDays": 0,
    }
    async with factory() as session:
        await ProductRepository(session).create_dict(
            {
                "id": "riz1",
                "name": "Riz",
                "category": "Céréales",
                "price": 1000,
                "unit": "1 kg",
                "active": True,
                "status": "approved",
                "sizes": [
                    {"id": "a", "label": "1 kg", "price": 1000, "stock": 10},
                    {"id": "b", "label": "5 kg", "price": 4500, "stock": 3},
                ],
            }
        )
        await SettingsRepository(session).save_data(settings)
        await session.commit()
    options = build_slot_options(
        slots=settings["deliverySlots"],
        days=settings["slotDays"],
        lead_minutes=settings["slotLeadMinutes"],
        min_days_ahead=settings["slotMinDays"],
        now=datetime.now(),
    )
    for day in options:
        for slot in day["slots"]:
            if slot.get("available"):
                _seed_order_catalog.slot = {"date": day["date"], "id": slot["id"]}
                return
    raise AssertionError("aucun créneau disponible pour le test")


async def test_create_order_decrements_stock(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    await _seed_order_catalog(factory)

    auth_as("client1")
    res = await client.post(
        "/api/order",
        json={
            "items": [{"id": "riz1", "sizeId": "b", "qty": 2}],
            "customerName": "Awa Koné",
            "phone": "+225 01 02 03 04 05",
            "position": {"lat": 5.36, "lng": -4.0},
            "slot": _seed_order_catalog.slot,
            "paymentMethod": "online",
        },
    )
    assert res.status_code == 200, res.text
    order_id = res.json()["orderId"]
    async with factory() as session:
        order = await OrderRepository(session).get_dict(order_id)
        product = await ProductRepository(session).get_dict("riz1")
    assert order is not None and order["status"] == "pending" and order["total"] == res.json()["total"]
    assert product is not None
    sizes = {s["id"]: s for s in product["sizes"]}
    assert sizes["b"]["stock"] == 1
    assert product["salesCount"] == 2


async def test_client_cancel_restores_stock(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        await ProductRepository(session).create_dict(
            {
                "id": "riz1",
                "name": "Riz",
                "active": True,
                "status": "approved",
                "salesCount": 2,
                "sizes": [{"id": "b", "label": "5 kg", "price": 4500, "stock": 1}],
            }
        )
        await OrderRepository(session).create_dict(
            {
                "id": "ord-cancel1",
                "userId": "client1",
                "status": "pending",
                "paymentStatus": "unpaid",
                "total": 9000,
                "stockReserved": True,
                "items": [{"id": "riz1", "sizeId": "b", "qty": 2, "price": 4500, "stockTracked": True}],
            }
        )
        await session.commit()

    auth_as("client1")
    res = await client.post("/api/order-cancel", json={"orderId": "ord-cancel1"})
    assert res.status_code == 200, res.text
    async with factory() as session:
        order = await OrderRepository(session).get_dict("ord-cancel1")
        product = await ProductRepository(session).get_dict("riz1")
    assert order is not None and order["status"] == "cancelled"
    assert product is not None
    assert product["sizes"][0]["stock"] == 3
    assert product["salesCount"] == 0


async def test_order_status_ready_and_payment(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "staff", "role": "vendeur", "status": "active", "modules": ["commandes", "paiement"]})
    async with factory() as session:
        await OrderRepository(session).create_dict(
            {"id": "ord1", "userId": "client1", "status": "pending", "paymentStatus": "unpaid", "total": 5000, "items": []}
        )
        await session.commit()

    auth_as("staff")
    res = await client.post("/api/orders/ord1/status", json={"status": "ready"})
    assert res.status_code == 200, res.text
    res = await client.post("/api/orders/ord1/payment", json={"by": "staff"})
    assert res.status_code == 200, res.text
    async with factory() as session:
        order = await OrderRepository(session).get_dict("ord1")
    assert order is not None and order["status"] == "ready" and order["paymentStatus"] == "paid"
    assert any(h.get("status") == "ready" for h in order["statusHistory"])


async def test_delivery_code_flow(api):
    client, auth_as, factory = api
    async with factory() as session:
        await CourierRepository(session).create_dict({"id": "c1", "name": "Livreur Un", "phone": "0700000001"})
        await session.commit()
    await _seed_user(factory, {"id": "stafflv", "role": "vendeur", "status": "active", "modules": ["livraisons"]})
    await _seed_user(factory, {"id": "courieru", "role": "vendeur", "status": "active", "modules": ["mes_livraisons"], "courierId": "c1"})
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        await OrderRepository(session).create_dict(
            {"id": "ordliv1", "userId": "client1", "status": "ready", "courierId": "c1", "total": 5000, "items": []}
        )
        await session.commit()

    auth_as("stafflv")
    res = await client.post("/api/delivery", json={"action": "label", "orderId": "ordliv1"})
    assert res.status_code == 200, res.text
    token = res.json()["token"]
    payload = res.json()["payload"]
    assert payload == f"YAM1:ordliv1:{token}"

    auth_as("courieru")
    res = await client.post("/api/delivery", json={"action": "pickup", "orderId": "ordliv1", "qr": payload})
    assert res.status_code == 200, res.text
    res = await client.post("/api/delivery", json={"action": "handover", "orderId": "ordliv1"})
    assert res.status_code == 200, res.text
    async with factory() as session:
        rec = await DeliveryCodeRepository(session).get_dict("ordliv1")
    assert rec is not None and rec.get("code")
    code = str(rec["code"])
    wrong = "999999" if code != "999999" else "111111"
    res = await client.post("/api/delivery", json={"action": "confirm", "orderId": "ordliv1", "code": wrong})
    assert res.status_code == 403, res.text
    res = await client.post("/api/delivery", json={"action": "confirm", "orderId": "ordliv1", "code": code})
    assert res.status_code == 200, res.text
    async with factory() as session:
        order = await OrderRepository(session).get_dict("ordliv1")
    assert order is not None and order["status"] == "delivered" and order.get("deliveryVerified") is True


async def test_settle_order_paid(pg_session, monkeypatch):
    from app.core.jeko import build_reference
    from app.services.jeko_settle import settle_order

    async def _noop_push(*args, **kwargs):
        return {"sent": 0}

    monkeypatch.setattr("app.services.jeko_settle.push_order_status_safe", _noop_push)

    await OrderRepository(pg_session).create_dict(
        {
            "id": "pay1",
            "userId": "client1",
            "status": "pending",
            "paymentStatus": "unpaid",
            "total": 10000,
            "jekoPaymentRequestId": "req-1",
        }
    )
    await pg_session.commit()
    outcome = await settle_order(
        "pay1",
        {
            "id": "req-1",
            "status": "success",
            "reference": build_reference("pay1", 1),
            "transaction": {"id": "tx-9", "amount": {"amount": 1000000}},
        },
        session=pg_session,
    )
    assert outcome["state"] == "paid"
    order = await OrderRepository(pg_session).get_dict("pay1")
    assert order is not None
    assert order["paymentStatus"] == "paid"
    assert order["paymentRef"] == "tx-9"


async def test_jeko_webhook_paid(api, monkeypatch):
    import hashlib
    import hmac as hmac_mod
    import json as json_mod

    from app.core.jeko import build_reference

    client, _auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        await OrderRepository(session).create_dict(
            {
                "id": "pay2",
                "userId": "client1",
                "status": "pending",
                "paymentStatus": "unpaid",
                "total": 10000,
                "jekoPaymentRequestId": "12345678-1234-1234-1234-123456789abc",
            }
        )
        await session.commit()

    async def _fake_get_payment_request(request_id):
        return {
            "id": request_id,
            "status": "success",
            "reference": build_reference("pay2", 1),
            "transaction": {"id": "tx-webhook", "amount": {"amount": 1000000}},
        }

    monkeypatch.setattr("app.api.v1.endpoints.payments.get_payment_request", _fake_get_payment_request)
    monkeypatch.setenv("JEKO_WEBHOOK_SECRET", "test-secret")

    raw_body = json_mod.dumps(
        {
            "transactionType": "payment",
            "status": "success",
            "transactionDetails": {
                "id": "12345678-1234-1234-1234-123456789abc",
                "reference": build_reference("pay2", 1),
            },
        }
    )
    signature = hmac_mod.new(b"test-secret", raw_body.encode("utf-8"), hashlib.sha256).hexdigest()
    res = await client.post(
        "/api/jeko",
        content=raw_body,
        headers={
            "content-type": "application/json",
            "jeko-signature": signature,
            "jeko-event": "TRANSACTION_COMPLETED",
        },
    )
    assert res.status_code == 200, res.text
    assert res.json() == {"ok": True, "state": "paid"}
    async with factory() as session:
        order = await OrderRepository(session).get_dict("pay2")
    assert order is not None and order["paymentStatus"] == "paid"


async def test_community_recipe_flow(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "author1", "role": "client", "status": "active", "whitelisted": True})
    await _seed_user(factory, {"id": "fan1", "role": "client", "status": "active", "whitelisted": True})
    await _seed_user(factory, {"id": "staff", "role": "vendeur", "status": "active", "modules": ["moderation"]})

    auth_as("author1")
    res = await client.post(
        "/api/recipes",
        json={
            "titre": "Poulet braisé maison",
            "categorie": "plat",
            "ingredients": ["Poulet 500 g", "Oignon"],
            "etapes": ["Mariner le poulet.", "Griller 30 minutes."],
        },
    )
    assert res.status_code == 200, res.text
    recipe = res.json()
    assert recipe["status"] == "pending"  # auteur non certifié -> validation équipe

    auth_as("fan1")
    res = await client.get(f"/api/recipes/{recipe['id']}")
    assert res.status_code == 404

    auth_as("staff")
    res = await client.post(f"/api/recipes/{recipe['id']}/moderate", json={"approve": True})
    assert res.status_code == 200 and res.json()["status"] == "published", res.text

    auth_as("fan1")
    res = await client.post(f"/api/recipes/{recipe['id']}/like")
    assert res.status_code == 200 and res.json()["likesCount"] == 1, res.text
    res = await client.post(f"/api/recipes/{recipe['id']}/comments", json={"text": "Excellent !"})
    assert res.status_code == 200, res.text
    res = await client.get(f"/api/recipes/{recipe['id']}/comments")
    assert len(res.json()["items"]) == 1


async def test_recipes_require_login(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        await RecipeRepository(session).create_dict(
            {"id": "r1", "titre": "Kédjénou", "status": "published", "authorName": "Aya"}
        )
        await session.commit()

    # Sans jeton : aucune surcharge de current_user -> 401 AUTH sur toutes les lectures de recettes.
    app.dependency_overrides.pop(current_user, None)
    for path in ("/api/recipes", "/api/recipes/r1", "/api/recipes/r1/comments"):
        res = await client.get(path)
        assert res.status_code == 401, res.text
        assert res.json()["code"] == "AUTH"

    auth_as("client1")
    res = await client.get("/api/recipes")
    assert res.status_code == 200, res.text
    assert [r["id"] for r in res.json()["items"]] == ["r1"]
    res = await client.get("/api/recipes/r1")
    assert res.status_code == 200 and res.json()["titre"] == "Kédjénou"
    res = await client.get("/api/recipes/r1/comments")
    assert res.status_code == 200 and res.json() == {"items": []}


async def test_menu_plan_smoke(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    auth_as("client1")
    res = await client.post(
        "/api/menu",
        json={
            "people": 4,
            "children": 0,
            "days": 2,
            "budget": 30000,
            "meals": ["diner"],
            "diet": "all",
            "avoid": [],
            "styles": [],
            "spice": "moyen",
            "cookTime": "normal",
            "priority": "equilibre",
            "envie": "",
        },
    )
    assert res.status_code == 200, res.text
    out = res.json()
    assert len(out["slots"]) == 2
    assert out["estimatedTotal"] > 0
    assert out["slots"][0]["detail"]["lignes"]
    assert out["slots"][0]["groupe"]


async def test_menu_resolve_matches_product(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "author1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        from app.repositories.community import RecipeRepository

        await ProductRepository(session).create_dict({"id": "poulet1", "name": "Poulet", "price": 3000, "unit": "1 kg"})
        await RecipeRepository(session).create_dict(
            {
                "id": "rec1",
                "titre": "Poulet braisé",
                "categorie": "plat",
                "ingredients": ["Poulet 500 g"],
                "ingredientRefs": [""],
                "etapes": ["Griller."],
                "status": "published",
                "published": True,
                "authorId": "author1",
            },
            "rec1",
        )
        await session.commit()

    auth_as("author1")
    res = await client.post("/api/menu/resolve", json={"recipeId": "rec1"})
    assert res.status_code == 200, res.text
    lines = res.json()["lines"]
    assert lines[0]["productId"] == "poulet1"


async def test_me_provision_and_identity_first_set(api):
    client, auth_as, factory = api
    auth_as("newuser")
    res = await client.get("/api/me")
    assert res.status_code == 200, res.text
    assert res.json()["id"] == "newuser"
    assert res.json()["role"] == "client"

    res = await client.patch("/api/me", json={"displayName": "Awa", "phone": "+225 01 02 03 04 05"})
    assert res.status_code == 200, res.text
    assert res.json()["displayName"] == "Awa"

    # Le téléphone ne se change plus après la première saisie.
    res = await client.patch("/api/me", json={"phone": "+225 99 99 99 99 99"})
    assert res.status_code == 400, res.text


async def test_reads_catalog_orders_scope_and_settings(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        await ProductRepository(session).create_dict({"id": "p1", "name": "Riz", "price": 1000, "active": True})
        await OrderRepository(session).create_dict({"id": "o-mine", "userId": "client1", "status": "pending", "items": []})
        await OrderRepository(session).create_dict({"id": "o-other", "userId": "other", "status": "pending", "items": []})
        await SettingsRepository(session).save_data({"minOrder": 5000})
        await session.commit()

    auth_as("client1")
    res = await client.get("/api/catalog/products")
    assert res.status_code == 200 and any(p["id"] == "p1" for p in res.json()["items"])
    res = await client.get("/api/settings/app")
    assert res.status_code == 200 and res.json()["minOrder"] == 5000
    res = await client.get("/api/orders/mine")
    assert [o["id"] for o in res.json()["items"]] == ["o-mine"]
    res = await client.get("/api/orders/o-other")
    assert res.status_code == 404
    res = await client.get("/api/orders")
    assert res.status_code == 403


async def test_notifications_list_and_mark_read(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True})
    async with factory() as session:
        from app.repositories.live import NotificationRepository

        await NotificationRepository(session).create_dict(
            {"id": "n1", "audience": "users", "recipientIds": ["client1"], "type": "order", "title": "T", "desc": "D", "readBy": []},
            "n1",
        )
        await session.commit()

    auth_as("client1")
    res = await client.get("/api/notifications")
    assert res.status_code == 200 and any(n["id"] == "n1" for n in res.json()["items"])
    res = await client.post("/api/notifications/n1/read")
    assert res.status_code == 200, res.text
    assert res.json()["readBy"] == ["client1"]


async def test_tickets_flow(api):
    client, auth_as, factory = api
    await _seed_user(factory, {"id": "client1", "role": "client", "status": "active", "whitelisted": True, "displayName": "Awa"})
    await _seed_user(factory, {"id": "staff", "role": "vendeur", "status": "active", "modules": ["support"]})

    auth_as("client1")
    res = await client.post(
        "/api/tickets",
        json={"subject": "Commande en retard", "text": "Bonjour, où est ma commande ?", "trackingNumber": "SUP-TEST1234"},
    )
    assert res.status_code == 200, res.text
    ticket = res.json()
    assert ticket["status"] == "open" and ticket["trackingNumber"] == "SUP-TEST1234"

    res = await client.get(f"/api/tickets/{ticket['id']}/messages")
    assert res.status_code == 200 and len(res.json()["items"]) == 1

    auth_as("staff")
    res = await client.post(
        f"/api/tickets/{ticket['id']}/messages", json={"text": "Nous vérifions cela tout de suite."}
    )
    assert res.status_code == 200, res.text
    res = await client.get("/api/tickets")
    assert any(t["id"] == ticket["id"] and t["status"] == "answered" for t in res.json()["items"])
