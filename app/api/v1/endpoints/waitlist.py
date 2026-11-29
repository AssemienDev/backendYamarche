from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request

from app.core.errors import AppError
from app.core.rate_limit import RateLimiter
from app.core.security import client_ip
from app.core.service_account import get_service_account
from app.services.waitlist import (
    MAX_BATCH,
    approve,
    check,
    claim,
    handle_supplier_form,
    join,
    renotify,
    revoke,
)

router = APIRouter()
_limiter = RateLimiter()


async def _require_staff_uid(request: Request) -> str:
    from app.core.firebase_auth import verify_id_token
    from app.core.firestore_rest import get_firestore

    token = None
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    user = await verify_id_token(token)
    if not user or not user.email:
        raise AppError(401, "Connexion requise.", "AUTH")
    db = await get_firestore("core")
    profile = await db.get_document(f"users/{user.uid}")
    if not profile or profile.get("role") not in ("vendeur", "admin") or (profile.get("status") and profile.get("status") != "active"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module(profile, ["attente"]):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return user.uid


def has_module(profile, modules):
    from app.core.security import has_module_access

    return has_module_access(profile, modules)


async def _dispatch(request: Request, body: dict[str, Any]) -> Any:
    action = body.get("action")
    if isinstance(action, str):
        # waitlist actions
        if action == "join":
            if not _limiter.allow(f"waitlist-join:{client_ip(request)}", 6, 600_000):
                raise AppError(429, "Trop de demandes, réessayez dans quelques minutes.", "RATE")
            sa = await get_service_account("core")
            if not sa:
                raise AppError(503, "Le serveur n'est pas encore configuré (FIREBASE_SERVICE_ACCOUNT).", "SERVICE_UNAVAILABLE")
            return await join(request, body, sa)
        if action == "check":
            if not _limiter.allow(f"waitlist-check:{client_ip(request)}", 30, 600_000):
                raise AppError(429, "Trop de tentatives, réessayez dans quelques minutes.", "RATE")
            sa = await get_service_account("core")
            if not sa:
                raise AppError(503, "Le serveur n'est pas encore configuré (FIREBASE_SERVICE_ACCOUNT).", "SERVICE_UNAVAILABLE")
            return await check(body)
        if action == "claim":
            sa = await get_service_account("core")
            if not sa:
                raise AppError(503, "Le serveur n'est pas encore configuré (FIREBASE_SERVICE_ACCOUNT).", "SERVICE_UNAVAILABLE")
            return await claim(request)
        # staff actions
        staff_uid = await _require_staff_uid(request)
        sa = await get_service_account("core")
        if not sa:
            raise AppError(503, "Le serveur n'est pas encore configuré (FIREBASE_SERVICE_ACCOUNT).", "SERVICE_UNAVAILABLE")
        ids = body.get("ids")
        ids = [x for x in (ids if isinstance(ids, list) else []) if isinstance(x, str) and re.fullmatch(r"[a-f0-9]{32}", x)]
        ids = list(dict.fromkeys(ids))[:MAX_BATCH]
        if action == "approve":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            return {"results": await approve(ids, staff_uid)}
        if action == "notify":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            return {"results": await renotify(ids)}
        if action == "revoke":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            await revoke(ids)
            return {"ok": True}
        raise AppError(400, "Action inconnue.", "INVALID")

    # supplier form (no action)
    if not _limiter.allow(f"fournisseur:{client_ip(request)}", 5, 600_000):
        raise AppError(429, "Trop de demandes, réessayez dans quelques minutes.", "RATE")
    return await handle_supplier_form(body)


@router.post("/waitlist")
async def waitlist(request: Request) -> Any:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    return await _dispatch(request, body)


@router.post("/fournisseur")
async def fournisseur(request: Request) -> Any:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    # honeypot already handled in handle_supplier_form / join
    return await _dispatch(request, body)