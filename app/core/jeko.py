"""Portage de api/_lib/jeko.js : API Jèko, signature webhook, jugement de paiement."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.errors import AppError

API_BASE = "https://api.jeko.africa/partner_api"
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


def to_cents(fcfa: Any) -> int:
    try:
        return round(float(fcfa) * 100)
    except (TypeError, ValueError):
        return 0


def is_link_method(method_id: str | None) -> bool:
    return method_id == ONLINE_METHOD


def is_jeko_method(method_id: str | None) -> bool:
    return is_link_method(method_id) or method_id in JEKO_METHODS


def build_reference(order_id: str, attempt: int) -> str:
    return f"YAM_{order_id}_{attempt}"


def parse_reference(ref: Any) -> dict[str, Any] | None:
    match = re.match(r"^YAM_([A-Za-z0-9_-]{4,64})_(\d{1,4})$", str(ref or ""))
    if not match:
        return None
    return {"orderId": match.group(1), "attempt": int(match.group(2))}


def verify_signature(raw_body: str, signature: Any, secret: str) -> bool:
    if not secret or not signature or not isinstance(raw_body, str):
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body.encode("utf-8"), hashlib.sha256).hexdigest()
    got = str(signature).strip().lower()
    if len(got) != len(expected):
        return False
    return hmac.compare_digest(expected.encode("utf-8"), got.encode("utf-8"))


def judge_payment(request: dict[str, Any] | None, order: dict[str, Any], reference: str | None = None) -> dict[str, Any]:
    status = (request or {}).get("status")
    if status == "error":
        return {"state": "failed"}
    if status != "success":
        return {"state": "pending"}
    if reference and (request or {}).get("reference") != reference:
        return {"state": "mismatch", "why": "référence"}
    paid = (request or {}).get("transaction", {}).get("amount", {}).get("amount")
    try:
        paid = float(paid)
    except (TypeError, ValueError):
        paid = None
    expected = to_cents(order.get("total"))
    if paid is None or paid != expected:
        return {"state": "mismatch", "why": f"montant {paid} ≠ {expected}"}
    tx_id = (request or {}).get("transaction", {}).get("id")
    return {"state": "paid", "transactionId": str(tx_id) if tx_id is not None else None}


def jeko_error(status: int, data: Any) -> AppError:
    ident = ""
    if isinstance(data, dict):
        ident = data.get("id") or data.get("error") or ""
    ident = str(ident)
    if ident in ("monthly_collection_limit_exceeded", "operating_balance_limit_exceeded"):
        return AppError(503, "Le paiement en ligne est momentanément indisponible. Contactez le support Yâmarché.", "JEKO_LIMIT")
    if ident in ("payment_request_exists_with_reference",):
        return AppError(409, "Un paiement est déjà en cours pour cette commande. Réessayez dans un instant.", "JEKO_DUPLICATE")
    if ident in ("business_not_enabled_for_api_access", "unauthorized", "forbidden", "forbidden_action", "partner_api_ip_not_whitelisted", "store_not_found"):
        return AppError(503, "Paiement indisponible (configuration Jèko à vérifier côté Yâmarché).", "JEKO_CONFIG")
    if ident == "unsupported_payment_method":
        return AppError(400, "Ce moyen de paiement n'est pas disponible.", "PAYMENT")
    if ident == "validation_error":
        return AppError(400, "Paiement refusé : montant ou informations invalides.", "INVALID")
    return AppError(502, "Le paiement n'a pas pu être initialisé. Réessayez.", "JEKO_ERROR")


async def _jeko_fetch(path: str, method: str = "GET", body: dict | None = None) -> Any:
    cfg = jeko_config()
    if not cfg.ready:
        raise AppError(503, "Paiement indisponible (clés Jèko manquantes côté serveur).", "JEKO_CONFIG")
    url = f"{API_BASE}{path}"
    headers = {"X-API-KEY": cfg.api_key, "X-API-KEY-ID": cfg.api_key_id}
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.request(method, url, headers=headers, json=body)
    except Exception:
        raise AppError(502, "Le service de paiement ne répond pas. Réessayez dans un instant.", "JEKO_NETWORK") from None
    data = None
    try:
        data = response.json()
    except Exception:
        data = None
    if not response.is_success:
        raise jeko_error(response.status_code, data)
    return data


async def create_payment_request(order_id: str, attempt: int, amount_fcfa: float, method: str, success_url: str, error_url: str) -> dict[str, Any]:
    cfg = jeko_config()
    if method not in JEKO_METHODS:
        raise AppError(400, "Ce moyen de paiement n'est pas disponible.", "PAYMENT")
    amount_cents = to_cents(amount_fcfa)
    if not (isinstance(amount_cents, int) and amount_cents >= 100):
        raise AppError(400, "Montant de paiement invalide.", "INVALID")
    reference = build_reference(order_id, attempt)
    data = await _jeko_fetch(
        "/payment_requests",
        method="POST",
        body={
            "storeId": cfg.store_id,
            "amountCents": amount_cents,
            "currency": "XOF",
            "reference": reference,
            "paymentDetails": {"type": "redirect", "data": {"paymentMethod": method, "successUrl": success_url, "errorUrl": error_url}},
        },
    )
    if not (isinstance(data, dict) and data.get("id") and data.get("redirectUrl")):
        raise AppError(502, "Réponse de paiement invalide. Réessayez.", "JEKO_ERROR")
    return {"id": str(data["id"]), "reference": reference, "redirectUrl": str(data["redirectUrl"]), "status": data.get("status") or "pending"}


async def create_payment_link(order_id: str, amount_fcfa: float) -> dict[str, Any]:
    cfg = jeko_config()
    amount_cents = to_cents(amount_fcfa)
    if not (isinstance(amount_cents, int) and amount_cents >= 10000):
        raise AppError(400, "Montant de paiement invalide (minimum 100 FCFA).", "INVALID")
    data = await _jeko_fetch(
        "/payment_links",
        method="POST",
        body={
            "storeId": cfg.store_id,
            "title": f"Yâmarché - Commande #{str(order_id)[:8].upper()}",
            "amountCents": amount_cents,
            "currency": "XOF",
            "allowMultiplePayments": False,
        },
    )
    if not (isinstance(data, dict) and data.get("id") and data.get("link")):
        raise AppError(502, "Réponse de paiement invalide. Réessayez.", "JEKO_ERROR")
    return {"id": str(data["id"]), "link": str(data["link"])}


async def get_payment_link(link_id: str) -> Any:
    if not re.fullmatch(r"[0-9a-zA-Z-]{8,64}", str(link_id or "")):
        raise AppError(400, "Identifiant de paiement invalide.", "INVALID")
    return await _jeko_fetch(f"/payment_links/{link_id}")


async def get_payment_request(request_id: str) -> Any:
    if not re.fullmatch(r"[0-9a-fA-F-]{20,64}", str(request_id or "")):
        raise AppError(400, "Identifiant de paiement invalide.", "INVALID")
    return await _jeko_fetch(f"/payment_requests/{request_id}")