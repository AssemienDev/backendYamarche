"""Portage de api/_lib/orderPlan.js."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.core.errors import AppError
from app.services.pricing.delivery_fee import delivery_fee_for
from app.services.pricing.delivery_zone import DELIVERY_ZONE_MESSAGE, in_delivery_zone
from app.services.pricing.packaging import PACKAGING_FEE
from app.services.pricing.prep_service import prep_quote, product_subject
from app.services.pricing.promos import (
    check_promo,
    promo_discount_for,
    promo_on_products,
)
from app.services.pricing.referral import (
    filleul_discount,
    max_points_usable,
    points_entry,
    referral_config,
)
from app.services.pricing.slots import build_slot_options, to_order_slot

MAX_LINES = 50
MAX_QTY = 99
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def is_visible(product) -> bool:
    if not product:
        return False
    if product.get("active") is False:
        return False
    status = product.get("status")
    return not (status and status != "approved")


def valid_sizes(product) -> list[dict[str, Any]]:
    sizes = product.get("sizes") if isinstance(product, dict) else None
    if not isinstance(sizes, list):
        return []
    out = []
    for s in sizes:
        if not s or not isinstance(s, dict):
            continue
        if not isinstance(s.get("id"), str) or not ID_RE.fullmatch(s["id"]):
            continue
        try:
            price = float(s.get("price"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if not (price > 0):
            continue
        out.append(s)
    return out


def stock_of(size) -> float | None:
    if not isinstance(size, dict):
        return None
    stock = size.get("stock")
    if stock is None or stock == "":
        return None
    try:
        n = float(stock)
    except (TypeError, ValueError):
        return None
    if n != n:  # NaN
        return None
    return n


def _bad(msg):
    raise AppError(400, msg, "INVALID")


def parse_body(body) -> dict[str, Any]:
    if not body or not isinstance(body, dict):
        _bad("Requête invalide.")
    if not isinstance(body.get("items"), list) or not body["items"]:
        _bad("Le panier est vide.")
    if len(body["items"]) > MAX_LINES:
        _bad("Panier trop volumineux.")

    lines_map: dict[str, dict[str, Any]] = {}
    for it in body["items"]:
        if not it or not isinstance(it, dict):
            _bad("Article invalide.")
        item_id = it.get("id")
        if not isinstance(item_id, str) or not ID_RE.fullmatch(item_id):
            _bad("Article invalide.")
        try:
            qty = int(it.get("qty"))
        except (TypeError, ValueError):
            _bad("Quantité invalide.")
        if not isinstance(qty, int) or qty < 1 or qty > MAX_QTY:
            _bad("Quantité invalide.")
        size_id = it.get("sizeId")
        if size_id is None:
            size_id = None
        else:
            size_id = str(size_id)
            if not ID_RE.fullmatch(size_id):
                _bad("Conditionnement invalide.")
        prep = it.get("prep") is True
        key = f"{item_id}__{size_id or ''}__{'prep' if prep else ''}"
        prev = lines_map.get(key)
        lines_map[key] = {
            "id": item_id,
            "sizeId": size_id,
            "prep": prep,
            "qty": (prev["qty"] if prev else 0) + qty,
        }
    lines = list(lines_map.values())
    for line in lines:
        if line["qty"] > MAX_QTY:
            _bad("Quantité invalide.")

    customer_name = body.get("customerName")
    customer_name = " ".join(customer_name.strip().split()) if isinstance(customer_name, str) else ""
    phone = body.get("phone")
    phone = phone.strip() if isinstance(phone, str) else ""
    if len(customer_name) < 2 or len(customer_name) > 80:
        _bad("Nom invalide.")
    if not re.fullmatch(r"[0-9+\s().-]{6,25}", phone) or len(re.sub(r"\D", "", phone)) < 8:
        _bad("Numéro de téléphone invalide.")

    position = body.get("position") or {}
    try:
        lat = float(position.get("lat"))  # type: ignore[arg-type]
        lng = float(position.get("lng"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        _bad("Position invalide.")
    if not (abs(lat) <= 90 and abs(lng) <= 180):
        _bad("Position invalide.")

    slot = body.get("slot")
    if not isinstance(slot, dict) or not isinstance(slot.get("date"), str) or not isinstance(slot.get("id"), str):
        _bad("Choisissez un créneau de livraison.")

    promo_code = body.get("promoCode")
    if promo_code is None or promo_code == "":
        promo_code = None
    else:
        promo_code = str(promo_code).strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{1,40}", promo_code):
            _bad("Code promo invalide.")

    request_id = body.get("requestId")
    if request_id is None:
        request_id = None
    else:
        request_id = str(request_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request_id):
            _bad("Requête invalide.")

    expected_total_raw = body.get("expectedTotal")
    try:
        expected_total = float(expected_total_raw) if expected_total_raw is not None and expected_total_raw != "" else None
    except (TypeError, ValueError):
        expected_total = None
    if expected_total is not None and expected_total != expected_total:  # NaN
        expected_total = None

    position_label = body.get("positionLabel")
    position_label = position_label.strip()[:120] if isinstance(position_label, str) else ""

    payment_method = body.get("paymentMethod")
    if payment_method is not None and not isinstance(payment_method, str):
        payment_method = None

    return {
        "lines": lines,
        "customerName": customer_name,
        "phone": phone,
        "position": {"lat": lat, "lng": lng},
        "positionLabel": position_label,
        "slot": {"date": slot["date"], "id": slot["id"]},
        "paymentMethod": payment_method,
        "promoCode": promo_code,
        "usePoints": body.get("usePoints") is True,
        "expectedTotal": expected_total,
        "requestId": request_id,
    }


def _resolve_payment_methods(settings):
    # Port de src/lib/paymentDefaults.js
    base = {"id": "online", "label": "Paiement en ligne", "kind": "mobile", "dot": "#E77E23", "enabled": True}
    saved = None
    methods = (settings or {}).get("paymentMethods")
    if isinstance(methods, list):
        for m in methods:
            if isinstance(m, dict) and m.get("id") == "online":
                saved = m
                break
    if saved is not None:
        base["enabled"] = saved.get("enabled") is not False
        if saved.get("fee") is not None and float(saved.get("fee", 0) or 0) > 0:
            base["fee"] = float(saved["fee"])
    return [base]


def plan_order(req, uid, user, products, settings, promo, order_id, now=None):
    if now is None:
        now = datetime.now()
    if not user or user.get("status") != "active":
        raise AppError(403, "Compte inactif ou suspendu.", "FORBIDDEN")
    settings = settings or {}

    if not in_delivery_zone(req["position"]):
        raise AppError(422, DELIVERY_ZONE_MESSAGE, "ZONE")

    items = []
    per_product: dict[str, dict[str, Any]] = {}
    wanted_by_size: dict[str, int] = {}
    for line in req["lines"]:
        k = f"{line['id']}__{line['sizeId'] if line['sizeId'] is not None else ''}"
        wanted_by_size[k] = wanted_by_size.get(k, 0) + line["qty"]

    for line in req["lines"]:
        product = products.get(line["id"]) if isinstance(products, dict) else None
        if not product or not is_visible(product):
            name = product.get("name") if isinstance(product, dict) else None
            raise AppError(409, f"Un article n'est plus disponible{': ' + name if name else ''}.", "UNAVAILABLE")

        sizes = valid_sizes(product)
        price = None
        label = None
        size_id = None
        size = None
        if sizes:
            size = next((s for s in sizes if s.get("id") == line["sizeId"]), None)
            if not size:
                raise AppError(409, f"Ce conditionnement n'est plus proposé : {product.get('name')}.", "UNAVAILABLE")
            price = float(size.get("price"))  # type: ignore[arg-type]
            label = size.get("label")
            size_id = size.get("id")
        else:
            if line["sizeId"] is not None:
                raise AppError(409, f"Ce conditionnement n'est plus proposé : {product.get('name')}.", "UNAVAILABLE")
            try:
                price = float(product.get("price"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                price = None
            label = product.get("unit")
            if not (price is not None and price > 0):
                raise AppError(409, f"Prix indisponible : {product.get('name')}.", "UNAVAILABLE")

        if product.get("outOfStock") is True:
            raise AppError(409, f"En rupture : {product.get('name')}.", "OUT_OF_STOCK")

        stock = stock_of(size) if size is not None else None
        what = f"{product.get('name')}" + (f" ({label})" if label else "")
        wanted = wanted_by_size.get(f"{line['id']}__{line['sizeId'] if line['sizeId'] is not None else ''}", line["qty"])
        if stock is not None and wanted > stock:
            if stock <= 0:
                raise AppError(409, f"Épuisé : {what}.", "OUT_OF_STOCK")
            raise AppError(409, f"Stock insuffisant pour {what} : {int(stock)} restant{'s' if stock > 1 else ''}.", "OUT_OF_STOCK")

        prep_unit_fee = 0
        prep_unit_kg = None
        if line.get("prep"):
            quote = prep_quote(product_subject(product, size), settings)
            if not quote.get("available"):
                raise AppError(409, f"Le nettoyage et découpage n'est pas proposé pour {what}.", "PREP_UNAVAILABLE")
            prep_unit_fee = quote["unitFee"]
            prep_unit_kg = quote["unitKg"]

        item = {
            "id": product.get("id"),
            "name": product.get("name"),
            "price": price,
            "unit": label,
            "sizeId": size_id,
            "sizeLabel": label if size_id else None,
            "category": product.get("category"),
            "cloudinaryId": product.get("cloudinaryId"),
            "imageUrl": product.get("imageUrl"),
            "supplierId": product.get("supplierId"),
            "originCity": product.get("originCity"),
            "qty": line["qty"],
            "stockTracked": stock is not None,
        }
        if line.get("prep"):
            item["prep"] = True
            item["prepFee"] = prep_unit_fee
            item["prepUnitKg"] = prep_unit_kg
        items.append(item)

        agg = per_product.get(product.get("id")) or {"product": product, "qty": 0, "dec": {}}
        agg["qty"] += line["qty"]
        if stock is not None:
            sid = size.get("id")  # type: ignore[union-attr]
            agg["dec"][sid] = agg["dec"].get(sid, 0) + line["qty"]
        per_product[product.get("id")] = agg

    product_writes = []
    for agg in per_product.values():
        product = agg["product"]
        dec = agg["dec"]
        if dec:
            new_sizes = []
            for s in (product.get("sizes") or []):
                d = dec.get(s.get("id")) if isinstance(s, dict) else None
                if d:
                    new_sizes.append({**s, "stock": stock_of(s) - d})
                else:
                    new_sizes.append(s)
            product_writes.append({"id": product.get("id"), "salesInc": agg["qty"], "sizes": new_sizes})
        else:
            product_writes.append({"id": product.get("id"), "salesInc": agg["qty"], "sizes": None})

    subtotal = sum(i["price"] * i["qty"] for i in items)
    prep_fee = sum((i.get("prepFee", 0) * i["qty"]) if i.get("prep") else 0 for i in items)

    min_order = (settings or {}).get("minOrder", 5000)
    if subtotal < min_order:
        raise AppError(400, f"Minimum de commande : {min_order:,} FCFA de produits.".replace(",", " "), "MIN_ORDER")

    slot_day = None
    slot_options = build_slot_options(
        slots=(settings or {}).get("deliverySlots"),
        days=(settings or {}).get("slotDays"),
        lead_minutes=(settings or {}).get("slotLeadMinutes"),
        min_days_ahead=(settings or {}).get("slotMinDays"),
        now=now,
    )
    for d in slot_options:
        if d["date"] == req["slot"]["date"]:
            slot_day = d
            break
    slot = None
    if slot_day:
        for s in slot_day["slots"]:
            if s["id"] == req["slot"]["id"]:
                slot = s
                break
    if not slot:
        raise AppError(400, "Choisissez un créneau de livraison.", "SLOT")
    if not slot.get("available"):
        raise AppError(409, "Ce créneau n'est plus disponible, choisissez-en un autre.", "SLOT")

    rcfg = referral_config(settings)
    referral_discount = filleul_discount({"referredBy": user.get("referredBy"), "referralDiscountUsed": user.get("referralDiscountUsed")}, subtotal, rcfg["filleulDiscountPercent"])

    delivery_fee = delivery_fee_for(items, settings)
    packaging_fee = PACKAGING_FEE

    promo_discount = 0
    if req.get("promoCode"):
        promo_doc = promo
        if promo_doc is not None and promo_doc.get("expiresAt") is not None:
            # support toMillis or datetime
            val = promo_doc["expiresAt"]
            if hasattr(val, "toMillis"):
                promo_doc = {**promo_doc, "expiresAt": {"toMillis": val.toMillis}}
            elif isinstance(val, datetime):
                promo_doc = {**promo_doc, "expiresAt": {"toMillis": lambda v=val: int(v.timestamp() * 1000)}}
        refusal = check_promo(promo_doc, uid=uid, now=int(now.timestamp() * 1000) if isinstance(now, datetime) else now)
        if refusal:
            raise AppError(409, refusal, "PROMO")
        promo_discount = promo_discount_for(promo, subtotal=subtotal, delivery_fee=delivery_fee, packaging_fee=packaging_fee, referral_discount=referral_discount)
        if promo_discount <= 0 and promo.get("applyToProducts") is False:
            raise AppError(409, "Ce code ne réduit rien sur cette commande (les frais concernés sont à 0 FCFA).", "PROMO")

    points = float(user.get("points") or 0)
    points_used = 0
    if req.get("usePoints"):
        other_discount = referral_discount + promo_on_products(promo_discount, subtotal=subtotal, referral_discount=referral_discount, promo=promo)
        points_used = max_points_usable(points=points, subtotal=subtotal, other_discount=other_discount, point_value=rcfg["pointValue"])
    points_discount = points_used * rcfg["pointValue"]

    discount = referral_discount + promo_discount + points_discount

    methods = _resolve_payment_methods(settings)
    method = None
    for m in methods:
        if m.get("id") == req.get("paymentMethod"):
            method = m
            break
    if not method or method.get("enabled") is False:
        raise AppError(400, "Moyen de paiement indisponible.", "PAYMENT")
    payment_fee = float(method.get("fee") or 0)
    total = max(0, subtotal + delivery_fee + packaging_fee + prep_fee - discount) + payment_fee

    if req.get("expectedTotal") is not None:
        try:
            expected = float(req["expectedTotal"])
        except (TypeError, ValueError):
            expected = None
        if expected is not None and expected != total:
            raise AppError(409, "Le total a changé (prix, stock ou réduction). Vérifiez votre panier.", "TOTAL_CHANGED")

    order = {
        "userId": uid,
        "customerName": req["customerName"],
        "phone": req["phone"],
        "position": req["position"],
        "positionLabel": req.get("positionLabel", ""),
        "deliverySlot": to_order_slot(req["slot"]["date"], slot),
        "paymentMethod": method.get("id"),
        "paymentStatus": "unpaid",
        "items": items,
        "subtotal": subtotal,
        "deliveryFee": delivery_fee,
        "packagingFee": packaging_fee,
        "prepFee": prep_fee,
        "discount": discount,
        "paymentFee": payment_fee,
        "promoCode": req.get("promoCode"),
        "promoDiscount": promo_discount,
        "referralDiscount": referral_discount,
        "pointsUsed": points_used,
        "pointsDiscount": points_discount,
        "total": total,
        "status": "pending",
        "statusHistory": [{"status": "pending", "at": int(now.timestamp() * 1000) if isinstance(now, datetime) else int(now)}],
        "stockReserved": True,
    }

    return {
        "order": order,
        "productWrites": product_writes,
        "useReferral": referral_discount > 0,
        "pointsEntry": points_entry(type_="redeem", points=-points_used, label=f"Commande #{str(order_id)[:8].upper()}", order_id=order_id) if points_used > 0 else None,
        "usePromo": bool(req.get("promoCode") and promo),
    }