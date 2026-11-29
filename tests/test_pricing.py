from __future__ import annotations

from app.services.pricing.delivery_fee import (
    DEFAULT_DELIVERY_TIERS,
    cart_weight_kg,
    delivery_fee_for,
    parse_weight_kg,
    resolve_tiers,
)
from app.services.pricing.delivery_zone import in_delivery_zone
from app.services.pricing.packaging import PACKAGING_FEE
from app.services.pricing.phone import format_phone, phone_error
from app.services.pricing.prep_service import (
    cart_prep_fee,
    is_prep_eligible,
    line_prep_fee,
    prep_enabled,
    prep_quote,
    product_subject,
)
from app.services.pricing.promos import (
    check_promo,
    promo_discount_for,
    promo_on_products,
    promo_on_products_enabled,
)
from app.services.pricing.referral import (
    filleul_discount,
    max_points_usable,
    referral_config,
)
from app.services.pricing.slots import build_slot_options, iso_date
from app.services.pricing.stock_restore import product_restore_patch, restore_map


def test_packaging_fee():
    assert PACKAGING_FEE == 300


def test_phone_error():
    assert phone_error("0701020304") == ""
    assert phone_error("") != ""
    assert phone_error("123") != ""


def test_format_phone():
    assert format_phone("0701020304") == "07 01 02 03 04"


def test_delivery_zone():
    assert in_delivery_zone({"lat": 5.36, "lng": -4.0}) is True
    assert in_delivery_zone({"lat": 0.0, "lng": 0.0}) is False


def test_parse_weight_kg():
    assert parse_weight_kg("5 kg") == 5.0
    assert parse_weight_kg("500 g") == 0.5
    assert parse_weight_kg("1 L") == 1.0
    assert parse_weight_kg("sachet") is None


def test_cart_weight_kg():
    lines = [{"qty": 2, "sizeLabel": "1 kg"}, {"qty": 1, "sizeLabel": "500 g"}]
    assert cart_weight_kg(lines) == 2.5


def test_resolve_tiers_default():
    tiers = resolve_tiers({})
    assert tiers == DEFAULT_DELIVERY_TIERS


def test_delivery_fee_for():
    lines = [{"qty": 1, "sizeLabel": "1 kg"}]
    fee = delivery_fee_for(lines, {})
    assert fee in (1500, 2000, 2500, 3000)


def test_prep_eligible():
    product = {"category": "Poissons", "prepService": None}
    assert is_prep_eligible(product) is True
    product2 = {"category": "Légumes", "prepService": False}
    assert is_prep_eligible(product2) is False


def test_prep_enabled():
    assert prep_enabled({"prepService": {"enabled": True}}) is True
    assert prep_enabled({}) is False


def test_prep_quote():
    settings = {"prepService": {"enabled": True}}
    product = {"category": "Poissons", "prepService": None, "weightKg": 1.5}
    subject = product_subject(product)
    q = prep_quote(subject, settings)
    assert q["available"] is True
    assert q["unitFee"] == round(1.5 * 50)


def test_line_prep_fee():
    settings = {"prepService": {"enabled": True}}
    line = {"prep": True, "qty": 2, "category": "Poissons", "weightKg": 1.0, "sizeId": None, "sizeLabel": None, "unit": "1 kg"}
    fee = line_prep_fee(line, settings)
    assert fee == 2 * 50


def test_cart_prep_fee():
    settings = {"prepService": {"enabled": True}}
    lines = [{"prep": True, "qty": 1, "category": "Poissons", "weightKg": 1.0, "sizeId": None, "sizeLabel": None, "unit": "1 kg"}]
    assert cart_prep_fee(lines, settings) == 50


def test_promo_on_products_enabled():
    assert promo_on_products_enabled({"applyToProducts": False}) is False
    assert promo_on_products_enabled({}) is True


def test_promo_discount_for():
    promo = {"type": "percent", "value": 10, "applyToProducts": True}
    d = promo_discount_for(promo, subtotal=10000, delivery_fee=1500)
    assert d == 1000


def test_promo_on_products():
    assert promo_on_products(1000, subtotal=10000, promo={"applyToProducts": True}) == 1000
    assert promo_on_products(1000, subtotal=10000, promo={"applyToProducts": False}) == 0


def test_check_promo_expired():

    promo = {"active": True, "expiresAt": 0, "type": "percent", "value": 10, "applyToProducts": True}
    assert check_promo(promo, uid="u1", now=1000) == "Ce code a expiré"


def test_check_promo_ok():
    promo = {"active": True, "type": "percent", "value": 10, "applyToProducts": True}
    assert check_promo(promo, uid="u1") is None


def test_referral_config():
    cfg = referral_config({"referral": {"pointValue": 20}})
    assert cfg["pointValue"] == 20
    assert cfg["pointsPerReferral"] == 50


def test_max_points_usable():
    assert max_points_usable(points=100, subtotal=5000, point_value=10) == 100
    assert max_points_usable(points=100, subtotal=50, point_value=10) == 5


def test_filleul_discount():
    user = {"referredBy": "parrain", "referralDiscountUsed": False}
    assert filleul_discount(user, 10000, 10) == 1000
    user2 = {"referredBy": "parrain", "referralDiscountUsed": True}
    assert filleul_discount(user2, 10000, 10) == 0


def test_restore_map():
    items = [{"id": "p1", "sizeId": "s1", "qty": 2, "stockTracked": True}]
    back = restore_map(items)
    assert back["p1"]["s1"] == 2


def test_product_restore_patch():
    data = {"sizes": [{"id": "s1", "stock": 5}]}
    restores = {"s1": 2}
    patch = product_restore_patch(data, restores)
    assert patch["sizes"][0]["stock"] == 7


def test_build_slot_options():
    opts = build_slot_options(days=2, min_days_ahead=0)
    assert len(opts) == 2
    assert opts[0]["date"] == iso_date(__import__("datetime").datetime.now().date() if False else __import__("datetime").datetime.now())


def test_iso_date():
    from datetime import date

    assert iso_date(date(2026, 1, 2)) == "2026-01-02"