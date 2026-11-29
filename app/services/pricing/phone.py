"""Portage de src/lib/phone.js."""

from __future__ import annotations

import re

ALLOWED = re.compile(r"^[0-9+\s().-]{6,25}$")


def digits_of(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def normalize_phone(value: str | None) -> str:
    return " ".join(str(value or "").strip().split())


def phone_error(value: str | None) -> str:
    v = normalize_phone(value)
    if not v:
        return "Le numéro de téléphone est obligatoire."
    if not ALLOWED.fullmatch(v):
        return "Numéro invalide : chiffres, +, espaces et tirets uniquement."
    n = len(digits_of(v))
    if n < 8 or n > 15:
        return "Numéro invalide : entrez 8 à 15 chiffres (ex. 07 01 02 03 04)."
    return ""


def format_phone(value: str | None) -> str:
    v = normalize_phone(value)
    d = digits_of(v)
    if not v.startswith("+") and len(d) == 10:
        return " ".join(d[i : i + 2] for i in range(0, 10, 2))
    return v