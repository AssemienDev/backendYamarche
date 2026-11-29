"""Portage de api/_lib/orderCancel.js."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.pricing.referral import points_entry
from app.services.pricing.stock_restore import product_restore_patch, restore_map

CLIENT_CANCELLABLE = ["pending"]


def plan_cancellation(order, uid, products, promo) -> dict[str, Any]:
    now = int(datetime.now().timestamp() * 1000)
    paid = order.get("paymentStatus") == "paid"
    order_patch: dict[str, Any] = {
        "status": "cancelled",
        "cancelledBy": "client",
        "cancelledAt": now,
        "statusHistory": [{"status": "cancelled", "at": now}],
    }
    if paid:
        order_patch["paymentStatus"] = "refunded"

    product_patches = []
    if order.get("stockReserved") and not order.get("stockRestored"):
        back = restore_map(order.get("items"))
        for pid, restores in back.items():
            data = products.get(pid) if isinstance(products, dict) else None
            if not data:
                continue
            patch = product_restore_patch(data, restores)
            if patch:
                product_patches.append({"id": pid, "patch": patch})
        order_patch["stockRestored"] = True

    sales: dict[str, int] = {}
    for item in order.get("items") or []:
        if item.get("id"):
            pid = item["id"]
            sales[pid] = sales.get(pid, 0) + (item.get("qty") or 0)

    promo_patch = None
    if order.get("promoCode") and not order.get("promoRestored"):
        if promo is not None:
            promo_patch = {
                "usesCount": max(0, (promo.get("usesCount") or 0) - 1),
                "usedBy_remove": uid,
            }
        order_patch["promoRestored"] = True

    user_patch: dict[str, Any] = {}
    history_entry = None
    if (order.get("pointsUsed") or 0) > 0:
        user_patch["points"] = order["pointsUsed"]
        history_entry = points_entry(
            type_="refund",
            points=order["pointsUsed"],
            label=f"Commande #{str(order.get('id', ''))[:8].upper()} annulée",
            order_id=order.get("id"),
        )

    reset_referral = (order.get("referralDiscount") or 0) > 0

    return {
        "orderPatch": order_patch,
        "productPatches": product_patches,
        "sales": sales,
        "promoPatch": promo_patch,
        "userPatch": user_patch,
        "historyEntry": history_entry,
        "resetReferral": reset_referral,
        "paid": paid,
    }