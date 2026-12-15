"""Gestion des retours : toutes les écritures sont serveur-side (PostgreSQL)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, has_module_access
from app.repositories.commerce import OrderRepository, ReturnRepository
from app.repositories.users import UserRepository
from app.services.notify import create_notification

router = APIRouter()
_limiter = RateLimiter()
logger = logging.getLogger("yamarche.returns")

RETURN_WINDOW_HOURS = 24
DETAILS_MAX = 1000
NOTE_MAX = 300
ATTACHMENTS_MAX = 4
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

REQUESTED = "requested"
OFFERED = "offered"
APPROVED = "approved"
PICKUP = "pickup"
RECEIVED = "received"
REFUNDED = "refunded"
REJECTED = "rejected"
CANCELLED = "cancelled"


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _money(value: Any) -> str:
    return f"{int(value or 0):,} FCFA".replace(",", " ")


def _short(identifier: Any) -> str:
    return str(identifier or "")[:8].upper()


def _is_real_uid(uid: Any) -> bool:
    return bool(uid) and uid != "guest"


def _pickup_fee(order: dict[str, Any]) -> int:
    return max(0, round(float(order.get("deliveryFee") or 0)))


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _delivered_ms(order: dict[str, Any]) -> int:
    delivered_at = _parse_dt(order.get("deliveredAt"))
    if delivered_at is not None:
        return int(delivered_at.timestamp() * 1000)
    history = order.get("statusHistory")
    if isinstance(history, list):
        for entry in reversed(history):
            if isinstance(entry, dict) and entry.get("status") == "delivered" and isinstance(entry.get("at"), (int, float)):
                return int(entry["at"])
    updated = _parse_dt(order.get("statusUpdatedAt"))
    if updated is not None:
        return int(updated.timestamp() * 1000)
    return 0


def _is_paid(order: dict[str, Any]) -> bool:
    return order.get("paymentStatus") == "paid" or (
        not order.get("paymentStatus") and order.get("status") == "delivered"
    )


def _eligibility(order: dict[str, Any] | None, existing: dict[str, Any] | None) -> tuple[bool, str]:
    if not order or order.get("status") not in ("delivering", "delivered"):
        return False, "Avant l’expédition, vous pouvez annuler la commande. Le retour est possible une fois la commande en livraison."
    if existing is not None:
        return False, "Une demande existe déjà pour cette commande."
    if not _is_paid(order) or order.get("paymentStatus") == "refunded":
        return False, "Cette commande n’est pas payée ou déjà remboursée."
    if order.get("status") == "delivered":
        at = _delivered_ms(order)
        if at:
            left = RETURN_WINDOW_HOURS - (datetime.now(UTC).timestamp() * 1000 - at) / 3_600_000
            if left <= 0:
                return False, f"Le délai de {RETURN_WINDOW_HOURS} h après la livraison est dépassé. Contactez le support."
            return True, ""
    return True, ""


def _refund_estimate(order: dict[str, Any], picked: Any) -> int:
    items = order.get("items")
    if not isinstance(items, list):
        return 0
    selections = picked if isinstance(picked, list) else []

    def qty(index: int, item_max: int) -> int:
        raw = selections[index] if index < len(selections) else 0
        try:
            return max(0, min(int(raw), item_max))
        except (TypeError, ValueError):
            return 0

    items_total = sum(float(i.get("price") or 0) * int(i.get("qty") or 0) for i in items if isinstance(i, dict))
    selected = sum(float(i.get("price") or 0) * qty(k, int(i.get("qty") or 0)) for k, i in enumerate(items) if isinstance(i, dict))
    if selected <= 0 or items_total <= 0:
        return 0
    all_returned = all(qty(k, int(i.get("qty") or 0)) >= int(i.get("qty") or 0) for k, i in enumerate(items) if isinstance(i, dict))
    if all_returned:
        return max(0, round(float(order.get("total") or 0)))
    ratio = max(0.0, 1 - float(order.get("discount") or 0) / items_total)
    prep = sum(
        float(i.get("prepFee") or 0) * qty(k, int(i.get("qty") or 0))
        for k, i in enumerate(items)
        if isinstance(i, dict) and i.get("prep")
    )
    return min(max(0, round(float(order.get("total") or 0))), round(selected * ratio) + round(prep))


def _return_items(order: dict[str, Any], picked: Any) -> list[dict[str, Any]]:
    raw_items = order.get("items")
    items: list[Any] = raw_items if isinstance(raw_items, list) else []
    selections = picked if isinstance(picked, list) else []
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        raw = selections[index] if index < len(selections) else 0
        try:
            q = max(0, min(int(raw), int(item.get("qty") or 0)))
        except (TypeError, ValueError):
            q = 0
        if q > 0:
            out.append(
                {
                    "name": str(item.get("name") or "")[:120],
                    "qty": q,
                    "price": item.get("price") or 0,
                    "sizeLabel": str(item.get("sizeLabel") or "")[:40],
                }
            )
    return out


async def _require_staff(session: AsyncSession, user: AuthUser, modules: list[str]) -> tuple[dict[str, Any], str]:
    user_doc = await UserRepository(session).get_dict(user.uid)
    if (
        not user_doc
        or user_doc.get("status") != "active"
        or user_doc.get("role") not in ("vendeur", "admin")
        or not has_module_access(user_doc, modules)
    ):
        raise AppError(403, "Réservé à l’équipe Yâmarché.", "FORBIDDEN")
    return user_doc, str(user_doc.get("displayName") or "staff")


async def _notify_client(ret: dict[str, Any], title: str, desc: str, created_by: str) -> None:
    if not _is_real_uid(ret.get("userId")):
        return
    try:
        await create_notification(
            audience="users",
            recipients=[str(ret["userId"])],
            ntype="order",
            title=title,
            desc=desc,
            created_by=created_by,
            meta={"orderId": ret.get("orderId")},
        )
    except Exception as exc:
        logger.warning("notification retour client échouée : %s", exc)


async def _notify_staff_return(title: str, desc: str, order_id: str, created_by: str) -> None:
    try:
        await create_notification(
            audience="staff",
            ntype="return",
            title=title,
            desc=desc,
            created_by=created_by,
            meta={"orderId": order_id},
        )
    except Exception as exc:
        logger.warning("notification retour staff échouée : %s", exc)


@router.post("/returns")
async def request_return(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"returns:{user.uid}", 10, 60_000):
        raise AppError(429, "Trop de demandes, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")

    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")

    users = UserRepository(session)
    orders = OrderRepository(session)
    returns = ReturnRepository(session)
    user_doc = await users.get_dict(user.uid)
    if (
        not user_doc
        or user_doc.get("status") != "active"
        or (user_doc.get("role") not in ("vendeur", "admin") and user_doc.get("whitelisted") is not True)
    ):
        raise AppError(403, "Compte non autorisé à demander un retour.", "FORBIDDEN")

    order = await orders.get_dict(order_id)
    if order and order.get("userId") != user.uid:
        raise AppError(403, "Commande non autorisée.", "FORBIDDEN")
    existing = await returns.get_dict(order_id)
    ok, reason = _eligibility(order, existing)
    if not ok or order is None:
        raise AppError(400, reason or "Commande invalide.", "INVALID")

    items = _return_items(order, body.get("picked"))
    if not items:
        raise AppError(400, "Choisissez au moins un article à retourner.", "INVALID")
    reason_text = _clip(body.get("reason"), 80)
    if not reason_text:
        raise AppError(400, "Indiquez le motif du retour.", "INVALID")
    amount = _refund_estimate(order, body.get("picked"))
    if amount <= 0:
        raise AppError(400, "Montant à rembourser invalide.", "INVALID")

    files: list[dict[str, str]] = []
    raw_files = body.get("attachments")
    if isinstance(raw_files, list):
        for item in raw_files[:ATTACHMENTS_MAX]:
            if isinstance(item, dict):
                public_id = item.get("publicId")
                ftype = item.get("type")
                if isinstance(public_id, str) and ID_RE.fullmatch(public_id) and ftype in ("image", "video"):
                    files.append(
                        {"publicId": public_id, "type": ftype, "format": str(item.get("format") or "")[:20]}
                    )

    customer_name = str(user_doc.get("legalName") or user_doc.get("displayName") or "Client")[:120]
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "orderId": order_id,
        "userId": user.uid,
        "customerName": customer_name,
        "phone": str(order.get("phone") or "")[:25],
        "paymentMethod": str(order.get("paymentMethod") or "")[:40],
        "orderTotal": order.get("total") or 0,
        "pickupFee": _pickup_fee(order),
        "items": items,
        "amount": amount,
        "reason": reason_text,
        "details": _clip(body.get("details"), DETAILS_MAX),
        "status": REQUESTED,
        "createdAt": now,
        "updatedAt": now,
    }
    if files:
        payload["attachments"] = files

    try:
        if await returns.get(order_id) is not None:
            raise AppError(409, "Une demande existe déjà pour cette commande.", "DUPLICATE")
        await returns.create_dict(payload, order_id)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(409, "Une demande existe déjà pour cette commande.", "DUPLICATE") from exc

    await _notify_staff_return(
        "Nouvelle demande de retour",
        f"{customer_name} · commande #{_short(order_id)} · {_money(amount)}",
        order_id,
        user.uid,
    )
    return {"ok": True, "returnId": order_id, "amount": amount, "status": REQUESTED}


@router.patch("/returns/{return_id}")
async def update_return(
    request: Request,
    return_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"returns-action:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not ID_RE.fullmatch(return_id):
        raise AppError(400, "Retour invalide.", "BAD_REQUEST")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    action = body.get("action")

    returns = ReturnRepository(session)
    orders = OrderRepository(session)
    ret = await returns.get_dict(return_id)
    if ret is None:
        raise AppError(404, "Demande introuvable.", "NOT_FOUND")

    by = user.uid
    staff_actions = {"review", "pickup", "received", "refund"}
    if action in staff_actions:
        _, by = await _require_staff(session, user, ["retours", "commandes"])
    elif ret.get("userId") != user.uid:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")

    now = datetime.now(UTC)
    patch: dict[str, Any] = {"updatedAt": now}
    client_title = ""
    client_desc = ""
    staff_title: tuple[str, str] | None = None

    if action == "review":
        if ret.get("status") != REQUESTED:
            raise AppError(400, "Cette demande a déjà été traitée.", "INVALID")
        approve = body.get("approve") is True
        note = _clip(body.get("note"), NOTE_MAX)
        if not approve and not note:
            raise AppError(400, "Indiquez le motif du refus.", "INVALID")
        order_total = float(ret.get("orderTotal") or 0)
        raw_amount = body.get("amount", ret.get("amount")) or 0
        try:
            final = max(0, round(float(raw_amount)))
        except (TypeError, ValueError) as exc:
            raise AppError(400, "Montant à rembourser invalide.", "INVALID") from exc
        if approve:
            final = min(final, round(order_total) if order_total else final)
        if approve and final <= 0:
            raise AppError(400, "Montant à rembourser invalide.", "INVALID")
        fee = float(ret.get("pickupFee") or 0) if ret.get("pickupFee") is not None else 0
        if approve and fee > 0 and final <= fee:
            raise AppError(400, f"Le montant à rembourser doit dépasser les frais de récupération ({_money(fee)}).", "INVALID")

        next_status = REJECTED if not approve else (OFFERED if fee > 0 else APPROVED)
        patch.update(
            {
                "status": next_status,
                "staffNote": note,
                "reviewedBy": by,
                "reviewedAt": now,
            }
        )
        if approve:
            patch["amount"] = final
        if approve and ret.get("pickupFee") is not None and fee == 0:
            patch["pickupFeeCharged"] = 0

        oid = _short(ret.get("orderId"))
        if not approve:
            client_title = "Retour refusé"
            client_desc = f"Votre demande pour la commande #{oid} a été refusée : {note}"
        elif next_status == OFFERED:
            client_title = "Retour accepté : frais de récupération à confirmer"
            client_desc = (
                f"Commande #{oid} : un livreur peut récupérer le colis pour {_money(fee)}, "
                f"déduits de votre remboursement ({_money(final)} → {_money(final - fee)}). Confirmez dans votre commande."
            )
        else:
            client_title = "Retour accepté"
            client_desc = f"Votre demande pour la commande #{oid} est acceptée. Remboursement prévu : {_money(final)}."

    elif action == "respond":
        if ret.get("status") != OFFERED:
            raise AppError(400, "Aucune proposition en attente pour ce retour.", "INVALID")
        accept = body.get("accept") is True
        patch["status"] = APPROVED if accept else CANCELLED
        patch["clientRespondedAt"] = now
        if accept:
            patch["pickupFeeCharged"] = float(ret.get("pickupFee") or 0)
        staff_title = (
            "Frais de récupération acceptés" if accept else "Retour retiré par le client",
            f"{ret.get('customerName') or 'Un client'} · commande #{_short(ret.get('orderId'))}"
            + (" · envoyer un livreur" if accept else ""),
        )

    elif action == "cancel":
        if ret.get("status") not in (REQUESTED, OFFERED):
            raise AppError(400, "Cette demande ne peut plus être annulée.", "INVALID")
        patch["status"] = CANCELLED

    elif action == "pickup":
        if ret.get("status") != APPROVED:
            raise AppError(400, "Le client doit d’abord accepter la récupération.", "INVALID")
        patch.update({"status": PICKUP, "pickupStartedAt": now, "pickupStartedBy": by})
        client_title = "Un livreur vient récupérer votre colis"
        client_desc = (
            f"Retour de la commande #{_short(ret.get('orderId'))} : le livreur est en route, "
            "gardez votre téléphone à portée."
        )

    elif action == "received":
        if ret.get("status") not in (APPROVED, PICKUP):
            raise AppError(400, "La demande doit d’abord être acceptée par le client.", "INVALID")
        patch.update({"status": RECEIVED, "receivedAt": now, "receivedBy": by})
        client_title = "Colis récupéré"
        client_desc = (
            f"Le retour de la commande #{_short(ret.get('orderId'))} a bien été récupéré. Votre remboursement arrive."
        )

    elif action == "refund":
        allowed = (RECEIVED,) if ret.get("pickupFee") is not None else (APPROVED, RECEIVED)
        if ret.get("status") not in allowed:
            raise AppError(
                400,
                "Le produit doit être récupéré avant de décaisser."
                if ret.get("pickupFee") is not None
                else "Le retour doit être accepté avant de décaisser.",
                "INVALID",
            )
        fee = float(ret.get("pickupFeeCharged") or 0)
        amount = max(0, round(float(ret.get("amount") or 0) - fee))
        if amount <= 0:
            raise AppError(400, "Montant à rembourser invalide.", "INVALID")
        full = float(ret.get("amount") or 0) >= float(ret.get("orderTotal") or 0)
        method = _clip(body.get("method"), 40)
        ref = _clip(body.get("ref"), 60)
        extra: dict[str, Any] = {}
        if method:
            extra["refundMethod"] = method
        if ref:
            extra["refundRef"] = ref

        order_id = str(ret.get("orderId") or "")
        if not ID_RE.fullmatch(order_id):
            raise AppError(400, "Commande associée invalide.", "INVALID")

        await returns.update_dict(
            return_id,
            {
                "status": REFUNDED,
                "refundNet": amount,
                "refundPaidAt": now,
                "refundPaidBy": by,
                "updatedAt": now,
                **extra,
            },
        )
        order_patch: dict[str, Any] = {
            "refundAmount": amount,
            "refundPaidAt": now,
            "refundPaidBy": by,
            "returnStatus": REFUNDED,
            **extra,
        }
        if full:
            order_patch["paymentStatus"] = "refunded"
        await orders.update_dict(order_id, order_patch)
        await session.commit()
        if _is_real_uid(ret.get("userId")):
            suffix = f" (frais de récupération de {_money(fee)} déduits)" if fee > 0 else ""
            await _notify_client(
                ret,
                "Remboursement effectué",
                f"{_money(amount)} vous ont été remboursés pour la commande #{_short(order_id)}{suffix}.",
                by,
            )
        return {"ok": True, "status": REFUNDED, "amount": amount}

    else:
        raise AppError(400, "Action inconnue.", "INVALID")

    await returns.update_dict(return_id, patch)
    await session.commit()
    if staff_title:
        await _notify_staff_return(
            staff_title[0],
            staff_title[1],
            str(ret.get("orderId") or return_id),
            user.uid,
        )
    if client_title:
        await _notify_client(ret, client_title, client_desc, by)
    return {"ok": True, "status": patch["status"]}
