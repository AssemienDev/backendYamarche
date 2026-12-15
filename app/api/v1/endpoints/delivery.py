"""Livraison sécurisée : assignation, étiquette/scan, code client, override (PostgreSQL)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, has_module_access, is_courier_user
from app.repositories.catalog import CourierRepository
from app.repositories.commerce import DeliveryCodeRepository, OrderRepository, ParcelLabelRepository
from app.repositories.users import UserRepository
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
from app.services.notify import create_notification
from app.services.order_push import NOTIFIABLE_STATUSES, push_order_status, push_order_status_safe, short_id

router = APIRouter()
_limiter = RateLimiter()
logger = logging.getLogger("yamarche.delivery")

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
ACTIONS = ("label", "pickup", "handover", "renew", "confirm", "override", "notify", "assign", "arrive", "issue")


def _is_real_uid(uid: Any) -> bool:
    return bool(uid) and uid != "guest"


async def _require_staff(session: AsyncSession, uid: str) -> dict[str, Any]:
    user_doc = await UserRepository(session).get_dict(uid)
    if has_module_access(user_doc, ["livraisons", "commandes"]):
        return {"courierId": None}
    if is_courier_user(user_doc):
        return {"courierId": user_doc.get("courierId") if user_doc else None}
    raise AppError(403, "Réservé à l'équipe Yâmarché (module Livraisons).", "FORBIDDEN")


def _event(step: str, by: str, note: Any = None) -> dict[str, Any]:
    return {"step": step, "at": int(datetime.now(UTC).timestamp() * 1000), "by": by, "note": note}


def _with_event(order: dict[str, Any], step: str, by: str, note: Any = None) -> list[Any]:
    events = list(order.get("deliveryEvents") or [])
    events.append(_event(step, by, note))
    return events


def _delivered_patch(order: dict[str, Any], by: str, note: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    now = datetime.now(UTC)
    history = list(order.get("statusHistory") or [])
    entry = {"status": "delivered", "at": int(now.timestamp() * 1000)}
    if entry not in history:
        history.append(entry)
    patch: dict[str, Any] = {
        "status": "delivered",
        "statusUpdatedAt": now,
        "statusUpdatedBy": by,
        "statusHistory": history,
        "deliveryStep": "delivered",
        "deliveryEvents": _with_event(order, "delivered", by, note),
        "deliveredAt": now,
    }
    if extra:
        patch.update(extra)
    if order.get("paymentStatus") not in ("paid", "refunded"):
        patch["paymentStatus"] = "paid"
    return patch


async def _notify_record(notification_id: str, title: str, desc: str, order_id: str, recipient: Any) -> None:
    """Notification in-app dédoublonnée (sans push, comme l'historique).

    La création est dédoublonnée par `notification_id` côté service.
    """
    if not _is_real_uid(recipient):
        return
    try:
        await create_notification(
            audience="users",
            recipients=[str(recipient)],
            ntype="order",
            title=title,
            desc=desc,
            created_by="system",
            meta={"orderId": order_id},
            notification_id=notification_id,
            push=False,
        )
    except Exception as exc:
        logger.warning("notification livraison échouée (%s) : %s", notification_id, exc)


@router.post("/delivery")
async def delivery(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"delivery:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    action = body.get("action")
    order_id = body.get("orderId")
    if not isinstance(action, str) or action not in ACTIONS:
        raise AppError(400, "Action inconnue.", "BAD_ACTION")
    if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_ORDER")

    orders = OrderRepository(session)
    couriers = CourierRepository(session)
    labels = ParcelLabelRepository(session)
    codes = DeliveryCodeRepository(session)

    who = await _require_staff(session, user.uid)
    if who.get("courierId"):
        if action not in ("pickup", "handover", "renew", "confirm"):
            raise AppError(403, "Action réservée à l'équipe.", "FORBIDDEN")
        assigned = await orders.get_dict(order_id)
        if not assigned or assigned.get("courierId") != who.get("courierId"):
            raise AppError(403, "Cette commande ne vous est pas assignée.", "NOT_YOURS")

    # assign courier
    if action == "assign":
        courier_id = body.get("courierId")
        if not isinstance(courier_id, str) or not ORDER_ID_RE.fullmatch(courier_id):
            raise AppError(400, "Livreur invalide.", "INVALID")
        courier = await couriers.get_dict(courier_id)
        if not courier:
            raise AppError(404, "Livreur introuvable.", "NOT_FOUND")
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") not in ("ready", "delivering"):
            raise AppError(409, "La commande doit être préparée avant d'être confiée à un livreur.", "BAD_STATE")
        if order.get("courierId") == courier_id:
            return {"ok": True}
        now = datetime.now(UTC)
        patch: dict[str, Any] = {
            "courierId": courier_id,
            "courierName": courier.get("name"),
            "courierPhone": courier.get("phone") or "",
            "courierAssignedAt": now,
            "deliveryEvents": _with_event(
                order, "assigned", user.uid, f"Remplace {order.get('courierName')}" if order.get("courierName") else None
            ),
        }
        if order.get("status") == "ready":
            patch["deliveryStep"] = "assigned"
        await orders.update_dict(order_id, patch)
        await session.commit()
        await _notify_record(
            f"assign-{order_id}",
            "Livreur assigné",
            f"{courier.get('name')} s'occupera de votre commande #{short_id(order_id)}.",
            order_id,
            order.get("userId"),
        )
        return {"ok": True}

    # arrive / issue
    if action in ("arrive", "issue"):
        note = str(body.get("note") or "").strip()[:140]
        if action == "issue" and len(note) < 3:
            raise AppError(400, "Précisez le problème.", "INVALID")
        step = "arrived" if action == "arrive" else "issue"
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        await orders.update_dict(
            order_id,
            {"deliveryStep": step, "deliveryEvents": _with_event(order, step, user.uid, note)},
        )
        await session.commit()
        if _is_real_uid(order.get("userId")):
            title = "Votre livreur est arrivé" if action == "arrive" else "Information sur votre livraison"
            desc = (
                f"{order.get('courierName') or 'Le livreur'} est à votre adresse (commande #{short_id(order_id)})."
                if action == "arrive"
                else f"Commande #{short_id(order_id)} : {note}"
            )
            await _notify_record(f"{step}-{order_id}", title, desc, order_id, order.get("userId"))
        return {"ok": True}

    # notify
    if action == "notify":
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        asked = body.get("status") if isinstance(body.get("status"), str) else ""
        reached = order.get("status") == asked or any(
            isinstance(h, dict) and h.get("status") == asked for h in (order.get("statusHistory") or [])
        )
        status = asked if asked in NOTIFIABLE_STATUSES and reached else order.get("status")
        await push_order_status(order_id, str(status), order.get("userId"))
        return {"ok": True}

    # label
    if action == "label":
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") not in ("confirmed", "ready"):
            raise AppError(409, "L'étiquette se génère entre la confirmation et le départ du colis.", "BAD_STATE")
        label = await labels.get_dict(order_id)
        token: Any
        if label is None:
            token = new_pickup_token()
            await labels.create_dict(
                {"orderId": order_id, "token": token, "createdAt": datetime.now(UTC)}, order_id
            )
            await session.commit()
        else:
            token = label.get("token")
        return {"ok": True, "token": token, "payload": qr_payload(order_id, str(token))}

    # pickup
    if action == "pickup":
        scan = parse_scan(body.get("qr"))
        if not scan:
            raise AppError(400, "QR code illisible.", "BAD_QR")
        if scan.get("order_id") and scan["order_id"] != order_id:
            raise AppError(409, "Ce QR code appartient à une autre commande.", "WRONG_PARCEL")
        if not _limiter.allow(f"pickup:{user.uid}:{order_id}", 10, 60_000):
            raise AppError(429, "Trop d'essais, réessayez dans une minute.", "RATE")

        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "ready":
            raise AppError(409, "Cette commande n'est pas prête à partir.", "BAD_STATE")
        if not order.get("courierId"):
            raise AppError(409, "Assignez d'abord un livreur.", "NO_COURIER")
        label = await labels.get_dict(order_id)
        if not label:
            raise AppError(409, "Aucune étiquette pour ce colis : générez-la d'abord.", "NO_LABEL")
        if not safe_equal(label.get("token"), scan.get("token")):
            raise AppError(403, "QR code invalide pour ce colis.", "BAD_TOKEN")
        now = datetime.now(UTC)
        history = list(order.get("statusHistory") or [])
        entry = {"status": "delivering", "at": int(now.timestamp() * 1000)}
        if entry not in history:
            history.append(entry)
        await orders.update_dict(
            order_id,
            {
                "status": "delivering",
                "statusUpdatedAt": now,
                "statusUpdatedBy": user.uid,
                "statusHistory": history,
                "deliveryStep": "picked_up",
                "deliveryEvents": _with_event(order, "picked_up", user.uid, "Colis scanné"),
                "secureDelivery": True,
                "pickupVerifiedAt": now,
            },
        )
        await session.commit()
        await push_order_status_safe({"orderId": order_id, "status": "delivering"}, 4000)
        return {"ok": True}

    # handover
    if action == "handover":
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        if not _is_real_uid(order.get("userId")):
            raise AppError(409, "Ce client n'a pas de compte pour recevoir un code : utilisez « Valider sans code ».", "NO_ACCOUNT")
        rec = await codes.get_dict(order_id)
        if rec and not rec.get("usedAt") and not rec.get("locked"):
            return {"ok": True, "reused": True}
        fresh = {"code": new_delivery_code(), "attempts": 0, "locked": False}
        if rec:
            await codes.update_dict(order_id, {**fresh, "renewedAt": datetime.now(UTC).isoformat()})
        else:
            await codes.create_dict(
                {"orderId": order_id, "userId": order.get("userId"), **fresh, "createdAt": datetime.now(UTC)},
                order_id,
            )
        await orders.update_dict(
            order_id,
            {
                "deliveryStep": "awaiting_code",
                "deliveryEvents": _with_event(order, "awaiting_code", user.uid, "Code envoyé au client"),
            },
        )
        await session.commit()
        return {"ok": True}

    # renew
    if action == "renew":
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        rec = await codes.get_dict(order_id)
        if not rec or rec.get("usedAt"):
            raise AppError(409, "Aucun code en cours pour cette commande.", "NO_CODE")
        await codes.update_dict(
            order_id,
            {"code": new_delivery_code(), "attempts": 0, "locked": False, "renewedAt": datetime.now(UTC).isoformat()},
        )
        await orders.update_dict(
            order_id,
            {"deliveryEvents": _with_event(order, "code_renewed", user.uid, "Nouveau code envoyé au client")},
        )
        await session.commit()
        return {"ok": True}

    # confirm
    if action == "confirm":
        given = only_digits(body.get("code"))
        if len(given) != CODE_LENGTH:
            raise AppError(400, f"Le code compte {CODE_LENGTH} chiffres.", "BAD_CODE_FORMAT")

        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        rec = await codes.get_dict(order_id)
        if not rec:
            raise AppError(409, "Marquez d'abord la commande comme livrée pour envoyer le code au client.", "NO_CODE")
        if rec.get("usedAt"):
            raise AppError(409, "Ce code a déjà été utilisé.", "USED")
        if rec.get("locked") or (rec.get("attempts") or 0) >= MAX_CODE_ATTEMPTS:
            raise AppError(423, "Code verrouillé après trop d'erreurs. Demandez un nouveau code au client.", "LOCKED")
        if not safe_equal(given, rec.get("code")):
            attempts = int(rec.get("attempts") or 0) + 1
            locked = attempts >= MAX_CODE_ATTEMPTS
            await codes.update_dict(
                order_id,
                {"attempts": attempts, "locked": locked, "lastFailedAt": datetime.now(UTC).isoformat()},
            )
            await session.commit()
            if locked:
                raise AppError(423, "Code verrouillé après trop d'erreurs. Demandez un nouveau code au client.", "LOCKED")
            raise AppError(
                403,
                f"Code incorrect. Il reste {MAX_CODE_ATTEMPTS - attempts} essai{'s' if MAX_CODE_ATTEMPTS - attempts > 1 else ''}.",
                "WRONG_CODE",
            )
        await orders.update_dict(order_id, _delivered_patch(order, user.uid, "Code client validé", {"deliveryVerified": True}))
        await codes.update_dict(order_id, {"usedAt": datetime.now(UTC).isoformat()})
        await session.commit()
        await push_order_status_safe({"orderId": order_id, "status": "delivered"}, 4000)
        return {"ok": True}

    # override
    if action == "override":
        reason = str(body.get("reason") or "").strip()[:140]
        if len(reason) < 5:
            raise AppError(400, "Indiquez la raison (5 caractères minimum).", "NO_REASON")
        order = await orders.get_dict(order_id)
        if not order:
            raise AppError(404, "Commande introuvable.", "NOT_FOUND")
        if order.get("status") != "delivering":
            raise AppError(409, "La commande n'est pas en livraison.", "BAD_STATE")
        rec = await codes.get_dict(order_id)
        await orders.update_dict(
            order_id,
            _delivered_patch(order, user.uid, f"Sans code : {reason}", {"deliveryOverride": True, "deliveryOverrideReason": reason}),
        )
        if rec and not rec.get("usedAt"):
            await codes.update_dict(order_id, {"usedAt": datetime.now(UTC).isoformat(), "override": True})
        await session.commit()
        await push_order_status_safe({"orderId": order_id, "status": "delivered"}, 4000)
        return {"ok": True, "override": True}

    raise AppError(400, "Action inconnue.", "BAD_ACTION")
