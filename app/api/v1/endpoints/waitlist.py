"""POST /api/waitlist (actions join/check/claim + équipe) et /api/fournisseur.

PostgreSQL : session injectée, commit en fin de dispatch réussi. L'auth suit
le schéma historique de cet endpoint : jeton Bearer vérifié à la main
(`join`/`check`/fournisseur sont publics, `claim` exige un compte, les
actions équipe exigent le module `attente`).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser, verify_id_token
from app.core.rate_limit import RateLimiter
from app.core.security import client_ip, has_module_access
from app.repositories.users import UserRepository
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
STAFF_ROLES = ("vendeur", "admin")


async def _bearer_user(request: Request) -> AuthUser | None:
    auth_header = request.headers.get("authorization")
    token = auth_header[7:].strip() if auth_header and auth_header.lower().startswith("bearer ") else None
    return await verify_id_token(token)


async def _require_staff_uid(request: Request, session: AsyncSession) -> str:
    user = await _bearer_user(request)
    if not user or not user.email:
        raise AppError(401, "Connexion requise.", "AUTH")
    profile = await UserRepository(session).get_dict(user.uid)
    if not profile or profile.get("role") not in STAFF_ROLES or (profile.get("status") and profile.get("status") != "active"):
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(profile, ["attente"]):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return user.uid


async def _dispatch(request: Request, body: dict[str, Any], session: AsyncSession | None) -> Any:
    action = body.get("action")
    if isinstance(action, str):
        if session is None:
            raise AppError(503, "Base de données non configurée.", "SERVICE_UNAVAILABLE")
        if action == "join":
            if not _limiter.allow(f"waitlist-join:{client_ip(request)}", 6, 600_000):
                raise AppError(429, "Trop de demandes, réessayez dans quelques minutes.", "RATE")
            result = await join(session, body)
            await session.commit()
            return result
        if action == "check":
            if not _limiter.allow(f"waitlist-check:{client_ip(request)}", 30, 600_000):
                raise AppError(429, "Trop de tentatives, réessayez dans quelques minutes.", "RATE")
            return await check(session, body)
        if action == "claim":
            caller = await _bearer_user(request)
            if not caller or not caller.email:
                raise AppError(401, "Connexion requise.", "AUTH")
            result = await claim(session, caller)
            await session.commit()
            return result
        # staff actions
        staff_uid = await _require_staff_uid(request, session)
        ids = body.get("ids")
        ids = [x for x in (ids if isinstance(ids, list) else []) if isinstance(x, str) and re.fullmatch(r"[a-f0-9]{32}", x)]
        ids = list(dict.fromkeys(ids))[:MAX_BATCH]
        if action == "approve":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            results = await approve(session, ids, staff_uid)
            await session.commit()
            return {"results": results}
        if action == "notify":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            results = await renotify(session, ids)
            await session.commit()
            return {"results": results}
        if action == "revoke":
            if not ids:
                raise AppError(400, "Aucune demande sélectionnée.", "INVALID")
            await revoke(session, ids)
            await session.commit()
            return {"ok": True}
        raise AppError(400, "Action inconnue.", "INVALID")

    # supplier form (no action)
    if not _limiter.allow(f"fournisseur:{client_ip(request)}", 5, 600_000):
        raise AppError(429, "Trop de demandes, réessayez dans quelques minutes.", "RATE")
    return await handle_supplier_form(body)


async def _body(request: Request) -> dict[str, Any]:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    return body if isinstance(body, dict) else {}


@router.post("/waitlist")
async def waitlist(request: Request, session: AsyncSession = Depends(get_session)) -> Any:
    return await _dispatch(request, await _body(request), session)


@router.post("/fournisseur")
async def fournisseur(request: Request) -> Any:
    # Pas de session : le formulaire fournisseur n'écrit rien en base
    # (sheet webhook et/ou e-mail), il ne doit pas dépendre de Postgres.
    # honeypot already handled in handle_supplier_form / join
    return await _dispatch(request, await _body(request), None)
