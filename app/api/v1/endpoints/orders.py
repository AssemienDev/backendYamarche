"""Création et annulation de commandes (PostgreSQL/Neon).

La logique métier (prix, stock, promos, parrainage) reste dans les services purs
`order_plan` / `order_cancel` ; toutes les lectures/écritures passent par les
repositories dans la session de la requête, commitée une seule fois.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user
from app.repositories.catalog import ProductRepository, PromoCodeRepository
from app.repositories.commerce import OrderRepository, SettingsRepository
from app.repositories.users import UserRepository
from app.services.order_cancel import CLIENT_CANCELLABLE, plan_cancellation
from app.services.order_plan import parse_body, plan_order
from app.services.order_push import push_order_status_safe

router = APIRouter()
_limiter = RateLimiter()

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _duplicate_payload(order_id: str, order: dict[str, Any]) -> dict[str, Any]:
    return {
        "orderId": order_id,
        "total": order.get("total"),
        "subtotal": order.get("subtotal"),
        "deliveryFee": order.get("deliveryFee"),
        "packagingFee": order.get("packagingFee"),
        "prepFee": order.get("prepFee", 0),
        "discount": order.get("discount"),
        "duplicate": True,
    }


@router.post("/order")
async def create_order(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"order:{user.uid}", 10, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    req = parse_body(body)

    orders = OrderRepository(session)
    users = UserRepository(session)
    products = ProductRepository(session)
    promos = PromoCodeRepository(session)
    settings = await SettingsRepository(session).get_data("app")

    order_id_raw = req["requestId"]
    if not order_id_raw:
        order_id = secrets.token_hex(10)
    else:
        order_id = hashlib.sha256(f"{user.uid}:{order_id_raw}".encode()).hexdigest()[:20]

    existing = await orders.get_dict(order_id)
    if existing is not None:
        if existing.get("userId") != user.uid:
            raise AppError(409, "Requête invalide.", "DUPLICATE")
        return _duplicate_payload(order_id, existing)

    user_doc = await users.get_dict(user.uid)
    if not user_doc or user_doc.get("status") != "active":
        raise AppError(403, "Compte inactif ou suspendu.", "FORBIDDEN")

    if user_doc.get("role") not in ("vendeur", "admin") and user_doc.get("whitelisted") is not True:
        raise AppError(403, "Yâmarché n'est pas encore ouvert à votre compte : vous êtes sur la liste d'attente.", "WAITLIST")

    products_map: dict[str, dict[str, Any]] = {}
    for line in req["lines"]:
        pid = line["id"]
        if pid not in products_map:
            product = await products.get_dict(pid)
            if product is not None:
                products_map[pid] = product

    promo = None
    if req.get("promoCode"):
        promo = await promos.get_dict(req["promoCode"])

    account_name = (user_doc.get("legalName") or "").strip() if isinstance(user_doc.get("legalName"), str) else ""
    account_phone = (user_doc.get("phone") or "").strip() if isinstance(user_doc.get("phone"), str) else ""
    effective_req = dict(req)
    effective_req["customerName"] = account_name or req["customerName"]
    effective_req["phone"] = account_phone or req["phone"]

    plan = plan_order(
        req=effective_req,
        uid=user.uid,
        user=user_doc,
        products=products_map,
        settings=settings,
        promo=promo,
        order_id=order_id,
        now=datetime.now(),
    )

    order = plan["order"]
    order["createdAt"] = datetime.now(UTC)

    try:
        if await orders.get(order_id) is not None:
            raise AppError(409, "Commande déjà enregistrée.", "DUPLICATE")
        await orders.create_dict(order, order_id)
        for w in plan["productWrites"]:
            product_obj = await products.get(w["id"])
            if product_obj is None:
                continue
            if w.get("sizes") is not None:
                product_obj.sizes = w["sizes"]
            product_obj.sales_count = int(product_obj.sales_count or 0) + int(w["salesInc"])
        user_obj = await users.get(user.uid)
        if user_obj is not None:
            if not account_phone:
                user_obj.phone = req["phone"]
            if not account_name:
                user_obj.legal_name = req["customerName"]
            if plan["useReferral"]:
                user_obj.referral_discount_used = True
            if plan["pointsEntry"] is not None:
                user_obj.points = int(user_obj.points or 0) + int(plan["pointsEntry"]["points"])
                user_obj.points_history = [*(user_obj.points_history or []), plan["pointsEntry"]]
        if plan["usePromo"] and req.get("promoCode"):
            promo_obj = await promos.get(req["promoCode"])
            if promo_obj is not None:
                promo_obj.uses_count = int(promo_obj.uses_count or 0) + 1
                used_by = list(promo_obj.used_by or [])
                if user.uid not in used_by:
                    used_by.append(user.uid)
                promo_obj.used_by = used_by
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(409, "Commande déjà enregistrée.", "DUPLICATE") from exc

    await push_order_status_safe({"orderId": order_id, "status": "pending", "userId": user.uid}, 4000)

    return {
        "orderId": order_id,
        "total": order["total"],
        "subtotal": order["subtotal"],
        "deliveryFee": order["deliveryFee"],
        "packagingFee": order["packagingFee"],
        "prepFee": order["prepFee"],
        "discount": order["discount"],
    }


@router.post("/order-cancel")
async def cancel_order(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"order-cancel:{user.uid}", 10, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")

    orders = OrderRepository(session)
    products = ProductRepository(session)
    promos = PromoCodeRepository(session)
    users = UserRepository(session)

    order = await orders.get_dict(order_id)
    if not order or order.get("userId") != user.uid:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("status") == "cancelled":
        return {"orderId": order_id, "refundDue": order.get("paymentStatus") == "refunded", "total": order.get("total"), "duplicate": True}
    if order.get("status") not in CLIENT_CANCELLABLE:
        raise AppError(409, "Cette commande est déjà confirmée : elle ne peut plus être annulée.", "BAD_STATE")

    products_map: dict[str, dict[str, Any]] = {}
    for item in order.get("items") or []:
        pid = item.get("id")
        if pid and pid not in products_map:
            product = await products.get_dict(pid)
            if product:
                products_map[pid] = product

    promo = None
    if order.get("promoCode") and not order.get("promoRestored"):
        promo = await promos.get_dict(order["promoCode"])

    plan = plan_cancellation(order={"id": order_id, **order}, uid=user.uid, products=products_map, promo=promo)

    now = int(datetime.now(UTC).timestamp() * 1000)
    patch = dict(plan["orderPatch"])
    patch.pop("statusHistory", None)  # append géré ci-dessous (ArrayUnion historique)
    patch["cancelledAt"] = now
    patch["statusUpdatedAt"] = datetime.now(UTC)
    patch["statusUpdatedBy"] = user.uid
    history = list(order.get("statusHistory") or [])
    for entry in plan["orderPatch"].get("statusHistory", []):
        if entry not in history:
            history.append(entry)
    patch["statusHistory"] = history
    await orders.update_dict(order_id, patch)

    for pw in plan["productPatches"]:
        if await products.get(pw["id"]) is not None:
            await products.update_dict(pw["id"], pw["patch"])
    for pid, qty in plan["sales"].items():
        if qty > 0 and pid in products_map:
            await products.adjust_sales_count(pid, -int(qty))

    if plan["promoPatch"] is not None and order.get("promoCode"):
        promo_obj = await promos.get(order["promoCode"])
        if promo_obj is not None:
            promo_obj.uses_count = plan["promoPatch"]["usesCount"]
            promo_obj.used_by = [u for u in (promo_obj.used_by or []) if u != user.uid]

    if plan["userPatch"].get("points") is not None:
        entry = plan["historyEntry"]
        user_obj = await users.get(user.uid)
        if user_obj is not None:
            user_obj.points = int(user_obj.points or 0) + int(plan["userPatch"]["points"])
            if entry:
                user_obj.points_history = [*(user_obj.points_history or []), entry]
    if plan["resetReferral"]:
        user_obj = await users.get(user.uid)
        if user_obj is not None:
            user_obj.referral_discount_used = False

    await session.commit()
    await push_order_status_safe({"orderId": order_id, "status": "cancelled", "userId": user.uid}, 4000)
    return {"orderId": order_id, "refundDue": plan["paid"], "total": order.get("total")}
