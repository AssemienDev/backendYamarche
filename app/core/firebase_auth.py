"""Vérification des jetons Firebase et création de sessions multi-projets.

Portage de api/_lib/firebase.js et api/_lib/serviceAccount.js.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.service_account import create_custom_token


@dataclass
class AuthUser:
    uid: str
    email: str | None = None
    display_name: str | None = None


async def verify_id_token(id_token: str | None) -> AuthUser | None:
    if not id_token:
        return None
    api_key = os.environ.get("FIREBASE_API_KEY") or os.environ.get("VITE_FIREBASE_API_KEY")
    if not api_key:
        import logging

        logging.getLogger("yamarche.firebase").warning("FIREBASE_API_KEY manquant : /api/firebase-token renverra 401")
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={api_key}",
                json={"idToken": id_token},
            )
        if response.status_code != 200:
            import logging

            logging.getLogger("yamarche.firebase").warning(
                "Identity Toolkit lookup échoué : HTTP %s", response.status_code
            )
            return None
        users = response.json().get("users") or []
        if not users:
            return None
        user = users[0]
        return AuthUser(uid=user["localId"], email=user.get("email"), display_name=user.get("displayName"))
    except Exception:
        return None


async def _postgres_dict(session: Any, repo_factory: Any, uid: str) -> dict[str, Any] | None:
    """Lit un document via un repository Postgres (session fournie ou éphémère)."""
    if session is not None:
        return await repo_factory(session).get_dict(uid)
    from app.core.config import get_settings

    if not get_settings().postgres_configured:
        return None
    from app.core.db import get_session_factory

    async with get_session_factory()() as ephemeral:
        return await repo_factory(ephemeral).get_dict(uid)


async def is_certified(uid: str, session: Any = None) -> bool | None:
    """Lit publicProfiles/{uid}.verified (Postgres si configuré, sinon Firestore)."""
    try:
        from app.core.config import get_settings

        if session is not None or get_settings().postgres_configured:
            from app.repositories.users import PublicProfileRepository

            profile = await _postgres_dict(session, PublicProfileRepository, uid)
            if profile is None:
                return False
            return profile.get("verified") is True
        from app.core.firestore_rest import get_firestore

        db = await get_firestore("community")
        profile = await db.get_document(f"publicProfiles/{uid}")
        if profile is None:
            return False
        return profile.get("verified") is True
    except Exception:
        return None


async def _user_profile(uid: str, session: Any = None) -> dict[str, Any] | None:
    from app.core.config import get_settings

    if session is not None or get_settings().postgres_configured:
        try:
            from app.repositories.users import UserRepository

            return await _postgres_dict(session, UserRepository, uid)
        except Exception:
            return None
    from app.core.firestore_rest import get_firestore

    db = await get_firestore("core")
    return await db.get_document(f"users/{uid}")


async def create_session_tokens(uid: str, claims: dict[str, Any]) -> dict[str, Any]:
    """Crée les jetons personnalisés pour les projets communauté et live."""
    from app.core.service_account import get_credentials

    community_token = await create_custom_token("community", uid, claims)
    live_token = await create_custom_token("live", uid, claims)
    return {
        "community": community_token,
        "live": live_token,
        "claims": claims,
        "projects": {
            "community": get_credentials("community") is not None,
            "live": get_credentials("live") is not None,
        },
    }


async def build_claims(uid: str, session: Any = None) -> dict[str, Any]:
    profile = await _user_profile(uid, session)
    role = (profile or {}).get("role") or "client"
    is_team = role in ("vendeur", "admin")
    claims: dict[str, Any] = {
        "role": role,
        "status": (profile or {}).get("status") or "active",
        "whitelisted": is_team or (profile or {}).get("whitelisted") is True,
    }
    if is_team and (profile or {}).get("isOwner") is True:
        claims["owner"] = True
    modules = (profile or {}).get("modules")
    if is_team and isinstance(modules, list):
        claims["modules"] = [m for m in modules if isinstance(m, str)][:40]
    return claims