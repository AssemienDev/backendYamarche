"""Portage de src/lib/deliveryFee.js."""

from __future__ import annotations

import re
from typing import Any

DEFAULT_UNIT_KG = 1.0
DEFAULT_DELIVERY_TIERS = [
    {"label": "Petit colis", "maxKg": 10, "fee": 1500},
    {"label": "Colis moyen", "maxKg": 25, "fee": 2000},
    {"label": "Grand colis", "maxKg": 50, "fee": 2500},
    {"label": "Très grand colis", "maxKg": None, "fee": 3000},
]

UNIT_KG = {"kg": 1.0, "g": 0.001, "l": 1.0, "litre": 1.0, "litres": 1.0, "cl": 0.01, "ml": 0.001}


def parse_weight_kg(label: str | None) -> float | None:
    if label is None:
        return None
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g|litres?|l|cl|ml)\b", str(label).lower().replace(",", "."))
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    if unit.startswith("litre"):
        unit = "litre"
    factor = UNIT_KG.get(unit)
    if factor is None:
        return None
    kg = value * factor
    return kg if kg > 0 else None


def line_weight_kg(line: dict[str, Any]) -> float:
    qty = line.get("qty")
    try:
        qty = float(qty)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if qty <= 0:
        return 0.0
    unit_kg = parse_weight_kg(line.get("sizeLabel")) or parse_weight_kg(line.get("unit"))
    if unit_kg is None:
        unit_kg = DEFAULT_UNIT_KG
    return unit_kg * qty


def cart_weight_kg(lines) -> float:
    return sum(line_weight_kg(line) for line in (lines or []))


def resolve_tiers(settings) -> list[dict[str, Any]]:
    raw = (settings or {}).get("deliveryTiers")
    if not isinstance(raw, list) or not raw:
        return [dict(t) for t in DEFAULT_DELIVERY_TIERS]  # type: ignore[call-overload]
    tiers = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        label = str(t.get("label", ""))
        max_kg = t.get("maxKg")
        if max_kg is not None:
            try:
                max_kg = float(max_kg)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if not (max_kg > 0):
                continue
        fee = t.get("fee")
        try:
            fee = float(fee)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if fee < 0:
            continue
        tiers.append({"label": label, "maxKg": max_kg, "fee": fee})  # type: ignore[call-overload]
    tiers.sort(key=lambda t: (t["maxKg"] if t["maxKg"] is not None else float("inf")))
    if not tiers or tiers[-1].get("maxKg") is not None:
        return [dict(t) for t in DEFAULT_DELIVERY_TIERS]  # type: ignore[call-overload]
    return tiers


def estimate_delivery(lines, settings):
    weight_kg = cart_weight_kg(lines)
    tiers = resolve_tiers(settings)
    tier = None
    for t in tiers:
        if t.get("maxKg") is None or weight_kg <= t["maxKg"]:
            tier = t
            break
    if tier is None:
        tier = tiers[-1]
    return {"fee": tier["fee"], "label": tier["label"], "weightKg": weight_kg}


def delivery_fee_for(lines, settings) -> float:
    return estimate_delivery(lines, settings)["fee"]


def delivery_fee_range(settings):
    fees = [t["fee"] for t in resolve_tiers(settings)]
    return {"min": min(fees), "max": max(fees)}