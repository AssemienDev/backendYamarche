from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import ArrayUnion, DeleteField, Increment, ServerTimestamp
from app.core.security import current_user
from app.main import app
from fastapi.testclient import TestClient


def _resolve(value):
    if isinstance(value, Increment):
        return value.value
    if isinstance(value, ArrayUnion):
        return value.values
    if isinstance(value, DeleteField):
        return None
    if isinstance(value, ServerTimestamp):
        return datetime.now(UTC)
    return value


class FakeTx:
    def __init__(self, db: FakeDB) -> None:
        self.db = db
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    async def get(self, path: str):
        return self.db.docs.get(path)

    def create(self, path: str, data: dict[str, Any]) -> None:
        self.writes.append(("create", path, {k: _resolve(v) for k, v in data.items()}))

    def update(self, path: str, data: dict[str, Any]) -> None:
        self.writes.append(("update", path, {k: _resolve(v) for k, v in data.items()}))


class FakeDB:
    def __init__(self, docs: dict[str, dict[str, Any]] | None = None) -> None:
        self.docs: dict[str, dict[str, Any]] = dict(docs or {})

    async def get_document(self, path: str):
        return self.docs.get(path)

    async def query_where_equals(self, collection: str, field: str, value: Any, limit: int = 50):
        return [dict(d) for d in self.docs.values() if d.get(field) == value][:limit]

    async def query_in(self, collection: str, field: str, values: list[Any], limit: int = 500):
        return [dict(d) for d in self.docs.values() if d.get(field) in values][:limit]

    async def delete_document(self, path: str) -> None:
        self.docs.pop(path, None)

    async def run_transaction(self, work, attempts: int = 5):
        tx = FakeTx(self)
        result = work(tx)
        if hasattr(result, "__await__"):
            result = await result
        for kind, path, data in tx.writes:
            if kind == "create":
                self.docs[path] = dict(data)
            else:
                self.docs.setdefault(path, {}).update(data)
        return result


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    users = {
        "client": {"id": "client", "role": "client", "status": "active", "whitelisted": True},
        "staff": {"id": "staff", "role": "vendeur", "status": "active", "modules": ["retours", "clients"]},
        "owner": {"id": "owner", "role": "admin", "status": "active", "isOwner": True},
        "courier": {"id": "courier", "role": "vendeur", "status": "active", "modules": ["mes_livraisons"], "courierId": "c1"},
    }
    monkeypatch.setattr("app.api.v1.endpoints.returns.get_firestore", lambda which="core": _async_value(db))
    monkeypatch.setattr("app.api.v1.endpoints.users.get_firestore", lambda which="core": _async_value(db))
    monkeypatch.setattr("app.api.v1.endpoints.returns.get_user_doc", lambda uid: _async_value(users.get(uid)))
    monkeypatch.setattr("app.api.v1.endpoints.users.get_user_doc", lambda uid: _async_value(users.get(uid)))

    async def _noop(**kwargs):
        return "nid"

    monkeypatch.setattr("app.api.v1.endpoints.returns.create_notification", _noop)
    monkeypatch.setattr("app.api.v1.endpoints.users.create_notification", _noop)

    def auth_as(uid: str):
        app.dependency_overrides[current_user] = lambda: AuthUser(uid=uid)

    yield TestClient(app), db, auth_as
    app.dependency_overrides.clear()


async def _async_value(value):
    return value


def _delivered_order() -> dict[str, Any]:
    return {
        "id": "order1",
        "userId": "client",
        "status": "delivered",
        "paymentStatus": "paid",
        "total": 10000,
        "discount": 0,
        "deliveryFee": 1000,
        "deliveredAt": datetime.now(UTC) - timedelta(hours=1),
        "items": [{"name": "Poulet", "qty": 2, "price": 5000}],
        "statusHistory": [],
    }


def test_request_return_creates_doc(api):
    client, db, auth_as = api
    db.docs["orders/order1"] = _delivered_order()
    auth_as("client")

    res = client.post(
        "/api/returns",
        json={"orderId": "order1", "picked": [2], "reason": "Produit abîmé", "details": "abc"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == 10000
    ret = db.docs["returns/order1"]
    assert ret["status"] == "requested"
    assert ret["userId"] == "client"
    assert ret["pickupFee"] == 1000


def test_request_return_rejects_pending_order(api):
    client, db, auth_as = api
    order = _delivered_order()
    order["status"] = "pending"
    db.docs["orders/order1"] = order
    auth_as("client")
    res = client.post(
        "/api/returns",
        json={"orderId": "order1", "picked": [1], "reason": "Produit abîmé"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 400
    assert res.json()["code"] == "INVALID"


def test_review_then_respond_then_refund(api):
    client, db, auth_as = api
    order = _delivered_order()
    db.docs["orders/order1"] = order
    db.docs["returns/order1"] = {
        "id": "order1",
        "orderId": "order1",
        "userId": "client",
        "customerName": "Client",
        "orderTotal": 10000,
        "amount": 10000,
        "pickupFee": 1000,
        "status": "requested",
    }

    auth_as("staff")
    res = client.patch(
        "/api/returns/order1",
        json={"action": "review", "approve": True, "amount": 10000},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert db.docs["returns/order1"]["status"] == "offered"

    auth_as("client")
    res = client.patch(
        "/api/returns/order1",
        json={"action": "respond", "accept": True},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert db.docs["returns/order1"]["status"] == "approved"
    assert db.docs["returns/order1"]["pickupFeeCharged"] == 1000

    auth_as("staff")
    res = client.patch(
        "/api/returns/order1",
        json={"action": "received"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert db.docs["returns/order1"]["status"] == "received"

    res = client.patch(
        "/api/returns/order1",
        json={"action": "refund", "method": "orange", "ref": "R1"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["amount"] == 9000
    assert db.docs["returns/order1"]["status"] == "refunded"
    assert db.docs["orders/order1"]["refundAmount"] == 9000
    assert db.docs["orders/order1"]["paymentStatus"] == "refunded"


def test_users_whitelist_and_owner_guard(api):
    client, db, auth_as = api
    db.docs["users/target"] = {"id": "target", "role": "client", "status": "active"}

    auth_as("staff")
    res = client.patch(
        "/api/users/target",
        json={"action": "whitelist", "whitelisted": True},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert db.docs["users/target"]["whitelisted"] is True

    auth_as("staff")
    res = client.patch(
        "/api/users/target",
        json={"action": "role", "role": "vendeur"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 403

    auth_as("owner")
    res = client.patch(
        "/api/users/target",
        json={"action": "role", "role": "vendeur"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert db.docs["users/target"]["role"] == "vendeur"
    assert db.docs["users/target"]["modules"] == []


def test_referral_reward(api):
    client, db, auth_as = api
    db.docs["orders/done"] = {
        "id": "done", "userId": "client", "status": "delivered", "paymentStatus": "paid",
    }
    db.docs["users/client"] = {"id": "client", "referredBy": "referrer", "displayName": "Filleul"}
    db.docs["users/referrer"] = {"id": "referrer", "points": 0, "pointsHistory": []}
    auth_as("courier")

    res = client.post(
        "/api/users/referral-reward",
        json={"orderId": "done"},
        headers={"Authorization": "Bearer x"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["points"] == 50
    assert db.docs["users/referrer"]["points"] == 50
    assert db.docs["users/client"]["referralRewarded"] is True
