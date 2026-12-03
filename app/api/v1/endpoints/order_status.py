from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import ArrayRemove, ArrayUnion, Increment, get_firestore
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access
from app.services.order_push import push_order_status_safe

router = APIRouter()
_limiter = RateLimiter()

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _is_real_uid(uid) -> bool:
    return bool(uid) and uid != "guest"


@router.post("/orders/{order_id}/status")
async def update_order_status(request: Request, order_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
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

    user_doc = await get_user_doc(user.uid)
    if not user_doc or user_doc.get("status") != "active" or user_doc.get("role") not in ("vendeur", "admin"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(user_doc, ["commandes", "livraisons", "retours"]):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")

    # Delivered/cancelling via dedicated endpoints
    if status in ("delivering", "delivered"):
        raise AppError(400, "Utilisez /api/delivery pour les étapes de livraison.", "INVALID")

    db = await get_firestore("core")
    order = await db.get_document(f"orders/{order_id}")
    if not order:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")

    # cancel validation
    if status == "cancelled":
        if order.get("status") == "cancelled":
            return {"ok": True, "duplicate": True}
        if order.get("status") not in ("pending", "confirmed", "ready"):
            raise AppError(409, "Cette commande ne peut plus être annulée.", "BAD_STATE")

    now_ms = int(datetime.now(UTC).timestamp() * 1000)

    # Stock restore on cancel
    if status == "cancelled" and order.get("stockReserved") and not order.get("stockRestored"):
        from app.services.pricing.stock_restore import product_restore_patch, restore_map

        back = restore_map(order.get("items"))
        for pid, restores in back.items():
            prod = await db.get_document(f"products/{pid}")
            if not prod:
                continue
            patch = product_restore_patch(prod, restores)
            if patch:

                async def _upd_prod(tx, pid=pid, patch=patch):
                    tx.update(f"products/{pid}", patch)

                await db.run_transaction(_upd_prod)
        async def _upd_stock(tx):
            tx.update(f"orders/{order_id}", {"stockRestored": True})

        await db.run_transaction(_upd_stock)

    # Sales count decrement on cancel
    if status == "cancelled":
        for item in order.get("items") or []:
            pid = item.get("id")
            if pid:
                import contextlib

                with contextlib.suppress(Exception):
                    async def _dec(tx, pid=pid, qty=item.get("qty", 0)):
                        tx.update(f"products/{pid}", {"salesCount": Increment(-qty)})

                    await db.run_transaction(_dec)

    # Promo restore on cancel
    if status == "cancelled" and order.get("promoCode") and not order.get("promoRestored"):
        promo = await db.get_document(f"promoCodes/{order['promoCode']}")
        if promo:
            async def _upd_promo(tx):
                tx.update(f"promoCodes/{order['promoCode']}", {
                    "usesCount": max(0, (promo.get("usesCount") or 0) - 1),
                    "usedBy": ArrayRemove([order.get("userId")]),
                })

            await db.run_transaction(_upd_promo)
        async def _upd_promo_restored(tx):
            tx.update(f"orders/{order_id}", {"promoRestored": True})

        await db.run_transaction(_upd_promo_restored)

    # Points refund on cancel
    if status == "cancelled" and (order.get("pointsUsed") or 0) > 0 and _is_real_uid(order.get("userId")):
        from app.services.pricing.referral import points_entry

        pts = order.get("pointsUsed", 0)
        await db.run_transaction(lambda tx: tx.update(f"users/{order['userId']}", {
            "points": Increment(pts),
            "pointsHistory": ArrayUnion([points_entry(type_="refund", points=pts, label=f"Commande #{str(order_id)[:8].upper()} annulée", order_id=order_id)]),
        }))

    # Referral reset on cancel
    if status == "cancelled" and (order.get("referralDiscount") or 0) > 0 and _is_real_uid(order.get("userId")):
        await db.run_transaction(lambda tx: tx.update(f"users/{order['userId']}", {"referralDiscountUsed": False}))

    # Payment status updates
    patch = {
        "status": status,
        "statusUpdatedAt": datetime.now(UTC),
        "statusUpdatedBy": user.uid,
        "statusHistory": ArrayUnion([{"status": status, "at": now_ms}]),
    }
    if status == "delivered" and order.get("paymentStatus") not in ("paid", "refunded"):
        patch["paymentStatus"] = "paid"
    if status == "cancelled" and order.get("paymentStatus") == "paid":
        patch["paymentStatus"] = "refunded"

    await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", patch))

    # Reward referrer on delivered (best effort, client-side was doing this)
    if status == "delivered" and _is_real_uid(order.get("userId")):
        try:
            user_doc = await db.get_document(f"users/{order['userId']}")
            if user_doc and user_doc.get("referredBy") and not user_doc.get("referralRewarded") and user_doc.get("referredBy") != order.get("userId"):
                before = await db.query_where_equals("orders", "userId", order.get("userId"), limit=1000)
                delivered_count = sum(1 for o in (before or []) if o.get("status") == "delivered" and o.get("id") != order_id)
                if delivered_count == 0:
                    from app.core.firestore_rest import get_firestore as _gf

                    ref_db = await _gf("core")
                    # check if any other delivered order exists
                    # (simplified: reward if this is first delivered)
                    pts = 50
                    settings = await db.get_document("settings/app")
                    pts = (settings or {}).get("referral", {}).get("pointsPerReferral", 50)
                    if pts > 0:
                        await ref_db.run_transaction(lambda tx: tx.update(f"users/{user_doc['referredBy']}", {
                            "points": Increment(pts),
                            "pointsHistory": ArrayUnion([{"type": "referral", "points": pts, "label": f"Parrainage : {user_doc.get('displayName', 'un filleul')}", "orderId": order_id, "at": now_ms}]),
                        }))
                        await ref_db.run_transaction(lambda tx: tx.update(f"users/{order['userId']}", {"referralRewarded": True}))
        except Exception:
            pass

    # Notify
    if status in ("confirmed", "ready", "cancelled"):
        await push_order_status_safe({"orderId": order_id, "status": status, "userId": order.get("userId")}, 4000)

    return {"ok": True, "status": status}


@router.post("/orders/{order_id}/payment")
async def mark_order_paid(request: Request, order_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"order-payment:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")
    user_doc = await get_user_doc(user.uid)
    if not user_doc or user_doc.get("status") != "active" or user_doc.get("role") not in ("vendeur", "admin"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(user_doc, ["commandes", "paiement"]):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")

    db = await get_firestore("core")
    order = await db.get_document(f"orders/{order_id}")
    if not order:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("paymentStatus") == "paid":
        return {"ok": True, "duplicate": True}

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    by = body.get("by") if isinstance(body.get("by"), str) else user.uid

    await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", {
        "paymentStatus": "paid",
        "paidAt": datetime.now(UTC),
        "paidBy": by,
    }))

    if _is_real_uid(order.get("userId")):

        # notification
        await push_order_status_safe({"orderId": order_id, "status": "payment_confirmed", "userId": order.get("userId")}, 4000)

    return {"ok": True}


@router.post("/orders/{order_id}/refund")
async def mark_refund_paid(request: Request, order_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"order-refund:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")
    user_doc = await get_user_doc(user.uid)
    if not user_doc or user_doc.get("status") != "active" or user_doc.get("role") not in ("vendeur", "admin"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(user_doc, ["commandes", "paiement", "retours"]):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")

    db = await get_firestore("core")
    order = await db.get_document(f"orders/{order_id}")
    if not order:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if not (order.get("paymentStatus") == "refunded" and not order.get("refundPaidAt")):
        raise AppError(400, "Ce remboursement n'est pas à décaisser.", "INVALID")

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    method = str(body.get("method") or "")[:40]
    ref = str(body.get("ref") or "").strip()[:60]

    patch = {
        "refundPaidAt": datetime.now(UTC),
        "refundPaidBy": user.uid,
        "refundAmount": order.get("total") or 0,
    }
    if method:
        patch["refundMethod"] = method
    if ref:
        patch["refundRef"] = ref

    await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", patch))

    return {"ok": True}