"""Logique settleOrder (confirmation de paiement Jèko) sur PostgreSQL/Neon."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session_factory
from app.core.jeko import judge_payment, parse_reference
from app.repositories.commerce import OrderRepository
from app.repositories.live import NotificationRepository
from app.services.order_push import push_order_status_safe


def _short_id(order_id: str) -> str:
    return str(order_id or "")[:8].upper()


def _fcfa(n: Any) -> str:
    try:
        return f"{int(n):,} FCFA".replace(",", " ")
    except (TypeError, ValueError):
        return f"{n} FCFA"


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[tuple[AsyncSession, bool]]:
    if session is not None:
        yield session, False
        return
    async with get_session_factory()() as ephemeral:
        yield ephemeral, True


async def notify_staff_once(
    notification_id: str,
    title: str,
    desc: str,
    order_id: str,
    session: AsyncSession | None = None,
) -> None:
    """Notification staff dédoublonnée par identifiant (best-effort)."""
    try:
        async with _session_scope(session) as (sess, own):
            repo = NotificationRepository(sess)
            if await repo.get(notification_id) is not None:
                return
            await repo.create_dict(
                {
                    "audience": "staff",
                    "recipientIds": [],
                    "type": "order",
                    "createdBy": "system",
                    "title": title,
                    "desc": desc,
                    "meta": {"orderId": order_id},
                    "readBy": [],
                    "createdAt": datetime.now(UTC),
                },
                notification_id,
            )
            await sess.flush()
            if own:
                await sess.commit()
    except Exception:
        pass


async def settle_order(
    order_id: str,
    request: dict[str, Any],
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    async with _session_scope(session) as (sess, own):
        orders = OrderRepository(sess)
        order = await orders.get_dict(order_id)
        if not order:
            return {"state": "unknown_order"}

        parsed_ref = parse_reference(request.get("reference"))
        if parsed_ref is not None and parsed_ref.get("orderId") != order_id:
            return {"state": "mismatch", "why": "référence", "order": order}

        verdict = judge_payment(request, order)
        is_current = str(order.get("jekoPaymentRequestId")) == str(request.get("id"))

        if verdict["state"] == "failed":
            if is_current and order.get("paymentStatus") != "paid":
                with contextlib.suppress(Exception):
                    await orders.update_dict(
                        order_id, {"jekoStatus": "error", "jekoCheckedAt": datetime.now(UTC)}
                    )
                    if own:
                        await sess.commit()
            return {"state": "failed", "order": order}
        if verdict["state"] == "pending":
            return {"state": "pending", "order": order}
        if verdict["state"] == "mismatch":
            return {"state": "mismatch", "why": verdict.get("why"), "order": order}

        tx_id = verdict.get("transactionId")
        if order.get("paymentStatus") == "paid" or (order.get("paymentStatus") == "refunded" and order.get("jekoTransactionId")):
            duplicate = bool(tx_id) and bool(order.get("jekoTransactionId")) and order.get("jekoTransactionId") != tx_id
            return {"state": "duplicate" if duplicate else "already", "order": order, "txId": tx_id}

        now = datetime.now(UTC)
        common = {
            "paidAt": now,
            "paidBy": "jeko",
            "paymentRef": tx_id or str(request.get("id")),
            "jekoStatus": "success",
            "jekoTransactionId": tx_id,
            "jekoPaymentRequestId": str(request.get("id")),
            "jekoCheckedAt": now,
        }

        if order.get("status") == "cancelled" or order.get("paymentStatus") == "refunded":
            await orders.update_dict(order_id, {**common, "paymentStatus": "refunded", "paymentAfterCancel": True})
            await sess.flush()
            if own:
                await sess.commit()
            await notify_staff_once(
                f"jeko-late-{order_id}",
                "Paiement reçu sur commande annulée",
                f"#{_short_id(order_id)} · {_fcfa(order.get('total'))} : à rembourser au client.",
                order_id,
                session=sess if not own else None,
            )
            if not own:
                await sess.commit()
            return {"state": "paid_after_cancel", "order": order, "txId": tx_id}

        await orders.update_dict(order_id, {**common, "paymentStatus": "paid"})
        await sess.flush()
        if own:
            await sess.commit()
        await notify_staff_once(
            f"jeko-paid-{order_id}",
            "Paiement Jèko reçu",
            f"#{_short_id(order_id)} · {_fcfa(order.get('total'))} : payé et vérifié automatiquement.",
            order_id,
            session=sess if not own else None,
        )
        if not own:
            await sess.commit()
        await push_order_status_safe({"orderId": order_id, "status": "payment_confirmed", "userId": order.get("userId")}, 4000)
        return {"state": "paid", "order": order, "txId": tx_id}
