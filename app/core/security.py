"""Dépendances d'authentification et contrôles de modules.

Portage de api/_lib/staffAccess.js et des garde-fous des endpoints.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Header, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser, verify_id_token
from app.core.firestore_rest import get_firestore

STAFF_ROLES = ("vendeur", "admin")
COURIER_MODULE = "mes_livraisons"


async def current_user(authorization: str | None = Header(default=None)) -> AuthUser:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    user = await verify_id_token(token)
    if user is None:
        raise AppError(401, "Connexion requise.", "AUTH")
    return user


async def get_user_doc(uid: str, session: Any = None) -> dict[str, Any] | None:
    """Profil utilisateur au format dict historique.

    Source prioritaire : PostgreSQL (session fournie, ou `DATABASE_URL` configurée
    via une session éphémère). Repli Firestore si Postgres n'est pas configuré
    (transition : les domaines non encore portés lisent Firestore).
    """
    from app.core.config import get_settings

    if session is not None:
        from app.repositories.users import UserRepository

        return await UserRepository(session).get_dict(uid)
    if get_settings().postgres_configured:
        try:
            from app.core.db import get_session_factory
            from app.repositories.users import UserRepository

            async with get_session_factory()() as ephemeral:
                return await UserRepository(ephemeral).get_dict(uid)
        except Exception:
            return None
    db = await get_firestore("core")
    return await db.get_document(f"users/{uid}")


def has_module_access(user_doc: dict[str, Any] | None, modules: list[str]) -> bool:
    if not user_doc or user_doc.get("status") != "active":
        return False
    if user_doc.get("role") not in STAFF_ROLES:
        return False
    if user_doc.get("isOwner") is True:
        return True
    raw_modules = user_doc.get("modules")
    if not isinstance(raw_modules, list):
        # Ancien compte d'équipe : accès complet (rétro-compatible).
        return True
    return any(m in raw_modules for m in modules)


def is_courier_user(user_doc: dict[str, Any] | None) -> bool:
    if not user_doc or user_doc.get("status") != "active":
        return False
    if user_doc.get("role") not in STAFF_ROLES:
        return False
    if user_doc.get("isOwner") is True:
        return False
    raw_modules = user_doc.get("modules")
    if not isinstance(raw_modules, list) or COURIER_MODULE not in raw_modules:
        return False
    return bool(user_doc.get("courierId"))


async def require_staff(user: AuthUser = Depends(current_user), modules: list[str] | None = None) -> tuple[AuthUser, dict[str, Any]]:
    user_doc = await get_user_doc(user.uid)
    if user_doc is None or user_doc.get("status") != "active" or user_doc.get("role") not in STAFF_ROLES:
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if modules and not has_module_access(user_doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return user, user_doc


async def require_owner(user: AuthUser = Depends(current_user)) -> tuple[AuthUser, dict[str, Any]]:
    user_doc = await get_user_doc(user.uid)
    if user_doc is None or user_doc.get("status") != "active" or user_doc.get("role") not in STAFF_ROLES:
        raise AppError(403, "Réservé à l'équipe Yâmarché.", "FORBIDDEN")
    if user_doc.get("isOwner") is not True:
        raise AppError(403, "Réservé à l'admin principal.", "FORBIDDEN")
    return user, user_doc


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    return request.client.host if request.client else "unknown"