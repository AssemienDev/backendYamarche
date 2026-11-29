"""Configuration et helpers Jèko, portés depuis api/_lib/jeko.js."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

JEKO_METHODS = ["wave", "orange", "mtn", "moov", "djamo"]
ONLINE_METHOD = "online"


@dataclass
class JekoConfig:
    api_key: str
    api_key_id: str
    store_id: str
    webhook_secret: str
    app_url: str

    @property
    def ready(self) -> bool:
        return bool(self.api_key and self.api_key_id and self.store_id)


def jeko_config() -> JekoConfig:
    return JekoConfig(
        api_key=(os.environ.get("JEKO_API_KEY") or "").strip(),
        api_key_id=(os.environ.get("JEKO_API_KEY_ID") or "").strip(),
        store_id=(os.environ.get("JEKO_STORE_ID") or "").strip(),
        webhook_secret=(os.environ.get("JEKO_WEBHOOK_SECRET") or "").strip(),
        app_url=(os.environ.get("APP_URL") or "https://www.yamarche.com").strip().rstrip("/"),
    )


def to_cents(fcfa: float) -> int:
    return round(float(fcfa) * 100)


def build_reference(order_id: str, attempt: int) -> str:
    return f"YAM_{order_id}_{attempt}"


def parse_reference(reference: str | None) -> dict[str, str | int] | None:
    match = re.match(r"^YAM_([A-Za-z0-9_-]{4,64})_(\d{1,4})$", str(reference or ""))
    if not match:
        return None
    return {"order_id": match.group(1), "attempt": int(match.group(2))}