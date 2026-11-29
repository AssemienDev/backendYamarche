"""Portage de src/lib/promos.js."""

from __future__ import annotations

from typing import Any


def _to_millis(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if hasattr(value, "timestamp"):
        # datetime
        try:
            return int(value.timestamp() * 1000)
        except Exception:
            pass
    if hasattr(value, "toMillis"):
        try:
            return int(value.toMillis())
        except Exception:
            pass
    if hasattr(value, "timestamp_ms"):
        return int(value.timestamp_ms)
    # dict with seconds/nanos
    if isinstance(value, dict) and "seconds" in value:
        seconds = int(value.get("seconds", 0))
        nanos = int(value.get("nanos", 0))
        return seconds * 1000 + nanos // 1_000_000
    return None


def random_chars(n: int) -> str:
    import secrets

    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))


def generate_promo_code(prefix: str = "YAM") -> str:
    return f"{prefix}-{random_chars(6)}"


def promo_amount(promo: dict[str, Any] | None, subtotal: float) -> int:
    if not promo:
        return 0
    if promo.get("type") == "percent":
        raw = round(float(subtotal) * float(promo.get("value", 0)) / 100)
    else:
        raw = int(promo.get("value", 0) or 0)
    subtotal_int = int(max(0, subtotal))
    return min(max(0, raw or 0), subtotal_int)


def promo_on_products_enabled(promo: dict[str, Any] | None) -> bool:
    if not promo:
        return True
    return promo.get("applyToProducts") is not False


def promo_has_scope(promo: dict[str, Any] | None) -> bool:
    if not promo:
        return False
    return (
        promo_on_products_enabled(promo)
        or promo.get("applyToDelivery") is True
        or promo.get("applyToPackaging") is True
    )


def promo_base(promo, subtotal=0, delivery_fee=0, packaging_fee=0):
    base = 0
    if promo_on_products_enabled(promo):
        base += max(0, int(subtotal))
    if promo and promo.get("applyToDelivery") is True:
        base += max(0, int(delivery_fee))
    if promo and promo.get("applyToPackaging") is True:
        base += max(0, int(packaging_fee))
    return base


def promo_discount_for(promo, subtotal=0, delivery_fee=0, packaging_fee=0, referral_discount=0):
    if not promo:
        return 0
    base = promo_base(promo, subtotal, delivery_fee, packaging_fee)
    referral_on_base = referral_discount if promo_on_products_enabled(promo) else 0
    amount = promo_amount(promo, base)
    return max(0, min(amount, base - referral_on_base))


def promo_on_products(promo_discount, subtotal=0, referral_discount=0, promo=None):
    if promo is not None and not promo_on_products_enabled(promo):
        return 0
    return max(0, min(promo_discount, int(subtotal) - int(referral_discount)))


def promo_scope_label(promo):
    parts = []
    if promo_on_products_enabled(promo):
        parts.append("produits")
    if promo and promo.get("applyToDelivery") is True:
        parts.append("livraison")
    if promo and promo.get("applyToPackaging") is True:
        parts.append("emballage")
    return " + ".join(parts) if parts else "aucun élément"


def promo_scope_note(promo):
    deliv = promo and promo.get("applyToDelivery") is True
    pack = promo and promo.get("applyToPackaging") is True
    products = promo_on_products_enabled(promo)
    if products:
        if deliv and pack:
            return " (livraison et emballage inclus)"
        if deliv:
            return " (livraison incluse)"
        if pack:
            return " (emballage inclus)"
        return ""
    if deliv and pack:
        return " (livraison et emballage seulement)"
    if deliv:
        return " (livraison seulement)"
    if pack:
        return " (emballage seulement)"
    return ""


def promo_label(promo):
    if not promo:
        return ""
    if promo.get("type") == "percent":
        return f"−{promo.get('value')} %"
    return f"−{int(promo.get('value', 0)):,} FCFA".replace(",", " ")


def check_promo(promo, uid=None, now=None):
    if now is None:
        now = int(__import__("time").time() * 1000)
    if not promo:
        return "Code promo invalide"
    if promo.get("active") is False:
        return "Ce code n'est plus actif"
    expires = _to_millis(promo.get("expiresAt"))
    if expires is not None and expires < now:
        return "Ce code a expiré"
    if promo.get("userId") and promo.get("userId") != uid:
        return "Ce code est réservé à un autre client"
    max_uses = promo.get("maxUses")
    if max_uses is not None and (promo.get("usesCount") or 0) >= max_uses:
        return "Ce code a atteint sa limite d'utilisation"
    if uid and uid in (promo.get("usedBy") or []):
        return "Vous avez déjà utilisé ce code"
    if not promo_has_scope(promo):
        return "Ce code ne s'applique à aucun élément de la commande"
    return None