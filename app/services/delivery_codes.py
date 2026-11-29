"""Portage de api/_lib/deliveryCodes.js : jetons colis, codes client, scan QR."""

from __future__ import annotations

import re
import secrets

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
QR_PREFIX = "YAM1"
TOKEN_LENGTH = 10
CODE_LENGTH = 6
MAX_CODE_ATTEMPTS = 5


def new_pickup_token() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(TOKEN_LENGTH))


def new_delivery_code() -> str:
    return f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"


def qr_payload(order_id: str, token: str) -> str:
    return f"{QR_PREFIX}:{order_id}:{token}"


def normalize_token(value: str | None) -> str:
    return (value or "").upper().replace(r"[^A-Z0-9]", "")


def parse_scan(text: str | None) -> dict[str, str | None] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    match = re.match(r"^YAM1:([A-Za-z0-9_-]{4,64}):([A-Za-z0-9-]{4,24})$", raw, re.IGNORECASE)
    if match:
        return {"order_id": match.group(1), "token": normalize_token(match.group(2))}
    token = normalize_token(raw)
    if len(token) == TOKEN_LENGTH:
        return {"order_id": None, "token": token}
    return None


def safe_equal(left: str | None, right: str | None) -> bool:
    import hmac

    x = str(left or "").encode()
    y = str(right or "").encode()
    return len(x) == len(y) and hmac.compare_digest(x, y)


def only_digits(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())