from __future__ import annotations

from types import SimpleNamespace

from app.core.security import (
    client_ip,
    has_module_access,
    is_courier_user,
)


def test_has_module_access_owner():
    doc = {"status": "active", "role": "vendeur", "isOwner": True}
    assert has_module_access(doc, ["commandes"]) is True


def test_has_module_access_legacy_full():
    doc = {"status": "active", "role": "vendeur"}
    assert has_module_access(doc, ["commandes"]) is True


def test_has_module_access_delegated():
    doc = {"status": "active", "role": "vendeur", "modules": ["blog"]}
    assert has_module_access(doc, ["blog"]) is True
    assert has_module_access(doc, ["commandes"]) is False


def test_has_module_access_courier():
    doc = {"status": "active", "role": "vendeur", "modules": ["mes_livraisons"], "courierId": "c1"}
    assert has_module_access(doc, ["commandes"]) is False


def test_has_module_access_inactive():
    doc = {"status": "suspended", "role": "vendeur", "isOwner": True}
    assert has_module_access(doc, ["commandes"]) is False


def test_is_courier_user():
    doc = {"status": "active", "role": "vendeur", "modules": ["mes_livraisons"], "courierId": "c1"}
    assert is_courier_user(doc) is True

    doc2 = {"status": "active", "role": "vendeur", "modules": ["mes_livraisons"], "courierId": "c1", "isOwner": True}
    assert is_courier_user(doc2) is False

    doc3 = {"status": "active", "role": "vendeur", "isOwner": True, "modules": ["mes_livraisons"], "courierId": "c1"}
    assert is_courier_user(doc3) is False


def test_client_ip_forwarded():
    req = SimpleNamespace(headers={"x-forwarded-for": "1.2.3.4, 5.6.7.8"}, client=None)
    assert client_ip(req) == "1.2.3.4"


def test_client_ip_real_ip():
    req = SimpleNamespace(headers={"x-real-ip": "9.9.9.9"}, client=None)
    assert client_ip(req) == "9.9.9.9"


def test_client_ip_fallback():
    class Client:
        host = "127.0.0.1"

    req = SimpleNamespace(headers={}, client=Client())
    assert client_ip(req) == "127.0.0.1"