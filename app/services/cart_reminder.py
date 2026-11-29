"""Portage de api/_lib/cartReminder.js."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any


def idle_ms() -> int:
    try:
        minutes = int(os.environ.get("CART_REMINDER_IDLE_MIN") or 30)
    except (TypeError, ValueError):
        minutes = 30
    return max(1, minutes) * 60_000


MAX_AGE_MS = 72 * 3600 * 1000
MIN_GAP_MS = 3 * 3600 * 1000


def _parse_ms(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1000)
    try:
        # ISO string
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


def is_due(doc: dict[str, Any] | None, now: int | None = None) -> bool:
    if now is None:
        now = int(datetime.now(UTC).timestamp() * 1000)
    if not doc or not (doc.get("count") and int(doc.get("count", 0)) > 0):
        return False
    if not doc.get("updatedAt"):
        return False
    user_id = doc.get("userId") or doc.get("id")
    if not isinstance(user_id, str):
        return False
    updated = _parse_ms(doc.get("updatedAt"))
    if updated is None:
        return False
    age = now - updated
    idle = idle_ms()
    if age < idle or age > MAX_AGE_MS:
        return False
    reminded = doc.get("remindedAt")
    if reminded:
        r = _parse_ms(reminded)
        if r is not None and (r >= updated or now - r < MIN_GAP_MS):
            return False
    return True


def _clip(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def build_message(doc: dict[str, Any]) -> dict[str, Any]:
    names = [_clip(n, 40) for n in (doc.get("names") or []) if n]
    names = [n for n in names if n]
    count = max(1, int(doc.get("count") or 1))
    rest = max(0, int(doc.get("lines") or len(names)) - len(names))
    if not names:
        body = f"Tu as {count} article{'s' if count > 1 else ''} qui t'attend{'ent' if count > 1 else ''}. Valide ta commande quand tu veux !"
    else:
        list_str = f"{', '.join(names[:-1])} et {names[-1]}" if len(names) > 1 else names[0]
        body = f"{list_str}{f' et {rest} autre{chr(39) + chr(115) if rest > 1 else chr(39)}' if rest > 0 else ''} : ton panier t'attend. Valide ta commande quand tu veux !"
    user_id = doc.get("userId") or doc.get("id")
    return {
        "title": "Ton panier t’attend",
        "body": _clip(body, 180),
        "url": "/?open=cart",
        "tag": f"cart-{_clip(user_id, 64)}",
        "type": "info",
    }