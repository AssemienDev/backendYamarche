"""Portage de api/_lib/orderPush.js : notification + push à chaque étape de commande."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.firestore_rest import get_firestore
from app.core.service_account import get_service_account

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


async def push_order_status(order_id: str, status: str, user_id: str | None = None) -> dict[str, Any]:
    copy = COPY.get(status)
    if not copy:
        return {"skipped": "statut sans notification"}

    core_sa = await get_service_account("core")
    live_sa = await get_service_account("live")
    if not core_sa or not live_sa:
        return {"skipped": "push non configuré"}

    if not user_id:
        db = await get_firestore("core")
        order = await db.get_document(f"orders/{order_id}")
        user_id = (order or {}).get("userId")
    if not _is_real_uid(user_id):
        return {"skipped": "client sans compte"}

    oid = short_id(order_id)
    title, desc = copy(oid)
    notification_id = f"order-{order_id}-{status}"
    live_db = await get_firestore("live")

    created = False
    try:
        async def work(tx):
            existing = await tx.get(f"notifications/{notification_id}")
            if existing is not None:
                return False
            tx.create(f"notifications/{notification_id}", {
                "audience": "users",
                "recipientIds": [user_id],
                "type": "order",
                "createdBy": "system",
                "title": title,
                "desc": desc,
                "meta": {"orderId": order_id, "status": status},
                "readBy": [],
                "createdAt": datetime.now(UTC),
                "pushedAt": datetime.now(UTC),
            })
            return True

        created = await live_db.run_transaction(work)
    except Exception:
        return {"skipped": "erreur"}

    if not created:
        return {"skipped": "déjà notifié"}

    tokens_docs = await live_db.query_in("pushTokens", "userId", [user_id], limit=20)
    tokens = [t for t in {d.get("token") for d in (tokens_docs or []) if d.get("token")} if isinstance(t, str)]
    tokens = tokens[:20]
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
                await live_db.delete_document(f"pushTokens/{token}")
    return {"sent": sent, "failed": failed, "devices": len(tokens)}


async def push_order_status_safe(args: dict[str, Any], timeout_ms: int = 6000) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(push_order_status(**args), timeout=timeout_ms / 1000)
    except TimeoutError:
        return {"skipped": "délai dépassé"}
    except Exception:
        return {"skipped": "erreur"}