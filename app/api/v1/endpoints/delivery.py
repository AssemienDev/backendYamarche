from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import ArrayUnion, ServerTimestamp, get_firestore
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access, is_courier_user
from app.core.service_account import get_service_account
from app.services.delivery_codes import (
    CODE_LENGTH,
    MAX_CODE_ATTEMPTS,
    new_delivery_code,
    new_pickup_token,
    only_digits,
    parse_scan,
    qr_payload,
    safe_equal,
)
from app.services.order_push import NOTIFIABLE_STATUSES, push_order_status, push_order_status_safe, short_id

router = APIRouter()
_limiter = RateLimiter()

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _is_real_uid(uid) -> bool:
    return bool(uid) and uid != "guest"


async def _require_staff(uid: str, sa) -> dict[str, Any] | None:
    user_doc = await get_user_doc(uid)
    if has_module_access(user_doc, ["livraisons", "commandes"]):
        return {"courierId": None}
    if is_courier_user(user_doc):
        return {"courierId": user_doc.get("courierId") if user_doc else None}
    raise AppError(403, "Réservé à l'équipe Yâmarché (module Livraisons).", "FORBIDDEN")


def _delivered_patch(order, by, note, extra=None):
    now = datetime.now(UTC)
    patch = {
        "status": "delivered",
        "statusUpdatedAt": ServerTimestamp(),
        "statusUpdatedBy": by,
        "statusHistory": ArrayUnion([{"status": "delivered", "at": int(now.timestamp() * 1000)}]),
        "deliveryStep": "delivered",
        "deliveryEvents": ArrayUnion([{"step": "delivered", "at": int(now.timestamp() * 1000), "by": by, "note": note}]),
        "deliveredAt": ServerTimestamp(),
    }
    if extra:
        patch.update(extra)
    if order.get("paymentStatus") not in ("paid", "refunded"):
        patch["paymentStatus"] = "paid"
    return patch


async def _notify_status(order_id, status, order):
    if status in NOTIFIABLE_STATUSES and _is_real_uid(order.get("userId")):
        await push_order_status(order_id, str(status), order.get("userId"))


@router.post("/delivery")
async def delivery(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"delivery:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    action = body.get("action")
    order_id = body.get("orderId")
    if not isinstance(action, str) or action not in ("label", "pickup", "handover", "renew", "confirm", "override", "notify"):
        raise AppError(400, "Action inconnue.", "BAD_ACTION")
    if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_ORDER")

    sa = await get_service_account("core")
    if not sa:
        raise AppError(503, "Livraison sécurisée indisponible (FIREBASE_SERVICE_ACCOUNT manquant côté serveur).", "SERVICE_UNAVAILABLE")

    who = await _require_staff(user.uid, sa)
    if who and who.get("courierId"):
        if action not in ("pickup", "handover", "renew", "confirm"):
            raise AppError(403, "Action réservée à l'équipe.", "FORBIDDEN")
        db = await get_firestore("core")
        assigned = await db.get_document(f"orders/{order_id}")
        if not assigned or assigned.get("courierId") != (who.get("courierId") if who else None):  # type: ignore[union-attr]
            raise AppError(403, "Cette commande ne vous est pas assignée.", "NOT_YOURS")

    db = await get_firestore("core")

    # assign courier
    if action == "assign":
        courier_id = body.get("courierId")
        if not isinstance(courier_id, str) or not ORDER_ID_RE.fullmatch(courier_id):
            raise AppError(400, "Livreur invalide.", "INVALID")
        courier = await db.get_document(f"couriers/{courier_id}")
        if not courier:
            raise AppError(404, "Livreur introuvable.", "NOT_FOUND")
        order = await db.get_document(f"orders/{order_id}")
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") not in ("ready", "delivering"):
            raise AppError(409, "La commande doit être préparée avant d'être confiée à un livreur.", "BAD_STATE")
        if order.get("courierId") == courier_id:
            return {"ok": True}
        now = datetime.now(UTC)
        patch = {
            "courierId": courier_id,
            "courierName": courier.get("name"),
            "courierPhone": courier.get("phone") or "",
            "courierAssignedAt": now,
            "deliveryEvents": ArrayUnion([{"step": "assigned", "at": int(now.timestamp() * 1000), "by": user.uid, "note": f"Remplace {order.get('courierName')}" if order.get("courierName") else None}]),
        }
        if order.get("status") == "ready":
            patch["deliveryStep"] = "assigned"
        await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", patch))
        if _is_real_uid(order.get("userId")):
            await push_order_status_safe({"orderId": order_id, "status": "confirmed", "userId": order.get("userId")}, 4000) if False else None
        # notify client
        try:
            from app.core.firestore_rest import get_firestore as _gf

            live_db = await _gf("live")
            await live_db.run_transaction(lambda tx: tx.create(f"notifications/assign-{order_id}", {
                "audience": "users",
                "recipientIds": [order.get("userId")],  # type: ignore[union-attr]
                "type": "order",
                "title": "Livreur assigné",
                "desc": f"{courier.get('name')} s'occupera de votre commande #{short_id(order_id)}.",
                "createdBy": "system",
                "meta": {"orderId": order_id},
                "readBy": [],
                "createdAt": now,
            }))
        except Exception:
            pass
        return {"ok": True}

    # arrive / issue
    if action in ("arrive", "issue"):
        note = str(body.get("note") or "").strip()[:140]
        if action == "issue" and len(note) < 3:
            raise AppError(400, "Précisez le problème.", "INVALID")
        step = "arrived" if action == "arrive" else "issue"
        order = await db.get_document(f"orders/{order_id}")
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        now = datetime.now(UTC)
        await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", {
            "deliveryStep": step,
            "deliveryEvents": ArrayUnion([{"step": step, "at": int(now.timestamp() * 1000), "by": user.uid, "note": note}]),
        }))
        if _is_real_uid(order.get("userId")):
            title = "Votre livreur est arrivé" if action == "arrive" else "Information sur votre livraison"
            desc = (f"{order.get('courierName') or 'Le livreur'} est à votre adresse (commande #{short_id(order_id)})."
                    if action == "arrive" else f"Commande #{short_id(order_id)} : {note}")
            try:
                live_db = await get_firestore("live")
                await live_db.run_transaction(lambda tx: tx.create(f"notifications/{step}-{order_id}", {
                    "audience": "users",
                    "recipientIds": [order.get("userId")],  # type: ignore[union-attr]
                    "type": "order",
                    "title": title,
                    "desc": desc,
                    "createdBy": "system",
                    "meta": {"orderId": order_id},
                    "readBy": [],
                    "createdAt": now,
                }))
            except Exception:
                pass
        return {"ok": True}

    # notify
    if action == "notify":
        order = await db.get_document(f"orders/{order_id}")
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        asked = body.get("status") if isinstance(body.get("status"), str) else ""
        reached = order.get("status") == asked or any(h.get("status") == asked for h in (order.get("statusHistory") or []))
        status = asked if asked in NOTIFIABLE_STATUSES and reached else order.get("status")
        await push_order_status(order_id, str(status), order.get("userId"))
        return {"ok": True}

    # label
    if action == "label":
        order = await db.get_document(f"orders/{order_id}")
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") not in ("confirmed", "ready"):
            raise AppError(409, "L'étiquette se génère entre la confirmation et le départ du colis.", "BAD_STATE")

        async def work(tx):
            label = await tx.get(f"parcelLabels/{order_id}")
            if label is None:
                token = new_pickup_token()
                tx.create(f"parcelLabels/{order_id}", {"orderId": order_id, "token": token, "createdAt": datetime.now(UTC)})
                return {"ok": True, "token": token}
            return {"ok": True, "token": label.get("token")}

        result = await db.run_transaction(work)
        token = result["token"]
        return {"ok": True, "token": token, "payload": qr_payload(order_id, token)}

    # pickup
    if action == "pickup":
        scan = parse_scan(body.get("qr"))
        if not scan:
            raise AppError(400, "QR code illisible.", "BAD_QR")
        if scan.get("orderId") and scan["orderId"] != order_id:
            raise AppError(409, "Ce QR code appartient à une autre commande.", "WRONG_PARCEL")
        if not _limiter.allow(f"pickup:{user.uid}:{order_id}", 10, 60_000):
            raise AppError(429, "Trop d'essais, réessayez dans une minute.", "RATE")

        async def work(tx):
            order = await tx.get(f"orders/{order_id}")
            if not order:
                raise AppError(404, "Commande introuvable.", "NOT_FOUND")
            if order.get("status") != "ready":
                raise AppError(409, "Cette commande n'est pas prête à partir.", "BAD_STATE")
            if not order.get("courierId"):
                raise AppError(409, "Assignez d'abord un livreur.", "NO_COURIER")
            label = await tx.get(f"parcelLabels/{order_id}")
            if not label:
                raise AppError(409, "Aucune étiquette pour ce colis : générez-la d'abord.", "NO_LABEL")
            if not safe_equal(label.get("token"), scan.get("token")):
                raise AppError(403, "QR code invalide pour ce colis.", "BAD_TOKEN")
            now = datetime.now(UTC)
            tx.update(f"orders/{order_id}", {
                "status": "delivering",
                "statusUpdatedAt": ServerTimestamp(),
                "statusUpdatedBy": user.uid,
                "statusHistory": ArrayUnion([{"status": "delivering", "at": int(now.timestamp() * 1000)}]),
                "deliveryStep": "picked_up",
                "deliveryEvents": ArrayUnion([{"step": "picked_up", "at": int(now.timestamp() * 1000), "by": user.uid, "note": "Colis scanné"}]),
                "secureDelivery": True,
                "pickupVerifiedAt": ServerTimestamp(),
            })
            return {"ok": True}

        result = await db.run_transaction(work)
        await push_order_status_safe({"orderId": order_id, "status": "delivering"}, 4000)
        return result

    # handover
    if action == "handover":
        async def work(tx):
            order = await tx.get(f"orders/{order_id}")
            if not order:
                raise AppError(404, "Commande introuvable.", "NOT_FOUND")
            if order.get("status") != "delivering":
                raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
            if not _is_real_uid(order.get("userId")):
                raise AppError(409, "Ce client n'a pas de compte pour recevoir un code : utilisez « Valider sans code ».", "NO_ACCOUNT")
            rec = await tx.get(f"deliveryCodes/{order_id}")
            if rec and not rec.get("usedAt") and not rec.get("locked"):
                return {"ok": True, "reused": True}
            fresh = {"code": new_delivery_code(), "attempts": 0, "locked": False}
            if rec:
                tx.update(f"deliveryCodes/{order_id}", {**fresh, "renewedAt": datetime.now(UTC).isoformat()})
            else:
                tx.create(f"deliveryCodes/{order_id}", {"orderId": order_id, "userId": order.get("userId"), **fresh, "createdAt": datetime.now(UTC)})
            tx.update(f"orders/{order_id}", {
                "deliveryStep": "awaiting_code",
                "deliveryEvents": ArrayUnion([{"step": "awaiting_code", "at": int(datetime.now(UTC).timestamp() * 1000), "by": user.uid, "note": "Code envoyé au client"}]),
            })
            return {"ok": True}

        return await db.run_transaction(work)

    # renew
    if action == "renew":
        async def work(tx):
            order = await tx.get(f"orders/{order_id}")
            if not order:
                raise AppError(404, "Commande introuvable.", "NOT_FOUND")
            if order.get("status") != "delivering":
                raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
            rec = await tx.get(f"deliveryCodes/{order_id}")
            if not rec or rec.get("usedAt"):
                raise AppError(409, "Aucun code en cours pour cette commande.", "NO_CODE")
            tx.update(f"deliveryCodes/{order_id}", {"code": new_delivery_code(), "attempts": 0, "locked": False, "renewedAt": datetime.now(UTC).isoformat()})
            tx.update(f"orders/{order_id}", {
                "deliveryEvents": ArrayUnion([{"step": "code_renewed", "at": int(datetime.now(UTC).timestamp() * 1000), "by": user.uid, "note": "Nouveau code envoyé au client"}]),
            })
            return {"ok": True}

        return await db.run_transaction(work)

    # confirm
    if action == "confirm":
        given = only_digits(body.get("code"))
        if len(given) != CODE_LENGTH:
            raise AppError(400, f"Le code compte {CODE_LENGTH} chiffres.", "BAD_CODE_FORMAT")

        async def work(tx):
            order = await tx.get(f"orders/{order_id}")
            if not order:
                raise AppError(404, "Commande introuvable.", "NOT_FOUND")
            if order.get("status") != "delivering":
                raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
            rec = await tx.get(f"deliveryCodes/{order_id}")
            if not rec:
                raise AppError(409, "Marquez d'abord la commande comme livrée pour envoyer le code au client.", "NO_CODE")
            if rec.get("usedAt"):
                raise AppError(409, "Ce code a déjà été utilisé.", "USED")
            if rec.get("locked") or (rec.get("attempts") or 0) >= MAX_CODE_ATTEMPTS:
                return {"locked": True}
            if not safe_equal(given, rec.get("code")):
                attempts = (rec.get("attempts") or 0) + 1
                locked = attempts >= MAX_CODE_ATTEMPTS
                tx.update(f"deliveryCodes/{order_id}", {"attempts": attempts, "locked": locked, "lastFailedAt": datetime.now(UTC).isoformat()})
                return {"wrong": True, "remaining": MAX_CODE_ATTEMPTS - attempts, "locked": locked}
            tx.update(f"orders/{order_id}", _delivered_patch(order, user.uid, "Code client validé", {"deliveryVerified": True}))
            tx.update(f"deliveryCodes/{order_id}", {"usedAt": datetime.now(UTC).isoformat()})
            return {"ok": True}

        result = await db.run_transaction(work)
        if result.get("locked"):
            raise AppError(423, "Code verrouillé après trop d'erreurs. Demandez un nouveau code au client.", "LOCKED")
        if result.get("wrong"):
            raise AppError(403, f"Code incorrect. Il reste {result['remaining']} essai{'s' if result['remaining'] > 1 else ''}.", "WRONG_CODE")
        await push_order_status_safe({"orderId": order_id, "status": "delivered"}, 4000)
        # reward referrer is handled client-side currently; could be moved here later
        return {"ok": True}

    # override
    if action == "override":
        reason = str(body.get("reason") or "").strip()[:140]
        if len(reason) < 5:
            raise AppError(400, "Indiquez la raison (5 caractères minimum).", "NO_REASON")
        async def work(tx):
            order = await tx.get(f"orders/{order_id}")
            if not order:
                raise AppError(404, "Commande introuvable.", "NOT_FOUND")
            if order.get("status") != "delivering":
                raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
            rec = await tx.get(f"deliveryCodes/{order_id}")
            tx.update(f"orders/{order_id}", _delivered_patch(order, user.uid, f"Sans code : {reason}", {"deliveryOverride": True, "deliveryOverrideReason": reason}))
            if rec and not rec.get("usedAt"):
                tx.update(f"deliveryCodes/{order_id}", {"usedAt": datetime.now(UTC).isoformat(), "override": True})
            return {"ok": True, "override": True}

        result = await db.run_transaction(work)
        await push_order_status_safe({"orderId": order_id, "status": "delivered"}, 4000)
        return result

    raise AppError(400, "Action inconnue.", "BAD_ACTION")