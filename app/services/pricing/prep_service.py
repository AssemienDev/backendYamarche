"""Portage de src/lib/prepService.js — tarif fixe 50 FCFA/kg."""

from __future__ import annotations

from typing import Any

from app.services.pricing.delivery_fee import parse_weight_kg

PREP_CATEGORIES = ["Poissons", "Volailles"]
PREP_FEE_PER_KG = 50


def _norm(s) -> str:
    import unicodedata

    return unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower().strip()


_CATEGORY_SET = {_norm(c) for c in PREP_CATEGORIES} | {_norm(c).rstrip("s") for c in PREP_CATEGORIES}


def is_prep_category(category) -> bool:
    return _norm(category) in _CATEGORY_SET


def is_prep_eligible(subject_or_product) -> bool:
    # Accepte un produit ou un sujet.
    p = subject_or_product
    if isinstance(p, dict) and "category" in p and "prepService" in p:
        pass
    prep = p.get("prepService") if isinstance(p, dict) else getattr(p, "prepService", None)
    if prep is False:
        return False
    if prep is True:
        return True
    category = p.get("category") if isinstance(p, dict) else getattr(p, "category", None)
    return is_prep_category(category)


def prep_enabled(settings) -> bool:
    return bool((settings or {}).get("prepService", {}).get("enabled") is True)


def _positive(v) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def unit_weight_kg(subject) -> float | None:
    if not subject:
        return None
    has_size = subject.get("hasSize") if isinstance(subject, dict) else getattr(subject, "hasSize", False)
    if has_size:
        w = _positive(subject.get("sizeWeightKg") if isinstance(subject, dict) else getattr(subject, "sizeWeightKg", None))
        if w is not None:
            return w
        return parse_weight_kg(subject.get("sizeLabel") if isinstance(subject, dict) else getattr(subject, "sizeLabel", None))
    w = _positive(subject.get("weightKg") if isinstance(subject, dict) else getattr(subject, "weightKg", None))
    if w is not None:
        return w
    return parse_weight_kg(subject.get("unit") if isinstance(subject, dict) else getattr(subject, "unit", None))


def product_subject(product, size=None):
    return {
        "category": (product or {}).get("category"),
        "prepService": (product or {}).get("prepService"),
        "hasSize": bool(size),
        "sizeLabel": (size or {}).get("label") if isinstance(size, dict) else getattr(size, "label", None),
        "sizeWeightKg": (size or {}).get("weightKg") if isinstance(size, dict) else getattr(size, "weightKg", None),
        "weightKg": (product or {}).get("weightKg"),
        "unit": (product or {}).get("unit"),
    }


def line_subject(line):
    return {
        "category": (line or {}).get("category"),
        "prepService": (line or {}).get("prepService"),
        "hasSize": bool((line or {}).get("sizeId")),
        "sizeLabel": (line or {}).get("sizeLabel"),
        "sizeWeightKg": (line or {}).get("sizeWeightKg"),
        "weightKg": (line or {}).get("weightKg"),
        "unit": (line or {}).get("unit"),
    }


def prep_quote(subject, settings) -> dict[str, Any]:
    if not prep_enabled(settings) or not is_prep_eligible(subject):
        return {"available": False, "unitFee": 0, "unitKg": None}
    uw = unit_weight_kg(subject)
    if uw is None:
        return {"available": False, "unitFee": 0, "unitKg": None}
    return {"available": True, "unitFee": round(uw * PREP_FEE_PER_KG), "unitKg": uw}


def line_prep_active(line, settings) -> bool:
    return (line or {}).get("prep") is True and prep_quote(line_subject(line), settings).get("available", False)


def line_prep_fee(line, settings) -> float:
    if (line or {}).get("prep") is not True:
        return 0
    q = prep_quote(line_subject(line), settings)
    if not q.get("available"):
        return 0
    qty = line.get("qty")
    try:
        qty = float(qty)
    except (TypeError, ValueError):
        return 0
    if qty <= 0:
        return 0
    return q["unitFee"] * qty


def cart_prep_fee(lines, settings) -> float:
    return sum(line_prep_fee(line, settings) for line in (lines or []))


def format_kg(kg: float) -> str:
    if kg < 1:
        return f"{round(kg * 1000)} g"
    val = round(kg * 100) / 100
    return f"{str(val).replace('.', ',')} kg"