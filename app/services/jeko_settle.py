"""Portage de la logique settleOrder de api/jeko.js."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.firestore_rest import get_firestore
from app.core.jeko import judge_payment, parse_reference
from app.services.order_push import push_order_status_safe


def _short_id(order_id: str) -> str:
    return str(order_id or "")[:8].upper()


def _fcfa(n: Any) -> str:
    try:
        return f"{int(n):,} FCFA".replace(",", " ")
    except (TypeError, ValueError):
        return f"{n} FCFA"


async def notify_staff_once(notification_id: str, title: str, desc: str, order_id: str) -> None:
    try:
        live_db = await get_firestore("live")
        async def work(tx):
            existing = await tx.get(f"notifications/{notification_id}")
            if existing is not None:
                return False
            tx.create(f"notifications/{notification_id}", {
                "audience": "staff",
                "recipientIds": [],
                "type": "order",
                "createdBy": "system",
                "title": title,
                "desc": desc,
                "meta": {"orderId": order_id},
                "readBy": [],
                "createdAt": datetime.now(UTC),
            })
            return True
        await live_db.run_transaction(work)
    except Exception:
        pass


async def settle_order(order_id: str, request: dict[str, Any]) -> dict[str, Any]:
    db = await get_firestore("core")
    order = await db.get_document(f"orders/{order_id}")
    if not order:
        return {"state": "unknown_order"}

    parsed_ref = parse_reference(request.get("reference"))
    if parsed_ref is not None and parsed_ref.get("orderId") != order_id:
        return {"state": "mismatch", "why": "référence", "order": order}

    verdict = judge_payment(request, order)
    is_current = str(order.get("jekoPaymentRequestId")) == str(request.get("id"))

    if verdict["state"] == "failed":
        if is_current and order.get("paymentStatus") != "paid":
            import contextlib

            with contextlib.suppress(Exception):
                await db.run_transaction(lambda tx: tx.update(f"orders/{order_id}", {"jekoStatus": "error", "jekoCheckedAt": datetime.now(UTC)}))
        return {"state": "failed", "order": order}
    if verdict["state"] == "pending":
        return {"state": "pending", "order": order}
    if verdict["state"] == "mismatch":
        return {"state": "mismatch", "why": verdict.get("why"), "order": order}

    tx_id = verdict.get("transactionId")
    if order.get("paymentStatus") == "paid" or (order.get("paymentStatus") == "refunded" and order.get("jekoTransactionId")):
        duplicate = bool(tx_id) and bool(order.get("jekoTransactionId")) and order.get("jekoTransactionId") != tx_id
        return {"state": "duplicate" if duplicate else "already", "order": order, "txId": tx_id}

    common = {
        "paidAt": datetime.now(UTC),
        "paidBy": "jeko",
        "paymentRef": tx_id or str(request.get("id")),
        "jekoStatus": "success",
        "jekoTransactionId": tx_id,
        "jekoPaymentRequestId": str(request.get("id")),
        "jekoCheckedAt": datetime.now(UTC),
    }

    if order.get("status") == "cancelled" or order.get("paymentStatus") == "refunded":
        async def work_cancelled(tx):
            tx.update(f"orders/{order_id}", {**common, "paymentStatus": "refunded", "paymentAfterCancel": True})
        await db.run_transaction(work_cancelled)
        await notify_staff_once(
            f"jeko-late-{order_id}",
            "Paiement reçu sur commande annulée",
            f"#{_short_id(order_id)} · {_fcfa(order.get('total'))} : à rembourser au client.",
            order_id,
        )
        return {"state": "paid_after_cancel", "order": order, "txId": tx_id}

    async def work_paid(tx):
        tx.update(f"orders/{order_id}", {**common, "paymentStatus": "paid"})
    await db.run_transaction(work_paid)

    await notify_staff_once(
        f"jeko-paid-{order_id}",
        "Paiement Jèko reçu",
        f"#{_short_id(order_id)} · {_fcfa(order.get('total'))} : payé et vérifié automatiquement.",
        order_id,
    )
    await push_order_status_safe({"orderId": order_id, "status": "payment_confirmed", "userId": order.get("userId")}, 4000)
    return {"state": "paid", "order": order, "txId": tx_id}