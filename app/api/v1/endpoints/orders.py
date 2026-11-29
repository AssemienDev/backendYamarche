from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import (
    ArrayRemove,
    ArrayUnion,
    Increment,
    ServerTimestamp,
    get_firestore,
)
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc
from app.core.service_account import get_service_account
from app.services.order_cancel import CLIENT_CANCELLABLE, plan_cancellation
from app.services.order_plan import parse_body, plan_order
from app.services.order_push import push_order_status_safe

router = APIRouter()
_limiter = RateLimiter()


@router.post("/order")
async def create_order(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"order:{user.uid}", 10, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    req = parse_body(body)

    sa = await get_service_account("core")
    if not sa:
        raise AppError(503, "Commande indisponible (FIREBASE_SERVICE_ACCOUNT manquant côté serveur).", "SERVICE_UNAVAILABLE")

    db = await get_firestore("core")
    settings = await db.get_document("settings/app")
    settings = settings or {}

    order_id_raw = req["requestId"]
    if not order_id_raw:
        import secrets

        order_id = secrets.token_hex(10)
    else:
        order_id = hashlib.sha256(f"{user.uid}:{order_id_raw}".encode()).hexdigest()[:20]

    existing = await db.get_document(f"orders/{order_id}")
    if existing is not None:
        if existing.get("userId") != user.uid:
            raise AppError(409, "Requête invalide.", "DUPLICATE")
        return {
            "orderId": order_id,
            "total": existing.get("total"),
            "subtotal": existing.get("subtotal"),
            "deliveryFee": existing.get("deliveryFee"),
            "packagingFee": existing.get("packagingFee"),
            "prepFee": existing.get("prepFee", 0),
            "discount": existing.get("discount"),
            "duplicate": True,
        }

    user_doc = await get_user_doc(user.uid)
    if not user_doc or user_doc.get("status") != "active":
        raise AppError(403, "Compte inactif ou suspendu.", "FORBIDDEN")

    if user_doc.get("role") not in ("vendeur", "admin") and user_doc.get("whitelisted") is not True:
        raise AppError(403, "Yâmarché n'est pas encore ouvert à votre compte : vous êtes sur la liste d'attente.", "WAITLIST")

    product_ids = list({line["id"] for line in req["lines"]})
    products_map: dict[str, dict] = {}
    for pid in product_ids:
        p = await db.get_document(f"products/{pid}")
        if p is not None:
            products_map[pid] = p

    promo = None
    if req.get("promoCode"):
        promo = await db.get_document(f"promoCodes/{req['promoCode']}")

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
    order["createdAt"] = ServerTimestamp()

    async def work(tx):
        existing_tx = await tx.get(f"orders/{order_id}")
        if existing_tx is not None:
            raise AppError(409, "Commande déjà enregistrée.", "DUPLICATE")
        tx.create(f"orders/{order_id}", order)
        for w in plan["productWrites"]:
            update: dict[str, Any] = {}
            if w.get("sizes") is not None:
                update["sizes"] = w["sizes"]
            update["salesCount"] = Increment(w["salesInc"])  # type: ignore[assignment]
            tx.update(f"products/{w['id']}", update)
        user_patch: dict = {}
        if not account_phone:
            user_patch["phone"] = req["phone"]
        if not account_name:
            user_patch["legalName"] = req["customerName"]
        if plan["useReferral"]:
            user_patch["referralDiscountUsed"] = True
        if plan["pointsEntry"] is not None:
            user_patch["points"] = Increment(plan["pointsEntry"]["points"])
            user_patch["pointsHistory"] = ArrayUnion([plan["pointsEntry"]])
        if user_patch:
            tx.update(f"users/{user.uid}", user_patch)
        if plan["usePromo"] and req.get("promoCode"):
            tx.update(f"promoCodes/{req['promoCode']}", {"usesCount": Increment(1), "usedBy": ArrayUnion([user.uid])})
        return None

    await (await get_firestore("core")).run_transaction(work)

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
async def cancel_order(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"order-cancel:{user.uid}", 10, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")

    db = await get_firestore("core")
    order = await db.get_document(f"orders/{order_id}")
    if not order or order.get("userId") != user.uid:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("status") == "cancelled":
        return {"orderId": order_id, "refundDue": order.get("paymentStatus") == "refunded", "total": order.get("total"), "duplicate": True}
    if order.get("status") not in CLIENT_CANCELLABLE:
        raise AppError(409, "Cette commande est déjà confirmée : elle ne peut plus être annulée.", "BAD_STATE")

    products_map: dict[str, dict] = {}
    for item in order.get("items") or []:
        pid = item.get("id")
        if pid and pid not in products_map:
            p = await db.get_document(f"products/{pid}")
            if p:
                products_map[pid] = p

    promo = None
    if order.get("promoCode") and not order.get("promoRestored"):
        promo = await db.get_document(f"promoCodes/{order['promoCode']}")

    plan = plan_cancellation(order={"id": order_id, **order}, uid=user.uid, products=products_map, promo=promo)

    async def work(tx):
        patch = dict(plan["orderPatch"])
        patch["cancelledAt"] = ServerTimestamp()
        patch["statusUpdatedAt"] = ServerTimestamp()
        patch["statusUpdatedBy"] = user.uid
        patch["statusHistory"] = ArrayUnion(plan["orderPatch"].get("statusHistory", []))
        tx.update(f"orders/{order_id}", patch)
        for pw in plan["productPatches"]:
            tx.update(f"products/{pw['id']}", pw["patch"])
        for pid, qty in plan["sales"].items():
            if qty > 0 and pid in products_map:
                tx.update(f"products/{pid}", {"salesCount": Increment(-qty)})
        if plan["promoPatch"] is not None and order.get("promoCode"):
            tx.update(f"promoCodes/{order['promoCode']}", {
                "usesCount": plan["promoPatch"]["usesCount"],
                "usedBy": ArrayRemove([user.uid]),
            })
        if plan["userPatch"].get("points") is not None:
            tx.update(f"users/{user.uid}", {
                "points": Increment(plan["userPatch"]["points"]),
                "pointsHistory": ArrayUnion([plan["historyEntry"]]) if plan["historyEntry"] else None,
            })
        if plan["resetReferral"]:
            tx.update(f"users/{user.uid}", {"referralDiscountUsed": False})
        return None

    # Remove None values from tx updates (pointsHistory)
    # We'll handle by filtering in work? Transaction.update sends whatever; None becomes nullValue. Remove keys with None.
    # Adjust: rebuild user update without None.
    async def work2(tx):
        patch = dict(plan["orderPatch"])
        patch["cancelledAt"] = ServerTimestamp()
        patch["statusUpdatedAt"] = ServerTimestamp()
        patch["statusUpdatedBy"] = user.uid
        patch["statusHistory"] = ArrayUnion(plan["orderPatch"].get("statusHistory", []))
        tx.update(f"orders/{order_id}", patch)
        for pw in plan["productPatches"]:
            tx.update(f"products/{pw['id']}", pw["patch"])
        for pid, qty in plan["sales"].items():
            if qty > 0 and pid in products_map:
                tx.update(f"products/{pid}", {"salesCount": Increment(-qty)})
        if plan["promoPatch"] is not None and order.get("promoCode"):
            tx.update(f"promoCodes/{order['promoCode']}", {
                "usesCount": plan["promoPatch"]["usesCount"],
                "usedBy": ArrayRemove([user.uid]),
            })
        user_update: dict[str, Any] = {}
        if plan["userPatch"].get("points") is not None:
            user_update["points"] = Increment(plan["userPatch"]["points"])
            if plan["historyEntry"]:
                user_update["pointsHistory"] = ArrayUnion([plan["historyEntry"]])
        if plan["resetReferral"]:
            user_update["referralDiscountUsed"] = False
        if user_update:
            tx.update(f"users/{user.uid}", user_update)
        return None

    await (await get_firestore("core")).run_transaction(work2)

    if not order.get("duplicate"):
        await push_order_status_safe({"orderId": order_id, "status": "cancelled", "userId": user.uid}, 4000)

    return {"orderId": order_id, "refundDue": plan["paid"], "total": order.get("total")}