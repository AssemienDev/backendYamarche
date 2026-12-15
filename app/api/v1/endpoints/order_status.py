"""Transitions de statut, encaissement et remboursement des commandes (PostgreSQL)."""

from __future__ import annotations

import contextlib
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, has_module_access
from app.repositories.catalog import ProductRepository, PromoCodeRepository
from app.repositories.commerce import OrderRepository
from app.repositories.users import UserRepository
from app.services.order_push import push_order_status_safe

router = APIRouter()
_limiter = RateLimiter()

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _is_real_uid(uid: Any) -> bool:
    return bool(uid) and uid != "guest"


async def _require_staff(session: AsyncSession, user: AuthUser, modules: list[str]) -> dict[str, Any]:
    doc = await UserRepository(session).get_dict(user.uid)
    if not doc or doc.get("status") != "active" or doc.get("role") not in ("vendeur", "admin"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return doc


@router.post("/orders/{order_id}/status")
async def update_order_status(
    request: Request,
    order_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"order-status:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    status = body.get("status")
    valid_statuses = ("confirmed", "ready", "cancelled", "delivering", "delivered")
    if status not in valid_statuses:
        raise AppError(400, "Statut invalide.", "INVALID")

    await _require_staff(session, user, ["commandes", "livraisons", "retours"])

    # Les étapes de livraison passent par /api/delivery (scan, code client).
    if status in ("delivering", "delivered"):
        raise AppError(400, "Utilisez /api/delivery pour les étapes de livraison.", "INVALID")

    orders = OrderRepository(session)
    products = ProductRepository(session)
    promos = PromoCodeRepository(session)
    users = UserRepository(session)

    order_obj = await orders.get(order_id)
    if order_obj is None:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    order: dict[str, Any] = {
        "id": order_obj.id,
        "status": order_obj.status,
        "paymentStatus": order_obj.payment_status,
        "userId": order_obj.user_id,
        "items": order_obj.items or [],
        "statusHistory": order_obj.status_history or [],
        "stockReserved": order_obj.stock_reserved,
        "stockRestored": order_obj.stock_restored,
        "promoCode": order_obj.promo_code,
        "promoRestored": order_obj.promo_restored,
        "pointsUsed": order_obj.points_used or 0,
        "referralDiscount": order_obj.referral_discount,
    }

    if status == "cancelled":
        if order["status"] == "cancelled":
            return {"ok": True, "duplicate": True}
        if order["status"] not in ("pending", "confirmed", "ready"):
            raise AppError(409, "Cette commande ne peut plus être annulée.", "BAD_STATE")

    now = datetime.now(UTC)
    now_ms = int(now.timestamp() * 1000)

    if status == "cancelled":
        # Restauration du stock réservé
        if order.get("stockReserved") and not order.get("stockRestored"):
            from app.services.pricing.stock_restore import product_restore_patch, restore_map

            back = restore_map(order.get("items"))
            for pid, restores in back.items():
                prod = await products.get_dict(pid)
                if not prod:
                    continue
                patch = product_restore_patch(prod, restores)
                if patch:
                    await products.update_dict(pid, patch)
            order_obj.stock_restored = True

        # Décrément des ventes
        for item in order.get("items") or []:
            pid = item.get("id")
            if pid:
                with contextlib.suppress(Exception):
                    await products.adjust_sales_count(pid, -int(item.get("qty") or 0))

        # Restauration du code promo
        if order.get("promoCode") and not order.get("promoRestored"):
            promo_obj = await promos.get(order["promoCode"])
            if promo_obj is not None:
                promo_obj.uses_count = max(0, int(promo_obj.uses_count or 0) - 1)
                promo_obj.used_by = [u for u in (promo_obj.used_by or []) if u != order.get("userId")]
            order_obj.promo_restored = True

        buyer: Any = None

        async def _buyer():
            nonlocal buyer
            if buyer is None and _is_real_uid(order.get("userId")):
                buyer = await users.get(order["userId"])
            return buyer

        # Remboursement des points utilisés
        if (order.get("pointsUsed") or 0) > 0 and _is_real_uid(order.get("userId")):
            from app.services.pricing.referral import points_entry

            pts = int(order["pointsUsed"])
            buyer_obj = await _buyer()
            if buyer_obj is not None:
                buyer_obj.points = int(buyer_obj.points or 0) + pts
                buyer_obj.points_history = [
                    *(buyer_obj.points_history or []),
                    points_entry(
                        type_="refund",
                        points=pts,
                        label=f"Commande #{str(order_id)[:8].upper()} annulée",
                        order_id=order_id,
                    ),
                ]

        # Réinitialisation de la réduction parrainage
        if (order.get("referralDiscount") or 0) > 0 and _is_real_uid(order.get("userId")):
            buyer_obj = await _buyer()
            if buyer_obj is not None:
                buyer_obj.referral_discount_used = False

    history = list(order.get("statusHistory") or [])
    entry = {"status": status, "at": now_ms}
    if entry not in history:
        history.append(entry)
    order_obj.status = status
    order_obj.status_updated_at = now
    order_obj.status_updated_by = user.uid
    order_obj.status_history = history
    if status == "cancelled" and order.get("paymentStatus") == "paid":
        order_obj.payment_status = "refunded"

    await session.flush()
    await session.commit()

    if status in ("confirmed", "ready", "cancelled"):
        await push_order_status_safe({"orderId": order_id, "status": status, "userId": order.get("userId")}, 4000)

    return {"ok": True, "status": status}


@router.post("/orders/{order_id}/payment")
async def mark_order_paid(
    request: Request,
    order_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"order-payment:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")
    await _require_staff(session, user, ["commandes", "paiement"])

    orders = OrderRepository(session)
    order = await orders.get_dict(order_id)
    if not order:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("paymentStatus") == "paid":
        return {"ok": True, "duplicate": True}

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    by = body.get("by") if isinstance(body.get("by"), str) else user.uid

    await orders.update_dict(order_id, {"paymentStatus": "paid", "paidAt": datetime.now(UTC), "paidBy": by})
    await session.commit()

    if _is_real_uid(order.get("userId")):
        await push_order_status_safe({"orderId": order_id, "status": "payment_confirmed", "userId": order.get("userId")}, 4000)

    return {"ok": True}


@router.post("/orders/{order_id}/refund")
async def mark_refund_paid(
    request: Request,
    order_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"order-refund:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")
    await _require_staff(session, user, ["commandes", "paiement", "retours"])

    orders = OrderRepository(session)
    order = await orders.get_dict(order_id)
    if not order:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if not (order.get("paymentStatus") == "refunded" and not order.get("refundPaidAt")):
        raise AppError(400, "Ce remboursement n'est pas à décaisser.", "INVALID")

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    method = str(body.get("method") or "")[:40]
    ref = str(body.get("ref") or "").strip()[:60]

    patch: dict[str, Any] = {
        "refundPaidAt": datetime.now(UTC),
        "refundPaidBy": user.uid,
        "refundAmount": order.get("total") or 0,
    }
    if method:
        patch["refundMethod"] = method
    if ref:
        patch["refundRef"] = ref

    await orders.update_dict(order_id, patch)
    await session.commit()
    return {"ok": True}
