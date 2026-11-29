from __future__ import annotations

from datetime import datetime

import pytest
from app.core.errors import AppError
from app.services.order_plan import parse_body, plan_order

NOW = datetime(2026, 10, 17, 6, 0, 0)
SLOT = {"date": "2026-10-19", "id": "10:00-12:00"}
SETTINGS = {"minOrder": 5000, "deliveryFee": 500, "paymentMethods": [{"id": "online", "fee": 200}], "deliverySlots": ["10:00-12:00"], "slotDays": 3, "slotLeadMinutes": 60, "slotMinDays": 2}
USER = {"status": "active", "points": 100, "referredBy": None}

RIZ = {
    "id": "riz1",
    "name": "Riz",
    "category": "Céréales",
    "price": 1000,
    "unit": "1 kg",
    "sizes": [
        {"id": "a", "label": "1 kg", "price": 1000, "badge": None, "stock": 10},
        {"id": "b", "label": "5 kg", "price": 4500, "badge": "economique", "stock": 3},
        {"id": "c", "label": "Carton 10 kg", "price": 8500, "badge": "meilleur_prix", "stock": 0},
        {"id": "d", "label": "25 kg", "price": 20000, "badge": None},
    ],
}
SIMPLE = {"id": "sel1", "name": "Sel", "price": 600, "unit": "sachet"}


def _catalog(*products):
    return {p["id"]: p for p in products}


def _base(items, extra=None):
    body = {
        "items": items,
        "customerName": "Awa Koné",
        "phone": "+225 01 02 03 04 05",
        "position": {"lat": 5.36, "lng": -4.0},
        "slot": SLOT,
        "paymentMethod": "online",
    }
    if extra:
        body.update(extra)
    return body


def _plan(body, products=None, settings=None, user=None, promo=None):
    req = parse_body(body)
    return plan_order(
        req=req,
        uid="u1",
        user=user or USER,
        products=products or _catalog(RIZ, SIMPLE),
        settings=settings or SETTINGS,
        promo=promo,
        order_id="ord12345",
        now=NOW,
    )


def test_parse_body_basic():
    req = parse_body(_base([{"id": "riz1", "sizeId": "b", "qty": 2}]))
    assert req["customerName"] == "Awa Koné"
    assert req["lines"][0]["qty"] == 2


def test_plan_order_subtotal_and_total():
    p = _plan(_base([{"id": "riz1", "sizeId": "b", "qty": 2}], {"expectedTotal": 9000 + 1500 + 300 + 200}))
    assert p["order"]["items"][0]["price"] == 4500
    assert p["order"]["subtotal"] == 9000
    assert p["order"]["total"] == 11000
    assert p["order"]["deliveryFee"] == 1500
    assert p["order"]["packagingFee"] == 300


def test_plan_order_stock_decrement():
    p = _plan(_base([{"id": "riz1", "sizeId": "b", "qty": 2}], {"expectedTotal": 9000 + 1500 + 300 + 200}))
    w = p["productWrites"][0]
    assert w["salesInc"] == 2
    stocks = [s.get("stock") for s in w["sizes"]]
    assert stocks == [10, 1, 0, None]


def test_out_of_stock():
    with pytest.raises(AppError) as exc:
        _plan(_base([{"id": "riz1", "sizeId": "b", "qty": 4}]))
    assert exc.value.code == "OUT_OF_STOCK"


def test_unavailable_size():
    with pytest.raises(AppError) as exc:
        _plan(_base([{"id": "riz1", "sizeId": "zzz", "qty": 1}]))
    assert exc.value.code == "UNAVAILABLE"


def test_min_order():
    with pytest.raises(AppError) as exc:
        _plan(_base([{"id": "sel1", "qty": 2}]))
    assert exc.value.code == "MIN_ORDER"


def test_total_changed():
    with pytest.raises(AppError) as exc:
        _plan(_base([{"id": "sel1", "qty": 9}], {"expectedTotal": 1}))
    assert exc.value.code == "TOTAL_CHANGED"


def test_simple_product_no_size():
    p = _plan(_base([{"id": "sel1", "qty": 9}]))
    assert p["order"]["subtotal"] == 5400
    assert p["order"]["items"][0]["sizeId"] is None
    assert p["productWrites"][0]["sizes"] is None


def test_slot_min_days():
    p = _plan(_base([{"id": "sel1", "qty": 9}], {"slot": {"date": "2026-10-17", "id": "18:00-20:00"}}), settings={**SETTINGS, "deliverySlots": None, "slotMinDays": 0})
    assert p["order"]["deliverySlot"]["date"] == "2026-10-17"