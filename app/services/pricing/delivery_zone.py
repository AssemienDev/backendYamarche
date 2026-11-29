"""Portage de src/lib/deliveryZone.js."""

from __future__ import annotations

COCODY = [
    (5.335, -4.014),
    (5.370, -4.015),
    (5.400, -4.012),
    (5.418, -4.000),
    (5.428, -3.960),
    (5.425, -3.925),
    (5.370, -3.915),
    (5.315, -3.935),
    (5.320, -3.975),
    (5.330, -4.000),
]

BINGERVILLE = [
    (5.315, -3.935),
    (5.315, -3.810),
    (5.360, -3.780),
    (5.440, -3.790),
    (5.450, -3.925),
    (5.370, -3.915),
]

DELIVERY_ZONES = [
    {"id": "cocody", "label": "Cocody", "polygon": COCODY},
    {"id": "bingerville", "label": "Bingerville", "polygon": BINGERVILLE},
]

DELIVERY_ZONE_LABEL = "Cocody et Bingerville"
DELIVERY_ZONE_MESSAGE = f"Nous livrons uniquement à {DELIVERY_ZONE_LABEL} pour le moment. Choisissez une position dans cette zone."


def _in_polygon(lat: float, lng: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        lat_i, lng_i = polygon[i]
        lat_j, lng_j = polygon[j]
        crosses = (lat_i > lat) != (lat_j > lat) and lng < ((lng_j - lng_i) * (lat - lat_i)) / (lat_j - lat_i) + lng_i
        if crosses:
            inside = not inside
        j = i
    return inside


def delivery_zone_of(position):
    if position is None:
        return None
    try:
        lat = float(position["lat"])
        lng = float(position["lng"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (lat == lat and lng == lng):  # NaN check
        return None
    for zone in DELIVERY_ZONES:
        if _in_polygon(lat, lng, zone["polygon"]):  # type: ignore[arg-type]
            return zone
    return None


def in_delivery_zone(position) -> bool:
    return delivery_zone_of(position) is not None