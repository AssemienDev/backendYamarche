"""Notification + push à chaque étape de commande (PostgreSQL/Neon)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session_factory
from app.core.service_account import get_service_account
from app.repositories.commerce import OrderRepository
from app.repositories.live import NotificationRepository, PushTokenRepository

COPY = {
    "pending": lambda oid: ("Commande reçue", f"Nous avons bien reçu votre commande #{oid}. Yâmarché la confirme très vite."),
    "confirmed": lambda oid: ("Commande confirmée", f"Votre commande #{oid} a été confirmée par Yâmarché."),
    "ready": lambda oid: ("Commande prête", f"Votre commande #{oid} est préparée."),
    "delivering": lambda oid: ("Commande en route", f"Votre commande #{oid} est en cours de livraison."),
    "delivered": lambda oid: ("Commande livrée", f"Votre commande #{oid} a été livrée. Bon appétit !"),
    "cancelled": lambda oid: ("Commande annulée", f"Votre commande #{oid} a été annulée."),
    "payment_confirmed": lambda oid: ("Paiement confirmé", f"Nous avons bien reçu le paiement de votre commande #{oid}. Merci !"),
}

NOTIFIABLE_STATUSES = [s for s in COPY if s != "payment_confirmed"]


def short_id(order_id: str) -> str:
    return str(order_id or "")[:8].upper()


def _is_real_uid(uid: Any) -> bool:
    return bool(uid) and uid != "guest"


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[tuple[AsyncSession, bool]]:
    if session is not None:
        yield session, False
        return
    async with get_session_factory()() as ephemeral:
        yield ephemeral, True


async def _send_one(token: str, data: dict[str, Any], sa) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"https://fcm.googleapis.com/v1/projects/{sa.project_id}/messages:send",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {await sa.access_token()}"},
                json={"message": {"token": token, "data": data, "webpush": {"headers": {"Urgency": "high", "TTL": "86400"}}}},
            )
        if response.status_code == 200:
            return {"ok": True}
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        code = None
        for d in body.get("error", {}).get("details") or []:
            if isinstance(d, dict) and d.get("errorCode"):
                code = d["errorCode"]
        reason = str(body.get("error", {}).get("message", ""))[:200]
        dead = (
            response.status_code == 404
            or code == "UNREGISTERED"
            or code == "SENDER_ID_MISMATCH"
            or (response.status_code == 400 and "registration token" in reason.lower())
        )
        return {"ok": False, "dead": dead, "status": response.status_code, "code": code, "reason": reason}
    except Exception:
        return {"ok": False, "dead": False}


async def push_order_status(
    order_id: str,
    status: str,
    user_id: str | None = None,
    session: AsyncSession | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    # Compat : certains appelants passent `userId` (camelCase) via le dict d'args.
    if not user_id:
        user_id = kwargs.get("userId")
    copy = COPY.get(status)
    if not copy:
        return {"skipped": "statut sans notification"}

    live_sa = await get_service_account("live")
    if not live_sa:
        return {"skipped": "push non configuré"}

    oid = short_id(order_id)
    title, desc = copy(oid)
    notification_id = f"order-{order_id}-{status}"

    async with _session_scope(session) as (sess, own):
        if not user_id:
            order = await OrderRepository(sess).get_dict(order_id)
            user_id = (order or {}).get("userId")
        if not _is_real_uid(user_id):
            return {"skipped": "client sans compte"}

        notifications = NotificationRepository(sess)
        if await notifications.get(notification_id) is not None:
            return {"skipped": "déjà notifié"}
        now = datetime.now(UTC)
        try:
            await notifications.create_dict(
                {
                    "audience": "users",
                    "recipientIds": [user_id],
                    "type": "order",
                    "createdBy": "system",
                    "title": title,
                    "desc": desc,
                    "meta": {"orderId": order_id, "status": status},
                    "readBy": [],
                    "createdAt": now,
                    "pushedAt": now,
                },
                notification_id,
            )
            await sess.flush()
            if own:
                await sess.commit()
        except Exception:
            await sess.rollback()
            return {"skipped": "erreur"}

        tokens_repo = PushTokenRepository(sess)
        token_objs = await tokens_repo.list_for_users([str(user_id)], limit=20)
        tokens = list(dict.fromkeys(obj.token for obj in token_objs if obj.token))[:20]
        if not tokens:
            return {"sent": 0, "devices": 0}

        data = {"title": title, "body": desc, "url": f"/?open=orders:{order_id}", "tag": f"order-{order_id}-{status}", "type": "order"}
        sent = 0
        failed = 0
        for token in tokens:
            r = await _send_one(token, data, live_sa)
            if r.get("ok"):
                sent += 1
            else:
                failed += 1
                if r.get("dead"):
                    await tokens_repo.delete(token)
        if own:
            await sess.commit()
        return {"sent": sent, "failed": failed, "devices": len(tokens)}


async def push_order_status_safe(args: dict[str, Any], timeout_ms: int = 6000) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(push_order_status(**args), timeout=timeout_ms / 1000)
    except TimeoutError:
        return {"skipped": "délai dépassé"}
    except Exception:
        return {"skipped": "erreur"}
