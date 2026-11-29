"""Portage de src/lib/referral.js."""

from __future__ import annotations

import random
import re
import time

REFERRAL_DEFAULTS = {"pointsPerReferral": 50, "pointValue": 10, "filleulDiscountPercent": 10}


def referral_config(settings):
    return {**REFERRAL_DEFAULTS, **(settings.get("referral") or {})}


def make_referral_code(name):
    base = re.sub(r":[a-z][a-z0-9_]{1,19}:", "", str(name or "YAM"))
    base = base.encode("ascii", "ignore").decode().upper()
    base = "".join(ch for ch in base if ch.isalpha())[:3].ljust(3, "Y")
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    suffix = "".join(random.choice(alphabet) for _ in range(4))
    return f"{base}-{suffix}"


def points_entry(*, type_, points, label, order_id=None):
    return {
        "id": f"{int(time.time() * 1000)}-{random.randrange(0, 1_000_000)}",
        "type": type_,
        "points": points,
        "label": label,
        "orderId": order_id,
        "at": int(time.time() * 1000),
    }


def max_points_usable(points=0, subtotal=0, other_discount=0, min_order=0, point_value=1):
    room = max(0, int(subtotal) - int(other_discount) - int(min_order))
    if point_value <= 0:
        return 0
    return max(0, min(points or 0, room // point_value))


def filleul_discount(user_doc, subtotal, percent):
    if not user_doc or user_doc.get("referredBy") is None or user_doc.get("referralDiscountUsed"):
        return 0
    if user_doc.get("referredBy") == user_doc.get("id"):
        return 0
    return min(max(0, round(int(subtotal) * (float(percent) or 0) / 100)), max(0, int(subtotal)))