"""Paiements Jèko : initiation, statut et webhook (PostgreSQL/Neon)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.jeko import (
    build_reference,
    create_payment_link,
    create_payment_request,
    get_payment_link,
    get_payment_request,
    jeko_config,
    parse_reference,
    to_cents,
    verify_signature,
)
from app.core.rate_limit import RateLimiter
from app.core.security import current_user
from app.repositories.commerce import JekoLinkRepository, OrderRepository, SettingsRepository
from app.services.jeko_settle import notify_staff_once, settle_order

router = APIRouter()
_limiter = RateLimiter()

ORDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{4,64}")


def _session_orders(session: AsyncSession) -> OrderRepository:
    return OrderRepository(session)


async def _handle_webhook(request: Request, raw: bytes, session: AsyncSession) -> dict[str, Any]:
    cfg = jeko_config()
    if not cfg.webhook_secret:
        raise AppError(503, "Webhook non configuré.", "JEKO_CONFIG")
    signature = request.headers.get("jeko-signature")
    raw_text = raw.decode("utf-8")
    if not verify_signature(raw_text, signature, cfg.webhook_secret):
        raise AppError(401, "Signature invalide.", "JEKO_SIGNATURE")
    try:
        body = json.loads(raw_text)
    except json.JSONDecodeError:
        raise AppError(400, "Corps invalide.", "INVALID") from None

    event = request.headers.get("jeko-event") or ""
    if (event and event != "TRANSACTION_COMPLETED") or body.get("transactionType") != "payment" or body.get("status") != "success":
        return {"ok": True, "ignored": True}

    request_id = body.get("transactionDetails", {}).get("id")
    link_id = body.get("transactionDetails", {}).get("paymentLinkId")
    parsed = parse_reference(body.get("transactionDetails", {}).get("reference"))
    if not parsed and not link_id:
        return {"ok": True, "ignored": True}
    if parsed and not request_id:
        return {"ok": True, "ignored": True}

    # Paiement par lien
    if not parsed:
        mapping = await JekoLinkRepository(session).get_dict(link_id)
        if not (mapping and mapping.get("orderId")):
            return {"ok": True, "ignored": True}
        hook_store = str(body.get("storeId") or body.get("transactionDetails", {}).get("storeId") or "")
        if hook_store and hook_store != cfg.store_id:
            return {"ok": True, "ignored": True}
        try:
            link = await get_payment_link(link_id)
        except AppError:
            link = None
        if link is not None and link.get("amount", {}).get("amount") is not None and int(link["amount"]["amount"]) != int(mapping.get("amountCents") or 0):  # type: ignore[arg-type]
            await notify_staff_once(
                f"jeko-mismatch-{mapping['orderId']}",
                "Paiement Jèko à vérifier",
                f"#{str(mapping['orderId'])[:8].upper()} : le montant du lien Jèko ne correspond pas à la commande. Vérifier dans le tableau de bord Jèko avant d'encaisser.",
                mapping["orderId"],
                session=session,
            )
            await session.commit()
            return {"ok": True, "state": "mismatch"}
        hook_amount = body.get("amount")
        if isinstance(hook_amount, dict) and hook_amount.get("amount") is not None:
            paid_cents = int(hook_amount["amount"])
        else:
            paid_cents = int(mapping.get("amountCents") or 0)
        outcome = await settle_order(
            mapping["orderId"],
            {
                "id": link_id,
                "status": "success",
                "reference": build_reference(mapping["orderId"], 0),
                "transaction": {"id": body.get("id"), "amount": {"amount": paid_cents}},
            },
            session=session,
        )
        await session.commit()
        return {"ok": True, "state": outcome.get("state")}

    # Paiement par demande
    jeko_request = await get_payment_request(request_id)
    outcome = await settle_order(parsed["orderId"], jeko_request, session=session)
    await session.commit()
    return {"ok": True, "state": outcome.get("state")}


async def _handle_pay(session: AsyncSession, uid: str, body: dict[str, Any]) -> dict[str, Any]:
    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "INVALID")
    cfg = jeko_config()
    if not cfg.ready:
        raise AppError(503, "Paiement indisponible pour le moment. Contactez le support Yâmarché.", "JEKO_CONFIG")

    orders = _session_orders(session)
    settings = await SettingsRepository(session).get_data("app")
    methods = _resolve_payment_methods(settings)

    order = await orders.get_dict(order_id)
    if not order or order.get("userId") != uid:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("paymentStatus") == "paid":
        return {"paid": True}
    if order.get("paymentStatus") == "refunded" or order.get("status") == "cancelled":
        raise AppError(409, "Cette commande ne peut plus être payée.", "CLOSED")
    asked = body.get("method") if isinstance(body.get("method"), str) else order.get("paymentMethod")
    method = next((m for m in methods if m.get("id") == asked), None)
    if not method or method.get("enabled") is False or not _is_jeko_method(method.get("id")):
        raise AppError(400, "Moyen de paiement indisponible.", "PAYMENT")
    if float(method.get("fee") or 0) != float(order.get("paymentFee") or 0):
        raise AppError(400, "Ce moyen de paiement a des frais différents : refaites la commande avec ce moyen.", "PAYMENT")
    if not (float(order.get("total") or 0) > 0):
        raise AppError(400, "Montant de commande invalide.", "INVALID")

    attempt = int(order.get("jekoAttempts") or 0) + 1
    await orders.update_dict(order_id, {"jekoAttempts": attempt})
    await session.commit()

    # Moyen « online » : lien de paiement à usage unique, le client choisit son opérateur sur la page Jèko.
    if _is_link_method(method.get("id")):
        return await _pay_by_link(session, uid, order_id, order, method.get("id"))

    # Réutiliser une tentative récente
    if order.get("jekoPaymentRequestId"):
        try:
            prev = await get_payment_request(order["jekoPaymentRequestId"])
        except AppError:
            prev = None
        if prev:
            outcome = await settle_order(order_id, prev, session=session)
            await session.commit()
            if outcome.get("state") in ("paid", "already"):
                return {"paid": True}
            started = int(order.get("jekoStartedAtMs") or 0)
            fresh = (datetime.now().timestamp() * 1000) - started < 8 * 60 * 1000
            if prev.get("status") == "pending" and fresh and order.get("jekoMethod") == method.get("id") and order.get("jekoRedirectUrl"):
                return {"paid": False, "redirectUrl": order["jekoRedirectUrl"]}

    # Nouvelle demande de paiement chez Jèko.
    base = f"{jeko_config().app_url}/paiement/retour?order={order_id}"
    created = await create_payment_request(
        order_id=order_id,
        attempt=attempt,
        amount_fcfa=float(order.get("total") or 0),
        method=method.get("id"),
        success_url=f"{base}&status=success",
        error_url=f"{base}&status=error",
    )
    await orders.update_dict(
        order_id,
        {
            "paymentMethod": method.get("id"),
            "jekoPaymentRequestId": created["id"],
            "jekoReference": created["reference"],
            "jekoRedirectUrl": created["redirectUrl"],
            "jekoMethod": method.get("id"),
            "jekoStatus": "pending",
            "jekoStartedAtMs": int(datetime.now().timestamp() * 1000),
        },
    )
    await session.commit()
    return {"paid": False, "redirectUrl": created["redirectUrl"]}


async def _pay_by_link(session: AsyncSession, uid: str, order_id: str, order: dict[str, Any], method) -> dict[str, Any]:
    if order.get("jekoKind") == "link" and order.get("jekoPaymentRequestId") and order.get("jekoRedirectUrl"):
        try:
            prev = await get_payment_link(order["jekoPaymentRequestId"])
        except AppError:
            prev = None
        if prev and prev.get("canReceivePayments"):
            return {"paid": False, "redirectUrl": order["jekoRedirectUrl"]}
        if prev and (datetime.now().timestamp() * 1000) - int(order.get("jekoStartedAtMs") or 0) < 30 * 60 * 1000:
            raise AppError(409, "Votre paiement est en cours de vérification. Il sera confirmé automatiquement dans quelques instants.", "PENDING")
    created = await create_payment_link(order_id=order_id, amount_fcfa=float(order.get("total") or 0))
    orders = _session_orders(session)
    await JekoLinkRepository(session).create_dict(
        {"orderId": order_id, "userId": uid, "amountCents": to_cents(order.get("total")), "createdAt": datetime.now(UTC)},
        created["id"],
    )
    await orders.update_dict(
        order_id,
        {
            "paymentMethod": method,
            "jekoKind": "link",
            "jekoPaymentRequestId": created["id"],
            "jekoReference": None,
            "jekoRedirectUrl": created["link"],
            "jekoMethod": method,
            "jekoStatus": "pending",
            "jekoStartedAtMs": int(datetime.now().timestamp() * 1000),
        },
    )
    await session.commit()
    return {"paid": False, "redirectUrl": created["link"]}


async def _handle_status(session: AsyncSession, uid: str, body: dict[str, Any]) -> dict[str, Any]:
    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "INVALID")
    orders = _session_orders(session)
    order = await orders.get_dict(order_id)
    if not order or order.get("userId") != uid:
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    if order.get("paymentStatus") == "paid":
        return {"paid": True, "status": "paid"}
    if not order.get("jekoPaymentRequestId"):
        return {"paid": False, "status": "none"}
    if order.get("jekoKind") == "link":
        if order.get("paymentStatus") == "refunded" or order.get("status") == "cancelled":
            return {"paid": False, "status": "cancelled"}
        started = int(order.get("jekoStartedAtMs") or 0)
        if (datetime.now().timestamp() * 1000) - started > 30_000:
            try:
                link = await get_payment_link(order["jekoPaymentRequestId"])
            except AppError:
                link = None
            if link and link.get("allowMultiplePayments") is False and link.get("canReceivePayments") is False:
                await notify_staff_once(
                    f"jeko-linkused-{order_id}",
                    "Lien Jèko utilisé, paiement non confirmé",
                    f"#{str(order_id)[:8].upper()} · {_fcfa(order.get('total'))} : le lien de paiement n'est plus utilisable mais Jèko n'a pas confirmé (webhook). Vérifier dans le tableau de bord Jèko, puis utiliser « Encaisser » sur la commande.",
                    order_id,
                    session=session,
                )
                await session.commit()
                return {"paid": False, "status": "review"}
        return {"paid": False, "status": "pending"}
    request = await get_payment_request(order["jekoPaymentRequestId"])
    outcome = await settle_order(order_id, request, session=session)
    await session.commit()
    if outcome.get("state") in ("paid", "already"):
        return {"paid": True, "status": "paid"}
    if outcome.get("state") == "paid_after_cancel":
        return {"paid": False, "status": "cancelled"}
    if outcome.get("state") == "failed":
        return {"paid": False, "status": "failed"}
    if outcome.get("state") == "mismatch":
        return {"paid": False, "status": "review"}
    return {"paid": False, "status": "pending"}


def _resolve_payment_methods(settings):
    base = {"id": "online", "label": "Paiement en ligne", "kind": "mobile", "dot": "#E77E23", "enabled": True}
    saved = None
    methods = settings.get("paymentMethods") if isinstance(settings, dict) else None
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


def _is_jeko_method(method_id):
    return method_id == "online" or method_id in ["wave", "orange", "mtn", "moov", "djamo"]


def _fcfa(n) -> str:
    try:
        return f"{int(n):,} FCFA".replace(",", " ")
    except (TypeError, ValueError):
        return f"{n} FCFA"


def _is_link_method(method_id):
    return method_id == "online"


@router.post("/jeko")
async def jeko(request: Request, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    raw = await request.body()
    if request.headers.get("jeko-signature"):
        return await _handle_webhook(request, raw, session)

    user = await current_user(request.headers.get("authorization"))
    if not _limiter.allow(f"jeko:{user.uid}", 40, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    try:
        body = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError:
        raise AppError(400, "Requête invalide.", "INVALID") from None
    action = body.get("action")
    if action == "pay":
        return await _handle_pay(session, user.uid, body)
    if action == "status":
        return await _handle_status(session, user.uid, body)
    raise AppError(400, "Action invalide.", "INVALID")
